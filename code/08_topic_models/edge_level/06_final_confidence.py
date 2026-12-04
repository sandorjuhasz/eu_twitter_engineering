#!/usr/bin/env python3
"""Topic-specific robust distance diagnostics for every model in FINAL_MODELS.

Thread level. The scale of each topic is estimated on its distinct thread
texts (median and MAD of the distance to the centroid), so a text repeated in
many threads cannot collapse the scale to zero. Threads inherit the score of
their distinct text. At edge level, the dominance from stage 05 shows how
clearly an edge belongs to its edge topic.

robust z = (distance - topic median) / (1.4826 * topic MAD)
Fallbacks when MAD = 0: IQR / 1.349, then standard deviation, then 1 (constant).

Low-confidence flag: z >= the LOW_CONFIDENCE_QUANTILE quantile of z over all
distinct texts, and z > 0. Because z is standardized within topic, the flag
marks the outer part of every topic; it is not a probability of being wrong.

Outputs per model (final_models/k{K}/):
    robust_z_unique_k{K}.npy, low_confidence_unique_k{K}.npy   per distinct text
    thread_robust_z_k{K}.npy, thread_low_confidence_k{K}.npy   per thread
    confidence_topic_summary_k{K}.csv, confidence_metadata.json
"""

import json

import numpy as np
import pandas as pd

from pipeline_config import MAD_SCALE, LOW_CONFIDENCE_QUANTILE
from topic_utils import (
    final_models, group_by_label, load_index, log, model_dir, save_npy_atomic,
)


def topic_scales(dist, order, starts, k):
    med, mad, den, method = np.empty(k), np.empty(k), np.empty(k), []
    for t in range(k):
        d = dist[order[starts[t]:starts[t + 1]]].astype(np.float64)
        if len(d) == 0:
            raise RuntimeError(f"Empty topic {t}")
        if not np.isfinite(d).all():
            raise RuntimeError(f"Non-finite distances in topic {t}")
        med[t] = np.median(d)
        mad[t] = np.median(np.abs(d - med[t]))
        if mad[t] > 0:
            den[t], m = MAD_SCALE * mad[t], "mad"
        else:
            q25, q75 = np.quantile(d, [0.25, 0.75])
            if q75 > q25:
                den[t], m = (q75 - q25) / 1.349, "iqr"
            elif np.ptp(d) > 0:
                den[t], m = np.std(d), "std"
            else:
                den[t], m = 1.0, "constant"
            log(f"WARNING topic {t}: MAD=0 over {len(d):,} distinct texts; fallback={m}")
        method.append(m)
    return med, mad, den, method


def confidence(k, seed, idx):
    out = model_dir(k)
    topics_u = np.load(out / f"topics_unique_k{k}.npy")
    dist_u = np.load(out / f"assigned_centroid_distance_unique_k{k}.npy")
    if len(topics_u) != idx["u"] or len(dist_u) != idx["u"]:
        raise RuntimeError(f"K={k}: final arrays do not match the index; rerun 05.")

    order, starts = group_by_label(topics_u, k)
    med, mad, den, method = topic_scales(dist_u, order, starts, k)

    z_u = ((dist_u - med[topics_u]) / den[topics_u]).astype(np.float32)
    cutoff = float(np.quantile(z_u, LOW_CONFIDENCE_QUANTILE))
    low_u = (z_u >= cutoff) & (z_u > 0)

    doc_to_unique = np.asarray(idx["doc_to_unique"])
    z, low = z_u[doc_to_unique], low_u[doc_to_unique]
    topics = topics_u[doc_to_unique]   # thread topics

    save_npy_atomic(out / f"robust_z_unique_k{k}.npy", z_u)
    save_npy_atomic(out / f"low_confidence_unique_k{k}.npy", low_u)
    save_npy_atomic(out / f"thread_robust_z_k{k}.npy", z)
    save_npy_atomic(out / f"thread_low_confidence_k{k}.npy", low)

    n_unique = np.diff(starts)
    n_threads = np.bincount(topics, minlength=k)
    low_unique = np.bincount(topics_u, weights=low_u, minlength=k)
    low_threads = np.bincount(topics, weights=low, minlength=k)
    mean_z_u = np.bincount(topics_u, weights=z_u.astype(np.float64), minlength=k) / n_unique
    pd.DataFrame({
        "topic": np.arange(k),
        "n_threads": n_threads,
        "share_threads": n_threads / idx["n"],
        "n_unique_texts": n_unique,
        "median_assigned_distance": med,
        "mad_assigned_distance": mad,
        "scale_method": method,
        "effective_distance_scale": np.where(np.array(method) == "constant", 0.0, den),
        "mean_robust_z_unique": mean_z_u,
        "low_confidence_unique_n": low_unique.astype(np.int64),
        "low_confidence_unique_share": low_unique / n_unique,
        "low_confidence_thread_n": low_threads.astype(np.int64),
        "low_confidence_thread_share": low_threads / np.maximum(n_threads, 1),
    }).to_csv(out / f"confidence_topic_summary_k{k}.csv", index=False)

    (out / "confidence_metadata.json").write_text(json.dumps({
        "k": k,
        "fit_seed": seed,
        "scale_estimated_on": "distinct texts",
        "mad_scale": MAD_SCALE,
        "low_confidence_quantile": LOW_CONFIDENCE_QUANTILE,
        "robust_z_cutoff": cutoff,
        "scale_fallback_order": ["mad", "iqr", "std", "constant"],
        "low_confidence_rule": "z >= cutoff and z > 0 (cutoff over distinct texts)",
        "scale_method_counts": {m: method.count(m) for m in sorted(set(method))},
        "low_confidence_share_unique": float(low_u.mean()),
        "low_confidence_share_threads": float(low.mean()),
    }, indent=2), encoding="utf-8")
    log(f"K={k}: cutoff z={cutoff:.3f}; low confidence {low_u.mean():.1%} of distinct texts, "
        f"{low.mean():.1%} of threads")


def main():
    idx = load_index()
    for k, seed in final_models():
        confidence(k, seed, idx)
    log("DONE")


if __name__ == "__main__":
    main()
