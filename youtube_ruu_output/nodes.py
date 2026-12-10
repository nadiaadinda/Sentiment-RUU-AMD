
from pathlib import Path
from collections import Counter, defaultdict
import pandas as pd

# Letakkan skrip ini di folder yang sama dengan CSV.
BASE_DIR = Path(__file__).resolve().parent

# False = hanya akun yang muncul di jaringan balasan.
# True = sertakan juga akun yang hanya menulis komentar,
# meskipun tidak mempunyai hubungan balasan.
INCLUDE_ALL_COMMENTERS = False


def load_csv(filename):
    """Baca CSV dengan aman, termasuk teks yang mengandung koma
    atau baris baru di dalam tanda kutip."""
    path = BASE_DIR / filename

    if not path.exists():
        print(f"[INFO] File tidak ditemukan: {filename}")
        return pd.DataFrame()

    df = pd.read_csv(
        path,
        dtype=str,
        encoding="utf-8-sig",
        keep_default_na=False
    )

    # Rapikan spasi pada nama kolom.
    df.columns = df.columns.str.strip()

    # Rapikan kolom ID, tanpa mengubah isi teks komentar.
    for col in df.columns:
        if col.endswith("_channel_id") or col in {
            "comment_id", "reply_id", "video_id",
            "source_channel_id", "target_channel_id"
        }:
            df[col] = df[col].astype(str).str.strip()

    return df


def valid_ids(df, column):
    """Ambil ID yang tidak kosong."""
    if df.empty or column not in df.columns:
        return set()

    values = df[column].astype(str).str.strip()
    return {
        value for value in values
        if value and value.lower() not in {"nan", "none"}
    }


def counts_by_id(df, column):
    """Hitung jumlah baris untuk setiap akun."""
    if df.empty or column not in df.columns:
        return {}

    values = df[column].astype(str).str.strip()
    values = values[
        (values != "") &
        (~values.str.lower().isin(["nan", "none"]))
    ]
    return values.value_counts().to_dict()


# 1. Baca data
channels = load_csv("channels.csv")
comments = load_csv("comments.csv")
replies = load_csv("replies.csv")
events = load_csv("reply_edges_event.csv")
weighted = load_csv("reply_edges_weighted.csv")


# 2. Kumpulkan ID node dari semua edge
node_ids = set()

for df in [events, weighted]:
    node_ids |= valid_ids(df, "source_channel_id")
    node_ids |= valid_ids(df, "target_channel_id")

# Opsional: masukkan akun yang hanya menulis komentar/balasan.
if INCLUDE_ALL_COMMENTERS:
    node_ids |= valid_ids(comments, "author_channel_id")
    node_ids |= valid_ids(replies, "author_channel_id")
    node_ids |= valid_ids(replies, "parent_author_channel_id")


# 3. Siapkan kandidat label untuk setiap ID
label_candidates = defaultdict(list)


def add_label(channel_id, label):
    channel_id = str(channel_id).strip()
    label = str(label).strip()

    if (
        channel_id and
        channel_id.lower() not in {"nan", "none"} and
        label and
        label.lower() not in {"nan", "none"}
    ):
        label_candidates[channel_id].append(label)


# Nama akun dari komentar utama
if not comments.empty:
    for _, row in comments.iterrows():
        add_label(
            row.get("author_channel_id", ""),
            row.get("author_name", "")
        )

# Nama akun dari balasan
if not replies.empty:
    for _, row in replies.iterrows():
        add_label(
            row.get("author_channel_id", ""),
            row.get("author_name", "")
        )

# Nama kanal pengunggah, jika ID-nya cocok dengan node jaringan
if not channels.empty:
    for _, row in channels.iterrows():
        add_label(
            row.get("channel_id", ""),
            row.get("channel_name", "")
        )

# Gunakan nama penulis komentar induk untuk membantu memberi
# label kepada parent_author_channel_id.
comment_name_by_id = {}

if not comments.empty:
    for _, row in comments.iterrows():
        comment_id = str(row.get("comment_id", "")).strip()
        author_name = str(row.get("author_name", "")).strip()

        if comment_id and author_name:
            comment_name_by_id[comment_id] = author_name

if not replies.empty:
    for _, row in replies.iterrows():
        parent_id = str(
            row.get("parent_comment_id", "")
        ).strip()
        parent_author_id = str(
            row.get("parent_author_channel_id", "")
        ).strip()

        parent_name = comment_name_by_id.get(parent_id, "")
        add_label(parent_author_id, parent_name)


# 4. Hitung aktivitas komentar dan balasan
comments_count = counts_by_id(
    comments, "author_channel_id"
)
replies_authored_count = counts_by_id(
    replies, "author_channel_id"
)

# Balasan yang diterima berdasarkan event.
replies_received_count = counts_by_id(
    events, "target_channel_id"
)

# 5. Hitung bobot interaksi masuk dan keluar.
weighted_out = {}
weighted_in = {}

if not weighted.empty:
    if "weight" in weighted.columns:
        weighted["weight_numeric"] = pd.to_numeric(
            weighted["weight"], errors="coerce"
        ).fillna(0)
    else:
        weighted["weight_numeric"] = 0

    weighted_out = (
        weighted.groupby("source_channel_id")["weight_numeric"]
        .sum().to_dict()
        if "source_channel_id" in weighted.columns
        else {}
    )

    weighted_in = (
        weighted.groupby("target_channel_id")["weight_numeric"]
        .sum().to_dict()
        if "target_channel_id" in weighted.columns
        else {}
    )

# 6. Metadata kanal, jika tersedia.
channel_metadata = {}

if not channels.empty and "channel_id" in channels.columns:
    for _, row in channels.iterrows():
        channel_id = str(row.get("channel_id", "")).strip()

        if channel_id:
            channel_metadata[channel_id] = {
                "subscriber_count": row.get(
                    "subscriber_count", ""
                ),
                "channel_view_count": row.get(
                    "view_count", ""
                ),
                "video_count": row.get(
                    "video_count", ""
                ),
            }


# 7. Bentuk satu baris per ID unik.
rows = []

for channel_id in sorted(node_ids):
    labels = label_candidates.get(channel_id, [])
    label = (
        Counter(labels).most_common(1)[0][0]
        if labels else channel_id
    )

    metadata = channel_metadata.get(channel_id, {})

    rows.append({
        "Id": channel_id,
        "Label": label,
        "subscriber_count": metadata.get(
            "subscriber_count", ""
        ),
        "channel_view_count": metadata.get(
            "channel_view_count", ""
        ),
        "video_count": metadata.get(
            "video_count", ""
        ),
        "comments_authored": comments_count.get(
            channel_id, 0
        ),
        "replies_authored": replies_authored_count.get(
            channel_id, 0
        ),
        "replies_received": replies_received_count.get(
            channel_id, 0
        ),
        "weighted_out_replies": weighted_out.get(
            channel_id, 0
        ),
        "weighted_in_replies": weighted_in.get(
            channel_id, 0
        ),
    })


# 8. Simpan hasil
nodes = pd.DataFrame(rows)

output_path = BASE_DIR / "nodes_gephi.csv"
nodes.to_csv(
    output_path,
    index=False,
    encoding="utf-8-sig"
)

print("\n=== HASIL PEMBUATAN NODE ===")
print(f"Jumlah node unik : {len(nodes)}")
print(f"Jumlah ID duplikat: {nodes['Id'].duplicated().sum()}")
print(f"File tersimpan   : {output_path}")

if not nodes.empty:
    print("\nContoh hasil:")
    print(nodes.head(5).to_string(index=False))
