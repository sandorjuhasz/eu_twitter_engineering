#!/usr/bin/env python3
"""Restartable UMAP transform of all distinct-text embeddings with the fitted model.

Writes shared/umap_5d_unique.npy (n_unique_texts, 5). Thread-level coordinates
are never stored: thread i has the coordinates of its distinct text
doc_to_unique[i].
"""

import gc
import json
import pickle
import time

import numpy as np

from pipeline_config import SHARED_DIR, EMBEDDING_DIM, UMAP_N_COMPONENTS, UMAP_TRANSFORM_CHUNK
from topic_utils import log

EMBEDDINGS_PATH = SHARED_DIR / "embeddings_unique_384d.npy"
UMAP_MODEL_PATH = SHARED_DIR / "umap_model_train.pkl"
UMAP_TRAIN_METADATA_PATH = SHARED_DIR / "umap_train_metadata.json"
OUTPUT_PATH = SHARED_DIR / "umap_5d_unique.npy"
PROGRESS_PATH = SHARED_DIR / "umap_transform_progress.json"
METADATA_PATH = SHARED_DIR / "umap_transform_metadata.json"


def main():
    if not UMAP_TRAIN_METADATA_PATH.exists():
        raise FileNotFoundError("UMAP is not trained: run 02_train_umap_5m.py.")
    train_meta = json.loads(UMAP_TRAIN_METADATA_PATH.read_text())
    index_created = train_meta["index_created"]

    embeddings = np.load(EMBEDDINGS_PATH, mmap_mode="r")
    n = embeddings.shape[0]
    if embeddings.shape[1] != EMBEDDING_DIM or n != int(train_meta["n_unique_texts"]):
        raise RuntimeError(f"Embedding shape {embeddings.shape} does not match the UMAP model.")

    # Resume, finish, or start
    if OUTPUT_PATH.exists():
        output = np.lib.format.open_memmap(OUTPUT_PATH, mode="r+")
        if output.shape != (n, UMAP_N_COMPONENTS):
            raise RuntimeError(f"Existing output shape {output.shape} is unexpected.")
        if not PROGRESS_PATH.exists():
            meta = json.loads(METADATA_PATH.read_text()) if METADATA_PATH.exists() else {}
            if meta.get("index_created") == index_created:
                log("umap_5d_unique.npy already complete; nothing to do.")
                return
            raise RuntimeError("UMAP output exists without matching completion metadata.")
        progress = json.loads(PROGRESS_PATH.read_text())
        if progress.get("index_created") != index_created:
            raise RuntimeError("UMAP transform progress belongs to an older index.")
        row = int(progress["completed_rows"])
        log(f"Resuming at distinct text {row:,}.")
    else:
        if PROGRESS_PATH.exists():
            raise RuntimeError("Progress file exists but umap_5d_unique.npy is missing.")
        output = np.lib.format.open_memmap(OUTPUT_PATH, mode="w+", dtype=np.float32,
                                           shape=(n, UMAP_N_COMPONENTS))
        row = 0

    log(f"Loading fitted UMAP model: {UMAP_MODEL_PATH}")
    with open(UMAP_MODEL_PATH, "rb") as f:
        reducer = pickle.load(f)
    if reducer.n_components != UMAP_N_COMPONENTS:
        raise RuntimeError(f"UMAP n_components={reducer.n_components}, expected {UMAP_N_COMPONENTS}")

    def save_progress(completed):
        PROGRESS_PATH.write_text(json.dumps({
            "completed_rows": int(completed), "n_unique_texts": int(n),
            "index_created": index_created}, indent=2))

    save_progress(row)
    started, start_row = time.time(), row
    while row < n:
        end = min(row + UMAP_TRANSFORM_CHUNK, n)
        output[row:end] = reducer.transform(
            np.asarray(embeddings[row:end], dtype=np.float32)).astype(np.float32, copy=False)
        output.flush()
        row = end
        save_progress(row)
        rate = (row - start_row) / max(time.time() - started, 1e-9)
        eta = (n - row) / rate / 3600 if rate else float("nan")
        log(f"  {row:,}/{n:,} ({row / n:.2%}); {rate:.1f} texts/s; ETA={eta:.1f} h")
        if (row // UMAP_TRANSFORM_CHUNK) % 10 == 0:
            gc.collect()

    output.flush()
    METADATA_PATH.write_text(json.dumps({
        "n_unique_texts": int(n),
        "umap_dimensions": UMAP_N_COMPONENTS,
        "chunk_size": UMAP_TRANSFORM_CHUNK,
        "index_created": index_created,
        "umap_model_path": str(UMAP_MODEL_PATH),
    }, indent=2))
    PROGRESS_PATH.unlink(missing_ok=True)
    log(f"Full transform complete: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
