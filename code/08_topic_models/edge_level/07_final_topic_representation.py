#!/usr/bin/env python3
"""c-TF-IDF topic terms for every model in FINAL_MODELS, in one pass over the corpus.

1. Shared vocabulary (independent of K): unigrams and bigrams fitted on a
   uniform random sample of VOCAB_SAMPLE_SIZE distinct texts, at most
   MAX_FEATURES terms. Saved once in umap_kmeans/representation/.
2. One ordered pass over the topic threads. Each distinct thread text is counted
   once, with the same weight as in the fit (log(1 + threads sharing it)), and its term
   counts are added to its topic in every model.
3. Per model: class-based TF-IDF (BERTopic ClassTfidfTransformer with
   reduce_frequent_words=True) and the TOP_N_TERMS terms per topic.

Model text (no @USER placeholders) is used for both steps; 'url' remains a term.

Outputs per model (final_models/k{K}/):
    topic_term_counts_k{K}.npz, topic_ctfidf_k{K}.npz, topic_top_terms_k{K}.csv
Random and core/typical/periphery examples are produced by stage 08.
"""

import json

import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.feature_extraction.text import CountVectorizer

from pipeline_config import (
    KMEANS_DIR, VOCAB_SAMPLE_SIZE, VOCAB_RANDOM_STATE, MAX_FEATURES,
    NGRAM_RANGE, TOP_N_TERMS, REPRESENTATION_FETCH_SIZE,
)
from topic_utils import (
    check_index_matches_table, check_keys, connect, duplicate_weights, fetch_texts_by_rows, final_models,
    load_index, log, model_dir, model_text, stream_topic_threads,
)

REP_DIR = KMEANS_DIR / "representation"
REP_DIR.mkdir(parents=True, exist_ok=True)
VOCAB_PATH = REP_DIR / "vocabulary.txt"
VOCAB_META_PATH = REP_DIR / "vocabulary_metadata.json"
FETCH_CHUNK = 200_000


def build_vocabulary(conn, idx):
    created = idx["meta"]["created"]
    if VOCAB_PATH.exists() and VOCAB_META_PATH.exists():
        meta = json.loads(VOCAB_META_PATH.read_text())
        if meta.get("document_index_created") == created:
            terms = VOCAB_PATH.read_text(encoding="utf-8").splitlines()
            log(f"Using saved vocabulary: {len(terms):,} terms")
            return terms

    u = idx["u"]
    rng = np.random.default_rng(VOCAB_RANDOM_STATE)
    sample = np.sort(rng.choice(u, size=min(VOCAB_SAMPLE_SIZE, u), replace=False))
    rows = np.asarray(idx["unique_first_row"])[sample]
    log(f"Fetching {len(rows):,} distinct texts for the vocabulary")
    texts = []
    for start in range(0, len(rows), FETCH_CHUNK):
        got = fetch_texts_by_rows(conn, rows[start:start + FETCH_CHUNK], idx["thread_keys"])
        texts.extend(model_text(t) for t in got.values())

    vectorizer = CountVectorizer(lowercase=True, ngram_range=NGRAM_RANGE, max_features=MAX_FEATURES)
    vectorizer.fit(texts)
    terms = vectorizer.get_feature_names_out().tolist()
    VOCAB_PATH.write_text("\n".join(terms) + "\n", encoding="utf-8")
    VOCAB_META_PATH.write_text(json.dumps({
        "document_index_created": created, "sample_size": len(rows),
        "random_state": VOCAB_RANDOM_STATE, "max_features": MAX_FEATURES,
        "ngram_range": list(NGRAM_RANGE), "n_terms": len(terms),
    }, indent=2))
    log(f"Vocabulary: {len(terms):,} terms")
    return terms


def main():
    from bertopic.vectorizers import ClassTfidfTransformer

    idx = load_index()
    weights = duplicate_weights(idx["unique_counts"])
    first_rows = np.asarray(idx["unique_first_row"])
    u = idx["u"]

    models = {}
    for k, seed in final_models():
        topics_u = np.load(model_dir(k) / f"topics_unique_k{k}.npy")
        if len(topics_u) != u:
            raise RuntimeError(f"K={k}: topics_unique does not match the index; rerun 05.")
        models[k] = topics_u.astype(np.int64)

    conn = connect()
    try:
        check_index_matches_table(conn, idx)
        terms = build_vocabulary(conn, idx)
        vocabulary = {t: i for i, t in enumerate(terms)}
        fixed = CountVectorizer(lowercase=True, ngram_range=NGRAM_RANGE, vocabulary=vocabulary)
        # Dense K x V accumulators (300 x 100,000 float64 = 240 MB per model): adding a
        # batch then costs only its nonzeros, instead of rebuilding a sparse sum.
        counts = {k: np.zeros((k, len(terms)), dtype=np.float64) for k in models}

        log(f"Counting terms of {u:,} distinct texts for K = {sorted(models)}")
        p, row = 0, 0
        for rows in stream_topic_threads(conn, REPRESENTATION_FETCH_SIZE, name="ctfidf_stream"):
            end = row + len(rows)
            check_keys([r[0] for r in rows], idx["thread_keys"][row:end], row)
            p0 = p
            texts = []
            while p < u and first_rows[p] < end:
                texts.append(model_text(rows[int(first_rows[p] - row)][1]))
                p += 1
            if texts:
                x = fixed.transform(texts)
                w = weights[p0:p]
                local = np.arange(p - p0)
                for k, topics_u in models.items():
                    ind = sparse.csr_matrix((w, (local, topics_u[p0:p])), shape=(p - p0, k))
                    batch = (ind.T @ x).tocoo()   # (row, col) pairs are unique after the product
                    counts[k][batch.row, batch.col] += batch.data
            row = end
            if row % 1_000_000 < REPRESENTATION_FETCH_SIZE:
                log(f"  threads {row:,}/{idx['n']:,}; distinct texts {p:,}/{u:,}")
            if p == u:
                break   # the remaining threads only repeat texts already counted
        conn.commit()
    finally:
        conn.close()
    if p != u:
        raise RuntimeError(f"Pass ended at thread {row:,}/{idx['n']:,} with {p:,}/{u:,} distinct texts.")

    terms = np.asarray(terms)
    for k, c in counts.items():
        out = model_dir(k)
        c = sparse.csr_matrix(c)
        sparse.save_npz(out / f"topic_term_counts_k{k}.npz", c, compressed=True)
        ctf = ClassTfidfTransformer(reduce_frequent_words=True).fit_transform(c).tocsr()
        sparse.save_npz(out / f"topic_ctfidf_k{k}.npz", ctf, compressed=True)
        top = []
        for t in range(k):
            r = ctf.getrow(t)
            n_top = min(TOP_N_TERMS, r.nnz)
            if not n_top:
                continue
            loc = np.argpartition(r.data, -n_top)[-n_top:]
            loc = loc[np.argsort(r.data[loc])[::-1]]
            for rank, j in enumerate(loc, 1):
                top.append({"topic": t, "rank": rank, "term": str(terms[r.indices[j]]),
                            "ctfidf": float(r.data[j])})
        pd.DataFrame(top).to_csv(out / f"topic_top_terms_k{k}.csv", index=False)
        log(f"K={k}: saved c-TF-IDF and top terms")
    log("DONE")


if __name__ == "__main__":
    main()
