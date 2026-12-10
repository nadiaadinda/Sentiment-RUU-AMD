import os
import csv
import json
import time
import logging
import requests

from pathlib import Path
from datetime import datetime, timezone
from collections import Counter, defaultdict


# ============================================================
# 1. KONFIGURASI
# ============================================================

# Simpan API key di environment variable YOUTUBE_API_KEY.
API_KEY = "AIzaSyA4PPQ7mpKSfMVNWUSA-R1Umgk3zSCJ_KQ"

BASE_URL = "https://www.googleapis.com/youtube/v3"
TIMEOUT = 30
SLEEP_SECONDS = 0.1

# Periode publikasi video: 20 Agustus sampai 3 September 2026 WIB.
# Rentang waktu dikonversi ke UTC karena API menggunakan timestamp UTC.
# Mulai inklusif: 20 Agustus 2026 00.00 WIB = 19 Agustus 2026 17.00 UTC.
# Akhir eksklusif: 4 September 2026 00.00 WIB = 3 September 2026 17.00 UTC.
PUBLISHED_AFTER = "2026-08-19T17:00:00Z"
PUBLISHED_BEFORE = "2026-09-03T17:00:00Z"

KEYWORDS = [
    "RUU Perampasan Aset",
    "Perampasan Aset Koruptor",
    "UU Perampasan Aset",
    "Demo RUU Perampasan Aset",
    "Tuntutan RUU Perampasan Aset",
    "DPR RUU Perampasan Aset",
    "Pengesahan RUU Perampasan Aset",
]

# Ambil maksimal 30 hasil untuk setiap kata kunci agar penggunaan kuota lebih hemat.
# Satu urutan pencarian digunakan agar batas 30 berlaku untuk tiap kata kunci, bukan per urutan.
SEARCH_PAGE_SIZE = 50  # Batas maksimum YouTube API per halaman.
MAX_SEARCH_RESULTS_PER_KEYWORD = 35
SEARCH_ORDERS = ["relevance"]

# Jumlah video akhir yang dipilih berdasarkan gabungan peringkat views dan komentar.
MAX_SELECTED_VIDEOS = 50
MIN_VIDEO_VIEWS = 0

# None berarti tidak membatasi jumlah komentar/balasan per video/thread.
MAX_TOP_LEVEL_COMMENTS_PER_VIDEO = None
MAX_REPLIES_PER_THREAD = None

OUT_DIR = Path("youtube_ruu_output")
OUT_DIR.mkdir(parents=True, exist_ok=True)

COLLECTED_AT = datetime.now(timezone.utc).isoformat()
START_UTC = datetime.fromisoformat(PUBLISHED_AFTER.replace("Z", "+00:00"))
END_UTC = datetime.fromisoformat(PUBLISHED_BEFORE.replace("Z", "+00:00"))


# ============================================================
# 2. LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(OUT_DIR / "collection.log", mode="w", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


# ============================================================
# 3. VALIDASI API KEY DAN FUNGSI REQUEST
# ============================================================

if not API_KEY:
    raise RuntimeError(
        "API key belum tersedia. Atur environment variable YOUTUBE_API_KEY terlebih dahulu."
    )

SESSION = requests.Session()


class YouTubeAPIError(Exception):
    def __init__(self, message, reason=None, status_code=None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


def api_get(endpoint, params):
    """Mengirim GET request ke YouTube Data API v3."""
    request_params = dict(params)
    request_params["key"] = API_KEY

    response = SESSION.get(
        f"{BASE_URL}/{endpoint}",
        params=request_params,
        timeout=TIMEOUT,
    )

    try:
        data = response.json()
    except ValueError:
        data = {}

    if not response.ok:
        error_data = data.get("error", {})
        errors = error_data.get("errors", [])
        reason = errors[0].get("reason") if errors else None
        message = error_data.get("message", f"HTTP {response.status_code}")
        raise YouTubeAPIError(message, reason, response.status_code)

    time.sleep(SLEEP_SECONDS)
    return data


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def get_author_channel_id(snippet):
    return snippet.get("authorChannelId", {}).get("value", "") or ""


def in_video_period(published_at):
    """Memeriksa tanggal publikasi VIDEO, bukan tanggal komentar."""
    if not published_at:
        return False
    try:
        published_dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    return START_UTC <= published_dt < END_UTC


def write_csv(filename, rows, fieldnames):
    """Menulis CSV dengan UTF-8 BOM dan quoting agar teks komentar tidak merusak kolom."""
    path = OUT_DIR / filename
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames,
            extrasaction="ignore",
            quoting=csv.QUOTE_ALL,
        )
        writer.writeheader()
        writer.writerows(rows)
    logger.info("File tersimpan: %s (%s baris)", path, len(rows))


# ============================================================
# 4. PENCARIAN VIDEO: MAKSIMAL 30 HASIL PER KATA KUNCI
# ============================================================

def search_videos():
    """Cari maksimal 30 hasil per kata kunci dan catat asal setiap kandidat."""
    provenance = []
    candidate_ids = set()

    for keyword in KEYWORDS:
        for search_order in SEARCH_ORDERS:
            logger.info(
                "Mencari video | keyword=%s | order=%s | batas=%s hasil",
                keyword,
                search_order,
                MAX_SEARCH_RESULTS_PER_KEYWORD,
            )
            page_token = None
            page_number = 0
            results_seen = 0

            while results_seen < MAX_SEARCH_RESULTS_PER_KEYWORD:
                remaining = MAX_SEARCH_RESULTS_PER_KEYWORD - results_seen
                params = {
                    "part": "snippet",
                    "q": keyword,
                    "type": "video",
                    "maxResults": min(SEARCH_PAGE_SIZE, remaining),
                    "order": search_order,
                    "publishedAfter": PUBLISHED_AFTER,
                    "publishedBefore": PUBLISHED_BEFORE,
                    "relevanceLanguage": "id",
                    "regionCode": "ID",
                }
                if page_token:
                    params["pageToken"] = page_token

                data = api_get("search", params)
                items = data.get("items", [])
                page_number += 1

                if not items:
                    break

                for item in items:
                    results_seen += 1
                    video_id = item.get("id", {}).get("videoId")
                    if not video_id:
                        continue

                    snippet = item.get("snippet", {})
                    published_at = snippet.get("publishedAt", "")
                    if not in_video_period(published_at):
                        continue

                    candidate_ids.add(video_id)
                    provenance.append({
                        "video_id": video_id,
                        "keyword": keyword,
                        "search_order": search_order,
                        "search_published_at": published_at,
                        "search_title": snippet.get("title", ""),
                        "discovered_at": COLLECTED_AT,
                    })

                    if results_seen >= MAX_SEARCH_RESULTS_PER_KEYWORD:
                        break

                logger.info(
                    "Halaman %s | hasil halaman=%s | hasil keyword=%s/%s | kandidat unik=%s",
                    page_number,
                    len(items),
                    results_seen,
                    MAX_SEARCH_RESULTS_PER_KEYWORD,
                    len(candidate_ids),
                )

                page_token = data.get("nextPageToken")
                if not page_token or results_seen >= MAX_SEARCH_RESULTS_PER_KEYWORD:
                    break

            logger.info(
                "Selesai keyword '%s': %s hasil pencarian diperiksa",
                keyword,
                results_seen,
            )

    logger.info("Kandidat video unik yang ditemukan: %s", len(candidate_ids))
    return candidate_ids, provenance


# ============================================================
# 5. AMBIL DETAIL DAN STATISTIK VIDEO
# ============================================================

def get_video_details(video_ids, provenance):
    provenance_by_video = defaultdict(list)
    for row in provenance:
        provenance_by_video[row["video_id"]].append(row)

    videos = []
    video_ids = sorted(video_ids)

    for start in range(0, len(video_ids), 50):
        batch = video_ids[start:start + 50]
        data = api_get(
            "videos",
            {
                "part": "snippet,contentDetails,statistics",
                "id": ",".join(batch),
                "maxResults": 50,
            },
        )

        for item in data.get("items", []):
            video_id = item.get("id", "")
            snippet = item.get("snippet", {})
            statistics = item.get("statistics", {})
            content_details = item.get("contentDetails", {})
            published_at = snippet.get("publishedAt", "")

            if not in_video_period(published_at):
                continue

            view_count = safe_int(statistics.get("viewCount"))
            comment_count = safe_int(statistics.get("commentCount"))
            if view_count < MIN_VIDEO_VIEWS:
                continue

            matched_rows = provenance_by_video.get(video_id, [])
            videos.append({
                "video_id": video_id,
                "video_url": f"https://www.youtube.com/watch?v={video_id}",
                "channel_id": snippet.get("channelId", ""),
                "channel_name": snippet.get("channelTitle", ""),
                "title": snippet.get("title", ""),
                "published_at": published_at,
                "description": snippet.get("description", ""),
                "category_id": snippet.get("categoryId", ""),
                "duration": content_details.get("duration", ""),
                "view_count": view_count,
                "like_count": safe_int(statistics.get("likeCount")),
                "comment_count": comment_count,
                "subscriber_count": "",
                "collected_at": COLLECTED_AT,
                "search_keywords": "; ".join(sorted({r["keyword"] for r in matched_rows})),
                "search_orders": "; ".join(sorted({r["search_order"] for r in matched_rows})),
            })

    return videos


# ============================================================
# 6. PILIH 50 VIDEO BERDASARKAN VIEWS DAN KOMENTAR
# ============================================================

def rank_videos(videos):
    """Gabungkan peringkat views dan komentar; skor lebih kecil berarti prioritas lebih tinggi."""
    if not videos:
        return []

    by_views = sorted(
        videos,
        key=lambda x: (-x["view_count"], -x["comment_count"], x["video_id"]),
    )
    by_comments = sorted(
        videos,
        key=lambda x: (-x["comment_count"], -x["view_count"], x["video_id"]),
    )

    rank_by_views = {row["video_id"]: rank for rank, row in enumerate(by_views, start=1)}
    rank_by_comments = {row["video_id"]: rank for rank, row in enumerate(by_comments, start=1)}

    for row in videos:
        video_id = row["video_id"]
        row["rank_views"] = rank_by_views[video_id]
        row["rank_comments"] = rank_by_comments[video_id]
        row["selection_rank_score"] = row["rank_views"] + row["rank_comments"]

    ranked = sorted(
        videos,
        key=lambda x: (
            x["selection_rank_score"],
            -x["view_count"],
            -x["comment_count"],
            x["video_id"],
        ),
    )
    selected = ranked[:MAX_SELECTED_VIDEOS]

    logger.info("Total kandidat video setelah deduplikasi: %s", len(ranked))
    logger.info("Jumlah video terpilih: %s", len(selected))
    return selected


# ============================================================
# 7. SCRAPING KOMENTAR DAN BALASAN TANPA FILTER TANGGAL
# ============================================================

def collect_comments_for_video(video):
    """Ambil komentar dan balasan yang tersedia; tanggal komentar tidak difilter."""
    video_id = video["video_id"]
    comments = []
    replies = []
    seen_comment_ids = set()
    seen_reply_ids = set()
    page_token = None
    top_level_count = 0

    logger.info("Mengambil komentar dan balasan: %s | %s", video_id, video["title"])

    while True:
        if (
            MAX_TOP_LEVEL_COMMENTS_PER_VIDEO is not None
            and top_level_count >= MAX_TOP_LEVEL_COMMENTS_PER_VIDEO
        ):
            break

        params = {
            "part": "snippet",
            "videoId": video_id,
            "maxResults": 100,
            "order": "time",
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token

        try:
            data = api_get("commentThreads", params)
        except YouTubeAPIError as exc:
            if exc.reason in {"commentsDisabled", "videoNotFound"}:
                logger.warning("Komentar tidak dapat diakses untuk video %s: %s", video_id, exc.reason)
                break
            raise

        threads = data.get("items", [])
        if not threads:
            break

        for thread in threads:
            thread_snippet = thread.get("snippet", {})
            top_comment = thread_snippet.get("topLevelComment", {})
            top_comment_id = top_comment.get("id", "")
            if not top_comment_id:
                continue

            top_snippet = top_comment.get("snippet", {})
            if top_comment_id not in seen_comment_ids:
                seen_comment_ids.add(top_comment_id)
                comments.append({
                    "comment_id": top_comment_id,
                    "video_id": video_id,
                    "author_channel_id": get_author_channel_id(top_snippet),
                    "author_name": top_snippet.get("authorDisplayName", ""),
                    "text": top_snippet.get("textDisplay", ""),
                    "published_at": top_snippet.get("publishedAt", ""),
                    "updated_at": top_snippet.get("updatedAt", ""),
                    "like_count": safe_int(top_snippet.get("likeCount")),
                    "reply_count": safe_int(thread_snippet.get("totalReplyCount")),
                    "collected_at": COLLECTED_AT,
                })
                top_level_count += 1

            # Gunakan comments.list untuk mengambil semua halaman balasan.
            parent_author_channel_id = get_author_channel_id(top_snippet)
            if safe_int(thread_snippet.get("totalReplyCount")) <= 0:
                continue

            reply_page_token = None
            replies_in_thread = 0
            while True:
                if (
                    MAX_REPLIES_PER_THREAD is not None
                    and replies_in_thread >= MAX_REPLIES_PER_THREAD
                ):
                    break

                reply_params = {
                    "part": "snippet",
                    "parentId": top_comment_id,
                    "maxResults": 100,
                    "textFormat": "plainText",
                }
                if reply_page_token:
                    reply_params["pageToken"] = reply_page_token

                try:
                    reply_data = api_get("comments", reply_params)
                except YouTubeAPIError as exc:
                    if exc.reason in {"parentCommentNotFound", "commentsDisabled"}:
                        logger.warning("Balasan tidak dapat diakses untuk komentar %s: %s", top_comment_id, exc.reason)
                        break
                    raise

                reply_items = reply_data.get("items", [])
                if not reply_items:
                    break

                for reply_item in reply_items:
                    reply_id = reply_item.get("id", "")
                    reply_snippet = reply_item.get("snippet", {})
                    if not reply_id or reply_id in seen_reply_ids:
                        continue
                    seen_reply_ids.add(reply_id)
                    replies.append({
                        "reply_id": reply_id,
                        "video_id": video_id,
                        "parent_comment_id": top_comment_id,
                        "parent_author_channel_id": parent_author_channel_id,
                        "author_channel_id": get_author_channel_id(reply_snippet),
                        "author_name": reply_snippet.get("authorDisplayName", ""),
                        "text": reply_snippet.get("textDisplay", ""),
                        "published_at": reply_snippet.get("publishedAt", ""),
                        "updated_at": reply_snippet.get("updatedAt", ""),
                        "like_count": safe_int(reply_snippet.get("likeCount")),
                        "collected_at": COLLECTED_AT,
                    })
                    replies_in_thread += 1
                    if (
                        MAX_REPLIES_PER_THREAD is not None
                        and replies_in_thread >= MAX_REPLIES_PER_THREAD
                    ):
                        break

                reply_page_token = reply_data.get("nextPageToken")
                if not reply_page_token:
                    break

            if (
                MAX_TOP_LEVEL_COMMENTS_PER_VIDEO is not None
                and top_level_count >= MAX_TOP_LEVEL_COMMENTS_PER_VIDEO
            ):
                break

        page_token = data.get("nextPageToken")
        if not page_token:
            break

    logger.info("Selesai video %s | komentar=%s | balasan=%s", video_id, len(comments), len(replies))
    return comments, replies


# ============================================================
# 8. INFORMASI CHANNEL PEMILIK VIDEO
# ============================================================

def get_video_channels(videos):
    channel_ids = sorted({row["channel_id"] for row in videos if row.get("channel_id")})
    channels = []

    for start in range(0, len(channel_ids), 50):
        batch = channel_ids[start:start + 50]
        data = api_get(
            "channels",
            {
                "part": "snippet,statistics",
                "id": ",".join(batch),
                "maxResults": 50,
            },
        )
        for item in data.get("items", []):
            snippet = item.get("snippet", {})
            stats = item.get("statistics", {})
            channels.append({
                "channel_id": item.get("id", ""),
                "channel_name": snippet.get("title", ""),
                "custom_url": snippet.get("customUrl", ""),
                "subscriber_count": stats.get("subscriberCount", ""),
                "view_count": stats.get("viewCount", ""),
                "video_count": stats.get("videoCount", ""),
                "collected_at": COLLECTED_AT,
            })

    subscriber_lookup = {row["channel_id"]: row["subscriber_count"] for row in channels}
    for video in videos:
        video["subscriber_count"] = subscriber_lookup.get(video.get("channel_id", ""), "")
    return channels


# ============================================================
# 9. MEMBANGUN JARINGAN BALASAN
# ============================================================

def build_reply_edges(replies):
    event_edges = []
    for reply in replies:
        source_id = reply.get("author_channel_id", "")
        target_id = reply.get("parent_author_channel_id", "")
        if not source_id or not target_id:
            continue
        event_edges.append({
            "source_channel_id": source_id,
            "target_channel_id": target_id,
            "video_id": reply.get("video_id", ""),
            "parent_comment_id": reply.get("parent_comment_id", ""),
            "reply_id": reply.get("reply_id", ""),
            "published_at": reply.get("published_at", ""),
        })

    weights = Counter((edge["source_channel_id"], edge["target_channel_id"]) for edge in event_edges)
    weighted_edges = [
        {"source_channel_id": source, "target_channel_id": target, "weight": weight}
        for (source, target), weight in weights.items()
    ]
    return event_edges, weighted_edges


# ============================================================
# 10. AKTIVITAS KOMENTAR HARIAN
# ============================================================

def build_daily_activity(comments, replies):
    activity = defaultdict(lambda: {"top_level_comments": 0, "replies": 0})

    for row in comments:
        timestamp = row.get("published_at", "")
        if timestamp:
            activity[timestamp[:10]]["top_level_comments"] += 1

    for row in replies:
        timestamp = row.get("published_at", "")
        if timestamp:
            activity[timestamp[:10]]["replies"] += 1

    output = []
    for date_utc in sorted(activity):
        top_level = activity[date_utc]["top_level_comments"]
        reply_count = activity[date_utc]["replies"]
        output.append({
            "date_utc": date_utc,
            "top_level_comments": top_level,
            "replies": reply_count,
            "total_comments": top_level + reply_count,
        })
    return output


# ============================================================
# 11. PROSES UTAMA
# ============================================================

def main():
    logger.info("=== SCRAPING YOUTUBE DIMULAI ===")
    logger.info("Periode publikasi video WIB: 20 Agustus–3 September 2026")
    logger.info("Batas pencarian: maksimal %s hasil per kata kunci.", MAX_SEARCH_RESULTS_PER_KEYWORD)

    candidate_ids, provenance = search_videos()

    write_csv(
        "search_provenance.csv",
        provenance,
        ["video_id", "keyword", "search_order", "search_published_at", "search_title", "discovered_at"],
    )

    all_candidates = get_video_details(candidate_ids, provenance)

    # Simpan semua kandidat sebelum seleksi top 50.
    candidate_fields = [
        "video_id", "video_url", "channel_id", "channel_name", "title",
        "published_at", "description", "category_id", "duration", "view_count",
        "like_count", "comment_count", "subscriber_count", "collected_at",
        "search_keywords", "search_orders",
    ]
    write_csv("videos_candidates.csv", all_candidates, candidate_fields)

    selected_videos = rank_videos(all_candidates)
    channels = get_video_channels(selected_videos)

    selected_fields = candidate_fields + ["rank_views", "rank_comments", "selection_rank_score"]
    write_csv("videos.csv", selected_videos, selected_fields)

    write_csv(
        "channels.csv",
        channels,
        ["channel_id", "channel_name", "custom_url", "subscriber_count", "view_count", "video_count", "collected_at"],
    )

    all_comments = []
    all_replies = []
    for index, video in enumerate(selected_videos, start=1):
        logger.info("Memproses video %s/%s", index, len(selected_videos))
        comments, replies = collect_comments_for_video(video)
        all_comments.extend(comments)
        all_replies.extend(replies)

    # Tidak ada filter tanggal publikasi pada komentar atau balasan.
    write_csv(
        "comments.csv",
        all_comments,
        ["comment_id", "video_id", "author_channel_id", "author_name", "text", "published_at", "updated_at", "like_count", "reply_count", "collected_at"],
    )
    write_csv(
        "replies.csv",
        all_replies,
        ["reply_id", "video_id", "parent_comment_id", "parent_author_channel_id", "author_channel_id", "author_name", "text", "published_at", "updated_at", "like_count", "collected_at"],
    )

    event_edges, weighted_edges = build_reply_edges(all_replies)
    write_csv(
        "reply_edges_event.csv",
        event_edges,
        ["source_channel_id", "target_channel_id", "video_id", "parent_comment_id", "reply_id", "published_at"],
    )
    write_csv(
        "reply_edges_weighted.csv",
        weighted_edges,
        ["source_channel_id", "target_channel_id", "weight"],
    )

    daily_activity = build_daily_activity(all_comments, all_replies)
    write_csv(
        "daily_comment_activity.csv",
        daily_activity,
        ["date_utc", "top_level_comments", "replies", "total_comments"],
    )

    metadata = {
        "collected_at": COLLECTED_AT,
        "published_after_utc_inclusive": PUBLISHED_AFTER,
        "published_before_utc_exclusive": PUBLISHED_BEFORE,
        "publication_period_local_wib": "2026-08-20 through 2026-09-03 inclusive",
        "keywords": KEYWORDS,
        "search_orders": SEARCH_ORDERS,
        "search_page_size": SEARCH_PAGE_SIZE,
        "search_total_result_limit_per_keyword": MAX_SEARCH_RESULTS_PER_KEYWORD,
        "max_selected_videos": MAX_SELECTED_VIDEOS,
        "selection_method": "Jumlah peringkat views dan komentar; nilai lebih kecil mendapat prioritas lebih tinggi.",
        "min_video_views": MIN_VIDEO_VIEWS,
        "comment_date_filter": None,
        "reply_date_filter": None,
        "comment_collection_rule": "Komentar dan balasan dikumpulkan tanpa filter tanggal, sejauh tersedia dan dapat diakses melalui API.",
        "candidate_video_count": len(all_candidates),
        "selected_video_count": len(selected_videos),
        "top_level_comment_count": len(all_comments),
        "reply_count": len(all_replies),
        "reply_event_edge_count": len(event_edges),
        "reply_weighted_edge_count": len(weighted_edges),
    }
    with open(OUT_DIR / "run_metadata.json", "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)

    logger.info("=== SCRAPING SELESAI ===")
    logger.info("Video terpilih: %s", len(selected_videos))
    logger.info("Komentar tingkat atas: %s", len(all_comments))
    logger.info("Balasan: %s", len(all_replies))
    logger.info("Output: %s", OUT_DIR.resolve())


if __name__ == "__main__":
    main()
