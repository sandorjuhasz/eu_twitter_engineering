#!/usr/bin/env python3
"""Train UMAP on a deterministic sample of up to 5,000,000 distinct thread-text embeddings.

The sample is drawn uniformly from distinct thread texts (not from threads), so a
text shared by many threads counts once when UMAP learns the manifold.

Saves under shared/:
- umap_train_indices.npy      distinct-text ids of the training sample (sorted)
- umap_model_train.pkl        fitted UMAP model
- umap_train_coordinates.npy  training coordinates
- umap_train_metadata.json

The transform of all distinct texts is done by 03_transform_full_corpus_umap.py.
"""

import gc
import json
import pickle
import shutil
import time

import numpy as np

from pipeline_config import (
    SHARED_DIR, EMBEDDING_DIM, UMAP_TRAIN_SIZE, UMAP_RANDOM_STATE, UMAP_N_NEIGHBORS,
    UMAP_N_COMPONENTS, UMAP_MIN_DIST, UMAP_METRIC,
)
from topic_utils import log

EMBEDDINGS_PATH = SHARED_DIR / "embeddings_unique_384d.npy"
EMBEDDING_METADATA_PATH = SHARED_DIR / "embedding_metadata.json"

SAMPLE_INDICES_PATH = SHARED_DIR / "umap_train_indices.npy"
MODEL_PATH = SHARED_DIR / "umap_model_train.pkl"
TRAIN_COORDS_PATH = SHARED_DIR / "umap_train_coordinates.npy"
METADATA_PATH = SHARED_DIR / "umap_train_metadata.json"


def gib(n_bytes):
    return n_bytes / (1024 ** 3)


def available_ram_bytes():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def resource_status(label):
    disk = shutil.disk_usage(SHARED_DIR)
    ram = available_ram_bytes()
    ram_text = f"{gib(ram):.1f} GiB" if ram is not None else "unknown"
    log(f"[{label}] available RAM={ram_text}; disk free={gib(disk.free):.1f} GiB")


def load_embeddings():
    if not EMBEDDING_METADATA_PATH.exists():
        raise FileNotFoundError("Embeddings are not complete: run 01_generate_embeddings.py.")
    embeddings = np.load(EMBEDDINGS_PATH, mmap_mode="r")
    meta = json.loads(EMBEDDING_METADATA_PATH.read_text())
    if embeddings.shape != (int(meta["n_unique_texts"]), EMBEDDING_DIM):
        raise RuntimeError(f"Unexpected embedding shape {embeddings.shape}.")
    return embeddings, meta


def get_sample_indices(n_unique):
    sample_size = min(UMAP_TRAIN_SIZE, n_unique)
    if SAMPLE_INDICES_PATH.exists():
        indices = np.load(SAMPLE_INDICES_PATH)
        if len(indices) != sample_size or indices.max() >= n_unique:
            raise RuntimeError("Cached UMAP sample does not match the current embeddings.")
        log(f"Using cached sample indices: {SAMPLE_INDICES_PATH}")
        return indices

    log(f"Drawing deterministic sample: {sample_size:,} / {n_unique:,} distinct texts")
    rng = np.random.default_rng(UMAP_RANDOM_STATE)
    indices = np.sort(rng.choice(n_unique, size=sample_size, replace=False))
    np.save(SAMPLE_INDICES_PATH, indices)
    return indices


def main():
    resource_status("START")
    embeddings, emb_meta = load_embeddings()
    n_unique = embeddings.shape[0]

    if MODEL_PATH.exists() and TRAIN_COORDS_PATH.exists() and METADATA_PATH.exists():
        meta = json.loads(METADATA_PATH.read_text())
        if meta.get("index_created") == emb_meta["index_created"]:
            log("UMAP model and training coordinates already exist; skipping fit.")
            return
        raise RuntimeError("UMAP outputs belong to an older index; remove them first.")

    indices = get_sample_indices(n_unique)
    log(f"Materializing training sample: ~{gib(len(indices) * EMBEDDING_DIM * 4):.1f} GiB")
    sample = np.asarray(embeddings[indices], dtype=np.float32)
    resource_status("SAMPLE READY")

    from umap import UMAP
    reducer = UMAP(
        n_neighbors=UMAP_N_NEIGHBORS,
        n_components=UMAP_N_COMPONENTS,
        min_dist=UMAP_MIN_DIST,
        metric=UMAP_METRIC,
        random_state=UMAP_RANDOM_STATE,
        low_memory=True,
        verbose=True,
    )
    log(f"FITTING UMAP ON {len(sample):,} DISTINCT-TEXT EMBEDDINGS")
    started = time.time()
    reduced = reducer.fit_transform(sample).astype(np.float32, copy=False)
    fit_minutes = (time.time() - started) / 60
    log(f"UMAP fit completed in {fit_minutes:.2f} min.")
    resource_status("UMAP FIT END")

    np.save(TRAIN_COORDS_PATH, reduced)
    with open(MODEL_PATH, "wb") as f:
        pickle.dump(reducer, f, protocol=pickle.HIGHEST_PROTOCOL)
    METADATA_PATH.write_text(json.dumps({
        "n_unique_texts": int(n_unique),
        "training_n": int(len(sample)),
        "index_created": emb_meta["index_created"],
        "random_state": UMAP_RANDOM_STATE,
        "n_neighbors": UMAP_N_NEIGHBORS,
        "n_components": UMAP_N_COMPONENTS,
        "min_dist": UMAP_MIN_DIST,
        "metric": UMAP_METRIC,
        "low_memory": True,
        "fit_minutes": fit_minutes,
    }, indent=2))
    log(f"Saved UMAP model, training coordinates and metadata under {SHARED_DIR}")

    del reduced, reducer, sample
    gc.collect()
    log("DONE")


if __name__ == "__main__":
    main()
