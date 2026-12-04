#!/usr/bin/env python3
"""Finalize every model in FINAL_MODELS ({K: fit_seed}): thread topics and edge topics.

Never refits KMeans. For each model, in umap_kmeans/final_models/k{K}/:

Thread topics
    kmeans_k{K}_seed{SEED}.pkl                   copy (hard link) of the selected fit
    topics_unique_k{K}.npy                       topic of each distinct thread text (int16)
    assigned_centroid_distance_unique_k{K}.npy   its distance to the centroid (UMAP space)
    thread_topics_k{K}.npy                       topic of each topic thread (thread index order)
    thread_distance_k{K}.npy                     same distance, per thread

Edge topics (edge index order, see edge_keys.npy)
    edge_topic_weighted_k{K}.npy      majority thread topic, each thread weighted by the
                                      edge's interaction tweets in it
    edge_dominance_weighted_k{K}.npy  share of that topic in the edge's weight (0-1)
    edge_topic_unweighted_k{K}.npy    majority thread topic, one vote per thread
    edge_dominance_unweighted_k{K}.npy  share of the edge's threads in that topic (0-1)
    Ties: smaller mean centroid distance of the topic's threads, then lower topic number.

Shared, written once (shared/):
    edge_n_topic_threads.npy   topic threads of each edge
    edge_aggregated.npy        True if the edge has more than one topic thread, i.e. its
                               edge topic comes from a vote, not from a single thread

Summary
    topic_sizes_k{K}.csv       threads, distinct texts, weight and edges per topic
    final_model_metadata.json  written last; marks the model as complete

Centroid distance is not a probability that a topic is correct.
"""

import json
import os
import shutil

import joblib
import numpy as np
import pandas as pd

from pipeline_config import SHARED_DIR, KMEANS_DIR, ASSIGN_CHUNK_SIZE, DUPLICATE_WEIGHTING
from topic_utils import (
    duplicate_weights, edge_topic_vote, final_models, load_index, log, model_dir,
    save_npy_atomic,
)

X_PATH = SHARED_DIR / "umap_5d_unique.npy"
SEL_DIR = KMEANS_DIR / "k_selection"
EDGE_N_TOPIC_THREADS_PATH = SHARED_DIR / "edge_n_topic_threads.npy"
EDGE_AGGREGATED_PATH = SHARED_DIR / "edge_aggregated.npy"


def link_or_copy(src, dst):
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def edge_flags(idx):
    """Topic threads per edge and the aggregation flag (independent of K)."""
    n_topic_threads = np.bincount(np.asarray(idx["link_edge"]), minlength=idx["m"])
    save_npy_atomic(EDGE_N_TOPIC_THREADS_PATH, n_topic_threads.astype(np.int32))
    save_npy_atomic(EDGE_AGGREGATED_PATH, n_topic_threads > 1)
    log(f"{idx['m']:,} edges with a topic thread; {(n_topic_threads > 1).sum():,} "
        f"({(n_topic_threads > 1).mean():.1%}) get their edge topic by vote")


def finalize(k, seed, idx, x, weights):
    out = model_dir(k)
    meta_path = out / "final_model_metadata.json"
    index_created = idx["meta"]["created"]
    if meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if meta.get("fit_seed") == seed and meta.get("index_created") == index_created:
            log(f"K={k}: already finalized with seed {seed}; skipping.")
            return
        meta_path.unlink()   # different seed or data: rebuild below

    src = SEL_DIR / f"kmeans_k{k}_seed{seed}.pkl"
    if not src.exists():
        raise FileNotFoundError(f"{src} not found: K={k}, seed={seed} was not fitted in stage 04.")
    model = joblib.load(src)
    if len(model.cluster_centers_) != k:
        raise RuntimeError(f"{src} has {len(model.cluster_centers_)} centers, expected {k}.")
    model_out = out / f"kmeans_k{k}_seed{seed}.pkl"
    link_or_copy(src, model_out)

    # -------------------------------------------------------------------------
    # Thread topics: assign distinct texts, then expand to threads
    # -------------------------------------------------------------------------
    u = idx["u"]
    centers = np.asarray(model.cluster_centers_, dtype=np.float32)
    topics_unique = np.empty(u, dtype=np.int16)
    dist_unique = np.empty(u, dtype=np.float32)
    for start in range(0, u, ASSIGN_CHUNK_SIZE):
        end = min(start + ASSIGN_CHUNK_SIZE, u)
        chunk = x[start:end]
        lab = model.predict(chunk)
        delta = chunk - centers[lab]
        topics_unique[start:end] = lab
        dist_unique[start:end] = np.sqrt(np.einsum("ij,ij->i", delta, delta))

    doc_to_unique = np.asarray(idx["doc_to_unique"])
    thread_topics = topics_unique[doc_to_unique]
    thread_dist = dist_unique[doc_to_unique]
    log(f"K={k}: assigned {u:,} distinct texts -> {idx['n']:,} threads")

    # -------------------------------------------------------------------------
    # Edge topics: vote of the edge's thread topics, weighted and unweighted
    # -------------------------------------------------------------------------
    link_edge = np.asarray(idx["link_edge"])
    link_thread = np.asarray(idx["link_thread"])
    link_topic = thread_topics[link_thread]
    link_dist = thread_dist[link_thread]
    m = idx["m"]
    edge_topic_w, edge_dom_w = edge_topic_vote(
        link_edge, link_topic, np.asarray(idx["link_weight"]), link_dist, m, k)
    edge_topic_u, edge_dom_u = edge_topic_vote(
        link_edge, link_topic, np.ones(len(link_edge)), link_dist, m, k)
    agree = float((edge_topic_w == edge_topic_u).mean())
    log(f"K={k}: edge topics for {m:,} edges; weighted and unweighted agree for {agree:.1%}")

    arrays = {
        f"topics_unique_k{k}.npy": topics_unique,
        f"assigned_centroid_distance_unique_k{k}.npy": dist_unique,
        f"thread_topics_k{k}.npy": thread_topics,
        f"thread_distance_k{k}.npy": thread_dist,
        f"edge_topic_weighted_k{k}.npy": edge_topic_w,
        f"edge_dominance_weighted_k{k}.npy": edge_dom_w,
        f"edge_topic_unweighted_k{k}.npy": edge_topic_u,
        f"edge_dominance_unweighted_k{k}.npy": edge_dom_u,
    }
    for name, array in arrays.items():
        save_npy_atomic(out / name, array)

    # -------------------------------------------------------------------------
    # Topic sizes
    # -------------------------------------------------------------------------
    n_threads = np.bincount(thread_topics, minlength=k)
    n_unique = np.bincount(topics_unique, minlength=k)
    weight = np.bincount(topics_unique, weights=weights, minlength=k)
    dist_sum = np.bincount(topics_unique, weights=dist_unique.astype(np.float64), minlength=k)
    edges_w = np.bincount(edge_topic_w, minlength=k)
    edges_u = np.bincount(edge_topic_u, minlength=k)
    if (n_unique == 0).any():
        log(f"WARNING K={k}: empty topics {np.flatnonzero(n_unique == 0).tolist()}")
    pd.DataFrame({
        "topic": np.arange(k),
        "n_threads": n_threads,
        "share_threads": n_threads / idx["n"],
        "n_unique_texts": n_unique,
        "weight": weight,
        "share_weight": weight / weights.sum(),
        "mean_assigned_distance_unique": np.divide(dist_sum, n_unique, out=np.full(k, np.nan),
                                                   where=n_unique > 0),
        "n_edges_weighted": edges_w,
        "share_edges_weighted": edges_w / m,
        "mean_dominance_weighted": np.divide(
            np.bincount(edge_topic_w, weights=edge_dom_w, minlength=k), edges_w,
            out=np.full(k, np.nan), where=edges_w > 0),
        "n_edges_unweighted": edges_u,
        "share_edges_unweighted": edges_u / m,
    }).to_csv(out / f"topic_sizes_k{k}.csv", index=False)

    meta_path.write_text(json.dumps({
        "selection_mode": "manual (FINAL_MODELS)",
        "k": k,
        "fit_seed": seed,
        "n_threads": idx["n"],
        "n_unique_texts": u,
        "n_edges": m,
        "edge_topic_agreement_weighted_unweighted": agree,
        "duplicate_weighting": DUPLICATE_WEIGHTING,
        "edge_topic_rule": "majority of thread topics; weighted = interaction tweets per "
                           "thread, unweighted = one vote per thread; ties: smaller mean "
                           "centroid distance, then lower topic number",
        "index_created": index_created,
        "model_path": str(model_out),
        "source_fit_path": str(src),
    }, indent=2), encoding="utf-8")
    log(f"K={k}: DONE (seed {seed})")


def main():
    idx = load_index()
    x = np.asarray(np.load(X_PATH, mmap_mode="r"), dtype=np.float32)
    if len(x) != idx["u"]:
        raise RuntimeError(f"umap_5d_unique.npy has {len(x):,} rows; expected {idx['u']:,}.")
    weights = duplicate_weights(idx["unique_counts"])
    edge_flags(idx)
    for k, seed in final_models():
        finalize(k, seed, idx, x, weights)
    log("DONE")


if __name__ == "__main__":
    main()
