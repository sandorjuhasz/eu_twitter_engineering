#!/usr/bin/env python3
"""Full-corpus cross-K comparison using aligned label arrays and bounded-memory counts."""
from itertools import combinations
import numpy as np
import pandas as pd
from scipy.special import xlogy
from pipeline_config import KMEANS_DIR, SHARED_DIR
from run_multi_k import MODELS

ROOT = KMEANS_DIR / 'final_models'
OUT = KMEANS_DIR / 'cross_k_comparison'
CHUNK = 1_000_000


def metrics(c):
    c = c.astype(np.float64)
    a, b = c.sum(axis=1), c.sum(axis=0)
    n = c.sum()
    pairs = lambda x: np.sum(x * (x - 1) / 2)
    expected = pairs(a) * pairs(b) / (n * (n - 1) / 2)
    den = (pairs(a) + pairs(b)) / 2 - expected
    ari = (pairs(c) - expected) / den if den else 1.0
    p = c / n
    ha = -xlogy(a/n, a/n).sum()
    hb = -xlogy(b/n, b/n).sum()
    mi = ha + hb + xlogy(p, p).sum()
    return ari, 2 * mi / (ha + hb) if ha + hb else 1.0


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    n = len(np.load(SHARED_DIR / 'umap_5d.npy', mmap_mode='r'))
    labels, summaries = {}, []
    for k, seed in MODELS.items():
        work = ROOT / f'k{k}'
        if not all((work / f'stage_{s:02d}.done').exists() for s in range(5, 9)):
            raise RuntimeError(f'Incomplete model K={k}')
        final = work / 'final_model'
        lab = np.load(final / f'topics_k{k}.npy', mmap_mode='r')
        if lab.shape != (n,) or lab.min() < 0 or lab.max() >= k:
            raise RuntimeError(f'Invalid labels K={k}')
        labels[k] = lab
        d = pd.read_csv(final / f'confidence_topic_summary_k{k}.csv')
        counts = d.n_documents.to_numpy()
        if counts.sum() != n: raise RuntimeError(f'Invalid counts K={k}')
        summaries.append(dict(k=k, seed=seed, n_documents=n, min_topic_size=counts.min(),
            median_topic_size=np.median(counts), max_topic_size=counts.max(),
            largest_topic_share=counts.max()/n, top10_share=np.sort(counts)[-10:].sum()/n,
            topics_below_1000=(counts<1000).sum(),
            mean_assigned_distance=np.average(d.mean_assigned_distance, weights=counts),
            low_confidence_share=d.low_confidence_n.sum()/n))
        d.insert(0, 'k', k)
        d.to_csv(OUT / f'topic_diagnostics_k{k}.csv', index=False)
    pd.DataFrame(summaries).to_csv(OUT / 'model_comparison.csv', index=False)
    rows = []
    for ka, kb in combinations(MODELS, 2):
        c = np.zeros((ka,kb), dtype=np.int64)
        for s in range(0,n,CHUNK):
            a = labels[ka][s:s+CHUNK].astype(np.int64)
            b = labels[kb][s:s+CHUNK].astype(np.int64)
            c += np.bincount(a*kb+b, minlength=ka*kb).reshape(ka,kb)
        ari, nmi = metrics(c)
        rows.append(dict(k_a=ka,k_b=kb,ari=ari,nmi=nmi,n_documents=n))
        i,j = np.nonzero(c)
        v = c[i,j]
        pd.DataFrame(dict(topic_a=i,topic_b=j,n_overlap=v,
            share_of_a=v/c.sum(axis=1)[i],share_of_b=v/c.sum(axis=0)[j],
            jaccard=v/(c.sum(axis=1)[i]+c.sum(axis=0)[j]-v))).to_csv(OUT/f'overlap_k{ka}_k{kb}.csv',index=False)
        print(f'K={ka} vs K={kb}: ARI={ari:.4f}, NMI={nmi:.4f}',flush=True)
    pd.DataFrame(rows).to_csv(OUT/'pairwise_similarity.csv',index=False)

if __name__ == '__main__': main()
