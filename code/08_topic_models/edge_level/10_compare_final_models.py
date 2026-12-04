#!/usr/bin/env python3
"""Cross-K comparison of the models in FINAL_MODELS (needs at least two).

For every pair of models:
- ARI and NMI of the thread topics (over threads and over distinct texts) and
  of the edge topics (weighted and unweighted);
- the topic x topic overlap table over threads (counts, shares of each topic,
  Jaccard).
Requires stages 05-06 for every model.

Outputs in umap_kmeans/cross_k_comparison/:
    model_comparison.csv, pairwise_similarity.csv, topic_diagnostics_k{K}.csv,
    overlap_threads_k{A}_k{B}.csv
"""

from itertools import combinations

import numpy as np
import pandas as pd
from scipy.special import xlogy

from pipeline_config import KMEANS_DIR
from topic_utils import final_models, load_index, log, model_dir

OUT = KMEANS_DIR / "cross_k_comparison"
CHUNK = 1_000_000


def contingency(a, b, ka, kb):
    c = np.zeros((ka, kb), dtype=np.int64)
    for s in range(0, len(a), CHUNK):
        aa = np.asarray(a[s:s + CHUNK], dtype=np.int64)
        bb = np.asarray(b[s:s + CHUNK], dtype=np.int64)
        c += np.bincount(aa * kb + bb, minlength=ka * kb).reshape(ka, kb)
    return c


def ari_nmi(c):
    c = c.astype(np.float64)
    a, b, n = c.sum(axis=1), c.sum(axis=0), c.sum()
    pairs = lambda x: np.sum(x * (x - 1) / 2)
    expected = pairs(a) * pairs(b) / (n * (n - 1) / 2)
    den = (pairs(a) + pairs(b)) / 2 - expected
    ari = (pairs(c) - expected) / den if den else 1.0
    p = c / n
    ha, hb = -xlogy(a / n, a / n).sum(), -xlogy(b / n, b / n).sum()
    mi = ha + hb + xlogy(p, p).sum()
    return ari, (2 * mi / (ha + hb) if ha + hb else 1.0)


def main():
    models = final_models()
    if len(models) < 2:
        log("Only one model in FINAL_MODELS; nothing to compare.")
        return
    OUT.mkdir(parents=True, exist_ok=True)
    idx = load_index()
    n, u, m = idx["n"], idx["u"], idx["m"]

    labels, summaries = {}, []
    for k, seed in models:
        out = model_dir(k)
        lab = {
            "threads": np.load(out / f"thread_topics_k{k}.npy", mmap_mode="r"),
            "unique": np.load(out / f"topics_unique_k{k}.npy"),
            "edges_weighted": np.load(out / f"edge_topic_weighted_k{k}.npy"),
            "edges_unweighted": np.load(out / f"edge_topic_unweighted_k{k}.npy"),
        }
        if (lab["threads"].shape != (n,) or lab["unique"].shape != (u,)
                or lab["edges_weighted"].shape != (m,)):
            raise RuntimeError(f"K={k}: label arrays do not match the index; rerun 05.")
        labels[k] = lab

        d = pd.read_csv(out / f"confidence_topic_summary_k{k}.csv")
        threads = d.n_threads.to_numpy()
        edges = np.bincount(lab["edges_weighted"], minlength=k)
        dom = np.load(out / f"edge_dominance_weighted_k{k}.npy")
        summaries.append(dict(
            k=k, seed=seed, n_threads=n, n_unique_texts=u, n_edges=m,
            min_topic_threads=threads.min(), median_topic_threads=np.median(threads),
            max_topic_threads=threads.max(), largest_topic_share_threads=threads.max() / n,
            effective_n_topics_threads=float(np.exp(-xlogy(threads / n, threads / n).sum())),
            largest_topic_share_edges=edges.max() / m,
            effective_n_topics_edges=float(np.exp(-xlogy(edges / m, edges / m).sum())),
            mean_edge_dominance_weighted=float(dom.mean()),
            median_of_topic_median_distance=float(d.median_assigned_distance.median()),
            low_confidence_share_threads=d.low_confidence_thread_n.sum() / n))
        d.insert(0, "k", k)
        d.to_csv(OUT / f"topic_diagnostics_k{k}.csv", index=False)
    pd.DataFrame(summaries).to_csv(OUT / "model_comparison.csv", index=False)

    rows = []
    ks = [k for k, _ in models]
    for ka, kb in combinations(ks, 2):
        row = dict(k_a=ka, k_b=kb)
        for level in ("threads", "unique", "edges_weighted", "edges_unweighted"):
            c = contingency(labels[ka][level], labels[kb][level], ka, kb)
            row[f"ari_{level}"], row[f"nmi_{level}"] = ari_nmi(c)
            if level == "threads":
                i, j = np.nonzero(c)
                v = c[i, j]
                row_tot, col_tot = c.sum(axis=1), c.sum(axis=0)
                pd.DataFrame(dict(topic_a=i, topic_b=j, n_overlap=v,
                                  share_of_a=v / row_tot[i], share_of_b=v / col_tot[j],
                                  jaccard=v / (row_tot[i] + col_tot[j] - v))
                             ).to_csv(OUT / f"overlap_threads_k{ka}_k{kb}.csv", index=False)
        rows.append(row)
        log(f"K={ka} vs K={kb}: ARI threads={row['ari_threads']:.4f}, "
            f"edges (weighted)={row['ari_edges_weighted']:.4f}")
    pd.DataFrame(rows).to_csv(OUT / "pairwise_similarity.csv", index=False)
    log("DONE")


if __name__ == "__main__":
    main()
