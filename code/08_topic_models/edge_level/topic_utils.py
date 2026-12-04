"""Helpers shared by the stages of the thread-based edge topic pipeline.

Contents:
- logging and PostgreSQL connection;
- the topic-thread query (one condition, one order for all stages);
- model text (stored thread text without @USER placeholders) and its digest;
- the thread index and edge index written by 01;
- the edge-topic vote (thread topics -> edge topic);
- small array utilities used by several stages.
"""

import hashlib
import io
import json
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np

from pipeline_config import (
    CITY, CONNECTION_PATH, THREAD_TABLE, THREAD_TEXT_COLUMN, LINK_TABLE,
    THREAD_CATEGORY_COLUMN, TOPIC_CATEGORY, ORDER_COLS, MENTION_PLACEHOLDER,
    STRIP_MENTIONS_FOR_MODEL, SHARED_DIR, KMEANS_DIR, FINAL_MODELS, DUPLICATE_WEIGHTING,
)


# =============================================================================
# LOGGING / DATABASE
# =============================================================================

def log(message):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}", flush=True)


def connect():
    """psycopg2 connection from the shared connection file (autocommit off)."""
    import psycopg2

    with open(CONNECTION_PATH, encoding="utf-8") as f:
        c = json.load(f)
    return psycopg2.connect(dbname=c["database"], user=c["user"], password=c["password"],
                            host=c["host"], port=c["port"])


# The modelling population: topic threads of thread_table with at least one
# edge-thread link.
TOPIC_THREAD_CONDITION = (
    f"t.city = '{CITY}' AND t.{THREAD_CATEGORY_COLUMN} = '{TOPIC_CATEGORY}' "
    f"AND EXISTS (SELECT 1 FROM {LINK_TABLE} AS l "
    f"WHERE l.city = t.city AND l.conversation_id = t.conversation_id)"
)
TOPIC_THREADS_FROM = f"FROM {THREAD_TABLE} AS t WHERE {TOPIC_THREAD_CONDITION}"
TOPIC_THREADS_ORDER = "ORDER BY " + ", ".join(f"t.{c}" for c in ORDER_COLS)


def stream_topic_threads(conn, fetch_size, offset=0, name="thread_stream"):
    """Yield lists of (conversation_id, thread text) for the topic threads, in order.

    Uses a server-side cursor, so the texts are never held in memory together.
    """
    cur = conn.cursor(name=name)
    cur.itersize = fetch_size
    cur.execute(f"SELECT t.conversation_id, t.{THREAD_TEXT_COLUMN} {TOPIC_THREADS_FROM} "
                f"{TOPIC_THREADS_ORDER} OFFSET %s", (int(offset),))
    try:
        while True:
            rows = cur.fetchmany(fetch_size)
            if not rows:
                break
            yield rows
    finally:
        cur.close()


def count_topic_threads(conn):
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) {TOPIC_THREADS_FROM}")
        n = int(cur.fetchone()[0])
    conn.commit()
    return n


# =============================================================================
# MODEL TEXT
# =============================================================================

_PLACEHOLDER_RE = re.compile(re.escape(MENTION_PLACEHOLDER))
_WHITESPACE_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")


def model_text(text):
    """Text seen by the embedding model and by c-TF-IDF.

    The stored text keeps one @USER per mention run; the model does not see it.
    """
    if text is None:
        return ""
    if STRIP_MENTIONS_FOR_MODEL:
        text = _PLACEHOLDER_RE.sub(" ", text)
        text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)   # "Thanks @USER, see" -> "Thanks, see"
    return _WHITESPACE_RE.sub(" ", text).strip()


def text_digest(text):
    """128-bit digest of a model text, used to find identical thread texts."""
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()


def duplicate_weights(counts):
    """Weight of a distinct text shared by `counts` threads."""
    counts = np.asarray(counts, dtype=np.float64)
    if DUPLICATE_WEIGHTING == "log1p":
        return np.log1p(counts)
    if DUPLICATE_WEIGHTING == "none":
        return np.ones_like(counts)
    if DUPLICATE_WEIGHTING == "count":
        return counts
    raise ValueError(f"Unknown DUPLICATE_WEIGHTING: {DUPLICATE_WEIGHTING}")


# =============================================================================
# THREAD INDEX AND EDGE INDEX (written by 01_generate_embeddings.py, phase 1)
# =============================================================================
# Thread index (row i = i-th topic thread in ORDER_COLS order):
#   thread_keys.npy       (n,) int64  conversation_id (increasing)
#   doc_to_unique.npy     (n,) int32  distinct-text id of thread i
#   unique_counts.npy     (u,) int64  number of threads sharing distinct text j
#   unique_first_row.npy  (u,) int64  first thread with distinct text j
#                                     (increasing: ids follow first occurrence)
# Edge index (edges with at least one topic thread, ordered by user_id1, user_id2):
#   edge_keys.npy         (m, 2) int64  user_id1, user_id2
#   link_edge.npy         (L,) int32    edge of each edge-thread link
#   link_thread.npy       (L,) int32    thread row of each link
#   link_weight.npy       (L,) int32    the edge's interaction tweets in that thread
INDEX_FILES = {
    "thread_keys": SHARED_DIR / "thread_keys.npy",
    "doc_to_unique": SHARED_DIR / "doc_to_unique.npy",
    "unique_counts": SHARED_DIR / "unique_counts.npy",
    "unique_first_row": SHARED_DIR / "unique_first_row.npy",
    "edge_keys": SHARED_DIR / "edge_keys.npy",
    "link_edge": SHARED_DIR / "link_edge.npy",
    "link_thread": SHARED_DIR / "link_thread.npy",
    "link_weight": SHARED_DIR / "link_weight.npy",
}
INDEX_METADATA_PATH = SHARED_DIR / "index_metadata.json"


def load_index(mmap=True):
    """Load the thread and edge index; refuse if phase 1 of stage 01 did not finish."""
    if not INDEX_METADATA_PATH.exists():
        raise FileNotFoundError(
            f"{INDEX_METADATA_PATH} is missing: run 01_generate_embeddings.py first.")
    meta = json.loads(INDEX_METADATA_PATH.read_text(encoding="utf-8"))
    mode = "r" if mmap else None
    idx = {name: np.load(path, mmap_mode=mode) for name, path in INDEX_FILES.items()}
    n, u = int(meta["n_threads"]), int(meta["n_unique_texts"])
    m, n_links = int(meta["n_edges"]), int(meta["n_links"])
    shapes = {"thread_keys": (n,), "doc_to_unique": (n,), "unique_counts": (u,),
              "unique_first_row": (u,), "edge_keys": (m, 2), "link_edge": (n_links,),
              "link_thread": (n_links,), "link_weight": (n_links,)}
    for name, shape in shapes.items():
        if idx[name].shape != shape:
            raise RuntimeError(f"{name}.npy has shape {idx[name].shape}, expected {shape}.")
    idx.update(n=n, u=u, m=m, n_links=n_links, meta=meta)
    return idx


def check_index_matches_table(conn, idx):
    """Cheap check for stages that do not stream all threads: same topic-thread count."""
    n_table = count_topic_threads(conn)
    if n_table != idx["n"]:
        raise RuntimeError(
            f"The database has {n_table:,} topic threads, the thread index {idx['n']:,}. "
            "The tables changed after stage 01; rerun the pipeline from 01.")


def check_keys(batch_keys, expected_keys, start_row):
    """Stop if the threads read from the database are not the indexed threads."""
    batch_keys = np.asarray(batch_keys, dtype=np.int64)
    expected_keys = np.asarray(expected_keys, dtype=np.int64)
    if batch_keys.shape != expected_keys.shape or not np.array_equal(batch_keys, expected_keys):
        raise RuntimeError(
            f"Row alignment failure at threads {start_row:,}-{start_row + len(batch_keys) - 1:,}: "
            "the database rows differ from thread_keys.npy. The tables changed after "
            "stage 01; rerun the pipeline from 01.")


# =============================================================================
# EDGE TOPIC: vote of thread topics
# =============================================================================

def edge_topic_vote(link_edge, link_topic, link_score, link_distance, m, k):
    """Edge topic = topic with the largest summed score among the edge's threads.

    link_score is the vote of each edge-thread link (interaction tweets for the
    weighted variant, 1 for the unweighted one). Ties: smaller mean centroid
    distance of the topic's threads in that edge, then lower topic number.

    Returns (edge_topic, dominance): dominance = winning score / edge's total score.
    Every edge 0..m-1 must have at least one link.
    """
    key = np.asarray(link_edge, dtype=np.int64) * k + np.asarray(link_topic, dtype=np.int64)
    uniq, inv = np.unique(key, return_inverse=True)
    inv = inv.ravel()
    score = np.bincount(inv, weights=np.asarray(link_score, dtype=np.float64))
    n_links = np.bincount(inv)
    mean_dist = np.bincount(inv, weights=np.asarray(link_distance, dtype=np.float64)) / n_links
    edge = uniq // k
    topic = uniq % k

    # Within each edge: highest score, then smallest mean distance, then lowest topic.
    order = np.lexsort((topic, mean_dist, -score, edge))
    first = np.ones(len(order), dtype=bool)
    first[1:] = edge[order][1:] != edge[order][:-1]
    winners = order[first]
    if len(winners) != m or not np.array_equal(edge[winners], np.arange(m)):
        raise RuntimeError("Some edges have no topic thread; the edge index is inconsistent.")

    total = np.bincount(edge, weights=score, minlength=m)
    return topic[winners].astype(np.int16), (score[winners] / total).astype(np.float32)


# =============================================================================
# FINAL MODELS
# =============================================================================

def final_models():
    """Sorted [(K, seed), ...] from FINAL_MODELS; refuse an empty setting."""
    if not FINAL_MODELS:
        raise RuntimeError(
            "FINAL_MODELS is empty. Inspect the 04 outputs and set it in "
            "pipeline_config.py, e.g. FINAL_MODELS = {175: 12345}.")
    return sorted((int(k), int(s)) for k, s in FINAL_MODELS.items())


def model_dir(k):
    path = KMEANS_DIR / "final_models" / f"k{k}"
    path.mkdir(parents=True, exist_ok=True)
    return path


# =============================================================================
# ARRAY UTILITIES
# =============================================================================

def save_npy_atomic(path, array):
    """np.save to a temporary file, then rename, so a crash never leaves half a file."""
    path = Path(path)
    tmp = path.with_name(path.stem + ".tmp.npy")
    np.save(tmp, array)
    os.replace(tmp, path)


def group_by_label(labels, k):
    """Indices of each label 0..k-1 with one sort instead of k scans.

    Returns (order, starts): the indices with label t are order[starts[t]:starts[t+1]].
    """
    labels = np.asarray(labels)
    order = np.argsort(labels, kind="stable")
    counts = np.bincount(labels, minlength=k)
    starts = np.concatenate([[0], np.cumsum(counts)])
    return order, starts


def weighted_sample(weights, size, seed):
    """Sample without replacement with probability proportional to weight.

    Efraimidis-Spirakis keys; returns sorted indices.
    """
    weights = np.asarray(weights, dtype=np.float64)
    n = len(weights)
    if size >= n:
        return np.arange(n)
    rng = np.random.default_rng(seed)
    keys = np.log(rng.random(n)) / weights
    idx = np.argpartition(keys, n - size)[n - size:]
    return np.sort(idx)


def fetch_texts_by_rows(conn, rows, thread_keys):
    """Stored texts of selected topic threads, looked up by conversation_id (no full scan).

    Returns {thread row: text}. Raises if any thread is missing or no longer a topic thread.
    """
    rows = np.unique(np.asarray(rows, dtype=np.int64))
    buf = io.StringIO()
    for r in rows:
        buf.write(f"{int(r)}\t{int(thread_keys[r])}\n")
    buf.seek(0)

    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS tmp_rows_by_key")
        cur.execute("CREATE TEMP TABLE tmp_rows_by_key (row_id BIGINT, conversation_id BIGINT)")
        cur.copy_expert("COPY tmp_rows_by_key FROM STDIN WITH (FORMAT text)", buf)
        cur.execute(f"""
            SELECT r.row_id, t.{THREAD_TEXT_COLUMN}
            FROM tmp_rows_by_key r
            JOIN {THREAD_TABLE} t
              ON t.city = '{CITY}' AND t.conversation_id = r.conversation_id
            WHERE {TOPIC_THREAD_CONDITION}
        """)
        out = {int(r): t for r, t in cur.fetchall()}
        cur.execute("DROP TABLE tmp_rows_by_key")
    conn.commit()

    if len(out) != len(rows):
        raise RuntimeError(f"Key lookup returned {len(out):,} of {len(rows):,} threads; "
                           "the tables changed after stage 01.")
    return out
