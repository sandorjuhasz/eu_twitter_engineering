#!/usr/bin/env python3
"""Build the thread and edge index and embed every distinct thread text once.

Population: topic threads of thread_table (thread_text_category = 'topic') with
at least one edge-thread link, in ORDER_COLS order. Model text: the stored cleaned thread text without @USER
placeholders (topic_utils.model_text).

Phase 1a - thread index (one pass over the thread texts, no model):
    thread_keys.npy       conversation_id of every topic thread (alignment check
                          for all later stages)
    doc_to_unique.npy     distinct-text id of every thread
    unique_counts.npy     number of threads sharing each distinct text
    unique_first_row.npy  first thread of each distinct text (ids follow first occurrence)

Phase 1b - edge index (from LINK_TABLE, topic threads only):
    edge_keys.npy         user_id1, user_id2 of every edge with a topic thread
    link_edge.npy, link_thread.npy, link_weight.npy
                          edge, thread row and interaction tweets of every
                          edge-thread link; stage 05 turns thread topics into
                          edge topics with them
    index_metadata.json   written last; marks phase 1 as complete

Phase 2 - embeddings of distinct thread texts (restartable):
    embeddings_unique_384d.npy   (n_unique_texts, 384) float32
    embedding_progress.json      while running
    embedding_metadata.json      on completion
"""

import gc
import json
import time
from datetime import datetime

import numpy as np

from pipeline_config import (
    CITY, LINK_TABLE, THREAD_TABLE, THREAD_CATEGORY_COLUMN, TOPIC_CATEGORY,
    ORDER_COLS, SHARED_DIR, MODEL_NAME, MAX_SEQ_LENGTH, EMBEDDING_DIM, EMBED_BATCH_SIZE,
    DB_FETCH_SIZE, EMBED_FLUSH_EVERY, STRIP_MENTIONS_FOR_MODEL,
)
from topic_utils import (
    INDEX_FILES, INDEX_METADATA_PATH, check_keys, connect, count_topic_threads, load_index,
    log, model_text, save_npy_atomic, stream_topic_threads, text_digest,
)

EMBEDDINGS_PATH = SHARED_DIR / "embeddings_unique_384d.npy"
PROGRESS_PATH = SHARED_DIR / "embedding_progress.json"
METADATA_PATH = SHARED_DIR / "embedding_metadata.json"
LINK_FETCH_SIZE = 200_000


# =============================================================================
# PHASE 1a: THREAD INDEX
# =============================================================================

def build_thread_index(conn, n):
    log(f"PHASE 1a: indexing {n:,} topic threads")
    keys = np.empty(n, dtype=np.int64)
    digests = np.empty((n, 16), dtype=np.uint8)
    row = 0
    started = time.time()
    for rows in stream_topic_threads(conn, DB_FETCH_SIZE, name="index_stream"):
        end = row + len(rows)
        if end > n:
            raise RuntimeError("More topic threads than counted; the table is changing.")
        keys[row:end] = [r[0] for r in rows]
        digests[row:end] = np.frombuffer(
            b"".join(text_digest(model_text(r[1])) for r in rows), dtype=np.uint8
        ).reshape(-1, 16)
        row = end
        if row % 1_000_000 < DB_FETCH_SIZE:
            rate = row / max(time.time() - started, 1e-9)
            log(f"  indexed {row:,}/{n:,} ({row / n:.1%}); {rate:,.0f} threads/s")
    conn.commit()
    if row != n:
        raise RuntimeError(f"Row mismatch while indexing threads: {row:,} vs {n:,}")
    if n > 1 and not np.all(np.diff(keys) > 0):
        raise RuntimeError("thread_keys are not strictly increasing; check ORDER_COLS.")

    # Distinct texts; ids are renumbered in order of first occurrence so that
    # phase 2 can stream the threads once, in order, and resume by OFFSET.
    log("  finding distinct thread texts")
    view = np.ascontiguousarray(digests).view("V16").ravel()
    _, first_row, inverse, counts = np.unique(
        view, return_index=True, return_inverse=True, return_counts=True)
    del view, digests
    order = np.argsort(first_row, kind="stable")
    new_id = np.empty_like(order)
    new_id[order] = np.arange(len(order))
    return {
        "thread_keys": keys,
        "doc_to_unique": new_id[inverse.ravel()].astype(np.int32),
        "unique_first_row": first_row[order].astype(np.int64),
        "unique_counts": counts[order].astype(np.int64),
    }


# =============================================================================
# PHASE 1b: EDGE INDEX
# =============================================================================

def build_edge_index(conn, thread_keys):
    link_from = (f"FROM {LINK_TABLE} AS l "
                 f"JOIN {THREAD_TABLE} AS th "
                 f"  ON th.city = l.city AND th.conversation_id = l.conversation_id "
                 f"WHERE l.city = %s AND th.{THREAD_CATEGORY_COLUMN} = %s")
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) {link_from}", (CITY, TOPIC_CATEGORY))
        n_links = int(cur.fetchone()[0])
    conn.commit()
    log(f"PHASE 1b: indexing {n_links:,} edge-thread links of topic threads")

    u1 = np.empty(n_links, dtype=np.int64)
    u2 = np.empty(n_links, dtype=np.int64)
    conv = np.empty(n_links, dtype=np.int64)
    weight = np.empty(n_links, dtype=np.int32)
    cur = conn.cursor(name="link_stream")
    cur.itersize = LINK_FETCH_SIZE
    cur.execute(f"SELECT l.user_id1, l.user_id2, l.conversation_id, l.n_interaction_tweets "
                f"{link_from} ORDER BY l.user_id1, l.user_id2, l.conversation_id",
                (CITY, TOPIC_CATEGORY))
    row = 0
    while True:
        rows = cur.fetchmany(LINK_FETCH_SIZE)
        if not rows:
            break
        block = np.asarray(rows, dtype=np.int64)
        end = row + len(block)
        u1[row:end], u2[row:end], conv[row:end] = block[:, 0], block[:, 1], block[:, 2]
        weight[row:end] = block[:, 3]
        row = end
    cur.close()
    conn.commit()
    if row != n_links:
        raise RuntimeError(f"Link count mismatch: {row:,} vs {n_links:,}")

    # Thread row of every link
    link_thread = np.searchsorted(thread_keys, conv)
    if (link_thread >= len(thread_keys)).any() or not np.array_equal(thread_keys[link_thread], conv):
        raise RuntimeError("A link points to a thread missing from the thread index.")

    # Edge id of every link: links are ordered by edge, so ids change where the pair changes
    new_edge = np.ones(n_links, dtype=bool)
    new_edge[1:] = (u1[1:] != u1[:-1]) | (u2[1:] != u2[:-1])
    link_edge = np.cumsum(new_edge) - 1
    edge_keys = np.column_stack([u1[new_edge], u2[new_edge]])
    return {
        "edge_keys": edge_keys,
        "link_edge": link_edge.astype(np.int32),
        "link_thread": link_thread.astype(np.int32),
        "link_weight": weight,
    }


def build_index(conn):
    n = count_topic_threads(conn)
    if INDEX_METADATA_PATH.exists():
        idx = load_index()
        if idx["n"] != n:
            raise RuntimeError(
                f"Existing thread index has {idx['n']:,} threads, the table has {n:,} topic "
                "threads. The tables changed: delete the shared/ outputs and rerun from 01.")
        log(f"Index already complete: {idx['n']:,} threads, {idx['u']:,} distinct texts, "
            f"{idx['m']:,} edges.")
        return idx["meta"]

    arrays = build_thread_index(conn, n)
    arrays.update(build_edge_index(conn, arrays["thread_keys"]))
    for name, array in arrays.items():
        save_npy_atomic(INDEX_FILES[name], array)

    counts = arrays["unique_counts"]
    threads_per_edge = np.bincount(arrays["link_edge"])
    meta = {
        "n_threads": int(n),
        "n_unique_texts": int(len(counts)),
        "threads_sharing_their_text": int(counts[counts > 1].sum()),
        "largest_duplicate_groups": [int(x) for x in np.sort(counts)[::-1][:10]],
        "n_edges": int(len(arrays["edge_keys"])),
        "n_links": int(len(arrays["link_edge"])),
        "n_aggregated_edges": int((threads_per_edge > 1).sum()),
        "model_text": "stored text without @USER" if STRIP_MENTIONS_FOR_MODEL else "stored text",
        "order": list(ORDER_COLS),
        "digest": "blake2b-128 of model text",
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    INDEX_METADATA_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"  {n:,} topic threads -> {meta['n_unique_texts']:,} distinct texts; "
        f"{meta['n_edges']:,} edges with a topic thread, {meta['n_aggregated_edges']:,} of them "
        f"with more than one (edge topic by vote)")
    return meta


# =============================================================================
# PHASE 2: EMBEDDINGS OF DISTINCT THREAD TEXTS
# =============================================================================

def embed_unique_texts(conn, index_meta):
    idx = load_index()
    u = idx["u"]
    first_rows = np.asarray(idx["unique_first_row"])
    index_created = index_meta["created"]

    if EMBEDDINGS_PATH.exists() and not PROGRESS_PATH.exists():
        if METADATA_PATH.exists():
            meta = json.loads(METADATA_PATH.read_text())
            out = np.load(EMBEDDINGS_PATH, mmap_mode="r")
            if (out.shape == (u, EMBEDDING_DIM) and meta.get("n_unique_texts") == u
                    and meta.get("index_created") == index_created):
                log("Embeddings already complete.")
                return
        raise RuntimeError("Embedding file exists without matching completion metadata; "
                           "refusing to assume it is complete.")
    if PROGRESS_PATH.exists() and not EMBEDDINGS_PATH.exists():
        raise RuntimeError("Embedding progress exists but the embedding array is missing.")

    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL_NAME)
    model.max_seq_length = MAX_SEQ_LENGTH

    if EMBEDDINGS_PATH.exists():
        progress = json.loads(PROGRESS_PATH.read_text())
        if progress.get("index_created") != index_created:
            raise RuntimeError("Embedding progress belongs to an older index.")
        out = np.lib.format.open_memmap(EMBEDDINGS_PATH, mode="r+")
        done = int(progress["completed_unique"])
    else:
        out = np.lib.format.open_memmap(EMBEDDINGS_PATH, mode="w+", dtype=np.float32,
                                        shape=(u, EMBEDDING_DIM))
        done = 0

    def save_progress(completed):
        PROGRESS_PATH.write_text(json.dumps({
            "completed_unique": int(completed), "n_unique_texts": int(u),
            "index_created": index_created}, indent=2))

    save_progress(done)   # before the first batch, so an interrupted run never looks complete
    if done == u:
        log("All distinct texts were already embedded.")
    else:
        start_row = int(first_rows[done])
        log(f"PHASE 2: embedding {u - done:,} of {u:,} distinct thread texts, "
            f"from thread {start_row:,}")
        p = done
        row = start_row
        last_flush = done
        started = time.time()
        for rows in stream_topic_threads(conn, DB_FETCH_SIZE, offset=start_row,
                                         name="embed_stream"):
            end = row + len(rows)
            check_keys([r[0] for r in rows], idx["thread_keys"][row:end], row)

            # First occurrences of distinct texts inside this batch
            p0 = p
            texts = []
            while p < u and first_rows[p] < end:
                texts.append(model_text(rows[int(first_rows[p] - row)][1]))
                p += 1
            if texts:
                out[p0:p] = model.encode(
                    texts, batch_size=EMBED_BATCH_SIZE, show_progress_bar=False,
                    convert_to_numpy=True, normalize_embeddings=False,
                ).astype(np.float32, copy=False)
            row = end

            if p - last_flush >= EMBED_FLUSH_EVERY or p == u:
                out.flush()
                save_progress(p)
                rate = (p - done) / max(time.time() - started, 1e-9)
                eta = (u - p) / rate / 3600 if rate else float("nan")
                log(f"  {p:,}/{u:,} distinct texts ({p / u:.2%}); {rate:.1f} texts/s; ETA={eta:.1f} h")
                last_flush = p
            if p == u:
                break   # the remaining threads only repeat texts already embedded
        conn.commit()
        if p != u:
            raise RuntimeError(f"Embedded {p:,} of {u:,} distinct texts; stream ended early.")

    out.flush()
    PROGRESS_PATH.unlink(missing_ok=True)
    METADATA_PATH.write_text(json.dumps({
        "n_threads": idx["n"],
        "n_unique_texts": u,
        "index_created": index_created,
        "embedding_model": MODEL_NAME,
        "max_seq_length": MAX_SEQ_LENGTH,
        "embedding_dim": EMBEDDING_DIM,
        "normalized": False,
    }, indent=2))
    del out, model
    gc.collect()


def main():
    SHARED_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        index_meta = build_index(conn)
        embed_unique_texts(conn, index_meta)
    finally:
        conn.close()
    log("DONE")


if __name__ == "__main__":
    main()
