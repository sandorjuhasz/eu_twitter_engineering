#!/usr/bin/env python3
"""Topic-specific robust distance diagnostics for the selected final model."""
import json
import numpy as np
import pandas as pd
from pipeline_config import *

FINAL = KMEANS_DIR / "final_model"


def main():
    k = int(FINAL_K)
    labels_path = FINAL / f"topics_k{k}.npy"
    distances_path = FINAL / f"assigned_centroid_distance_k{k}.npy"
    if not labels_path.exists() or not distances_path.exists():
        raise FileNotFoundError(
            "Canonical final labels/distances are missing. Run "
            "05_finalize_selected_model.py first; it is restart-safe and does not refit KMeans."
        )

    labels = np.load(labels_path, mmap_mode="r")
    distances = np.load(distances_path, mmap_mode="r")
    n = len(labels)
    if len(distances) != n:
        raise RuntimeError("Label/distance length mismatch.")

    med = np.empty(k)
    mad = np.empty(k)
    den = np.empty(k)
    scale_method = []
    counts = np.bincount(np.asarray(labels), minlength=k)
    for t in range(k):
        d = np.asarray(distances[labels == t], dtype=np.float32)
        if len(d) == 0:
            raise RuntimeError(f"Empty topic {t}")
        med[t] = np.median(d)
        mad[t] = np.median(np.abs(d - med[t]))
        if not np.isfinite(d).all():
            raise RuntimeError(f"Non-finite distances for topic {t}")
        if mad[t] > 0:
            den[t] = MAD_SCALE * mad[t]
            method = "mad"
        else:
            q25, q75 = np.quantile(d, [0.25, 0.75])
            iqr = q75 - q25
            if iqr > 0:
                den[t] = iqr / 1.349
                method = "iqr"
            elif np.ptp(d) > 0:
                den[t] = np.std(d, dtype=np.float64)
                method = "std"
            else:
                den[t] = 1.0  # Constant distances yield exactly zero scores.
                method = "constant"
            print(f"WARNING: topic {t}: MAD=0; fallback={method}; n={len(d):,}", flush=True)
        scale_method.append(method)

    zpath = FINAL / f"robust_z_k{k}.npy"
    z = np.lib.format.open_memmap(zpath, mode="w+", dtype=np.float32, shape=(n,))
    for s in range(0, n, ASSIGN_CHUNK_SIZE):
        e = min(s + ASSIGN_CHUNK_SIZE, n)
        lab = np.asarray(labels[s:e], dtype=np.intp)
        z[s:e] = (
            (np.asarray(distances[s:e]) - med[lab]) / den[lab]
        ).astype(np.float32)
    z.flush()

    cutoff = float(np.quantile(np.asarray(z), LOW_CONFIDENCE_QUANTILE))
    lpath = FINAL / f"low_confidence_k{k}.npy"
    low = np.lib.format.open_memmap(lpath, mode="w+", dtype=np.bool_, shape=(n,))
    low[:] = (np.asarray(z) >= cutoff) & (np.asarray(z) > 0)
    low.flush()

    rows = []
    for t in range(k):
        m = labels == t
        d = np.asarray(distances[m])
        zz = np.asarray(z[m])
        ll = np.asarray(low[m])
        rows.append({
            "topic": t,
            "n_documents": int(counts[t]),
            "share": counts[t] / n,
            "median_assigned_distance": med[t],
            "mad_assigned_distance": mad[t],
            "scale_method": scale_method[t],
            "effective_distance_scale": den[t] if scale_method[t] != "constant" else 0.0,
            "mean_assigned_distance": float(d.mean()),
            "mean_robust_z": float(zz.mean()),
            "median_robust_z": float(np.median(zz)),
            "low_confidence_n": int(ll.sum()),
            "low_confidence_share": float(ll.mean()),
        })

    pd.DataFrame(rows).to_csv(
        FINAL / f"confidence_topic_summary_k{k}.csv", index=False
    )
    (FINAL / "confidence_metadata.json").write_text(
        json.dumps({
            "k": k,
            "fit_seed": int(FINAL_FIT_SEED),
            "mad_scale": MAD_SCALE,
            "low_confidence_quantile": LOW_CONFIDENCE_QUANTILE,
            "robust_z_cutoff": cutoff,
            "scale_fallback_order": ["mad", "iqr", "std", "constant"],
            "low_confidence_rule": "z >= cutoff and z > 0",
            "scale_method_counts": {m: scale_method.count(m) for m in sorted(set(scale_method))},
        }, indent=2),
        encoding="utf-8",
    )
    print("DONE")


if __name__ == "__main__":
    main()
