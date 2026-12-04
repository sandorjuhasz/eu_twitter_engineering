#!/usr/bin/env python3
"""Random and core/typical/periphery examples for every model in FINAL_MODELS.

Examples are thread texts, drawn from distinct texts: a text shared by several
threads is shown once, with the number of threads that share it
(n_threads_with_text) and the conversation_id of its first thread.

- Random: N_RANDOM_EXAMPLES distinct texts per topic, uniformly.
- Core / typical / periphery: per topic, the N_EXAMPLES_PER_BAND distinct texts
  whose centroid distance is closest to the 10th / 50th / 90th percentile of the
  topic's distances (EXAMPLE_QUANTILES).

Texts are fetched by conversation_id (no full scan) and shown as stored, i.e. with
@USER and URL placeholders.

Outputs per model (final_models/k{K}/):
    topic_random_examples_k{K}.csv, core_typical_periphery_examples_k{K}.csv
"""

import numpy as np
import pandas as pd

from pipeline_config import (
    N_RANDOM_EXAMPLES, EXAMPLE_RANDOM_STATE, EXAMPLE_QUANTILES, N_EXAMPLES_PER_BAND,
)
from topic_utils import (
    check_index_matches_table, connect, fetch_texts_by_rows, final_models, group_by_label, load_index, log,
    model_dir,
)


def select_examples(k, idx):
    out = model_dir(k)
    topics_u = np.load(out / f"topics_unique_k{k}.npy")
    dist_u = np.load(out / f"assigned_centroid_distance_unique_k{k}.npy")
    if len(topics_u) != idx["u"]:
        raise RuntimeError(f"K={k}: final arrays do not match the index; rerun 05.")

    order, starts = group_by_label(topics_u, k)
    rng = np.random.default_rng(EXAMPLE_RANDOM_STATE + k)
    random_rows, band_rows = [], []
    for t in range(k):
        members = order[starts[t]:starts[t + 1]]
        if len(members) == 0:
            continue
        picked = rng.choice(members, size=min(N_RANDOM_EXAMPLES, len(members)), replace=False)
        for rank, j in enumerate(picked, 1):
            random_rows.append({"topic": t, "example_rank": rank, "unique_id": int(j)})

        d = dist_u[members].astype(np.float64)
        median = float(np.median(d))
        for band, q in EXAMPLE_QUANTILES.items():
            target = float(np.quantile(d, q))
            nearest = np.argsort(np.abs(d - target), kind="stable")[:N_EXAMPLES_PER_BAND]
            for rank, pos in enumerate(nearest, 1):
                band_rows.append({
                    "topic": t, "band": band, "rank": rank, "unique_id": int(members[pos]),
                    "distance": float(d[pos]),
                    "normalized_distance": float(d[pos] / median) if median > 0 else np.nan,
                })
    return pd.DataFrame(random_rows), pd.DataFrame(band_rows)


def main():
    idx = load_index()
    counts = np.asarray(idx["unique_counts"])
    first_rows = np.asarray(idx["unique_first_row"])
    thread_keys = np.asarray(idx["thread_keys"])

    selections = {k: select_examples(k, idx) for k, _ in final_models()}
    wanted = np.unique(np.concatenate(
        [df.unique_id.to_numpy() for pair in selections.values() for df in pair if len(df)]))
    log(f"Fetching {len(wanted):,} example texts for K = {sorted(selections)}")

    conn = connect()
    try:
        check_index_matches_table(conn, idx)
        by_row = fetch_texts_by_rows(conn, first_rows[wanted], idx["thread_keys"])
    finally:
        conn.close()

    for k, (rand, bands) in selections.items():
        for df in (rand, bands):
            df["n_threads_with_text"] = counts[df.unique_id.to_numpy()]
            df["conversation_id"] = thread_keys[first_rows[df.unique_id.to_numpy()]]
            df["text"] = [by_row[int(r)] for r in first_rows[df.unique_id.to_numpy()]]
        out = model_dir(k)
        rand.to_csv(out / f"topic_random_examples_k{k}.csv", index=False)
        bands.to_csv(out / f"core_typical_periphery_examples_k{k}.csv", index=False)
        log(f"K={k}: {len(rand):,} random and {len(bands):,} band examples")
    log("DONE")


if __name__ == "__main__":
    main()
