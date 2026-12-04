#!/usr/bin/env python3
"""Reproducible K selection: weighted multiseed MiniBatchKMeans + matched silhouette samples.

Data: the 5D UMAP coordinates of the distinct texts (shared/umap_5d_unique.npy).
Each distinct thread text has weight log(1 + number of threads sharing it), so
repeated texts count more than single ones without dominating the fit.

For every K in K_VALUES and seed in FIT_SEEDS a MiniBatchKMeans model is fitted
with these weights and saved. Silhouettes are computed on SILHOUETTE_REPS
samples of SILHOUETTE_SAMPLE_N distinct texts, drawn with probability
proportional to weight; the same samples ("matched") are used for every model.

Primary summary: mean silhouette per K, first averaged over the samples within
each fit seed, then over fit seeds. Inertia (per unit weight) is a diagnostic
only. The script reports the K with the highest mean silhouette and, for every
K, the seed whose silhouette is closest to that K's mean (representative fit).
It does NOT choose the final model: set FINAL_MODELS in pipeline_config.py.

Outputs in umap_kmeans/k_selection/:
    kmeans_k{K}_seed{SEED}.pkl, fit_results.csv, silhouette_samples.npz,
    silhouette_results.csv, fit_mean_silhouettes.csv, k_selection_summary.csv,
    representative_seeds.csv, selected_model.json
"""

import json
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.cluster import MiniBatchKMeans
from sklearn.metrics import silhouette_score

from pipeline_config import (
    SHARED_DIR, KMEANS_DIR, K_VALUES, FIT_SEEDS, KMEANS_BATCH_SIZE, KMEANS_N_INIT,
    KMEANS_MAX_ITER, KMEANS_REASSIGNMENT_RATIO, SILHOUETTE_REPS, SILHOUETTE_SAMPLE_N,
    SILHOUETTE_BASE_SEED, DUPLICATE_WEIGHTING,
)
from topic_utils import duplicate_weights, load_index, log, weighted_sample

X_PATH = SHARED_DIR / "umap_5d_unique.npy"
OUT = KMEANS_DIR / "k_selection"
OUT.mkdir(parents=True, exist_ok=True)
FIT_CSV = OUT / "fit_results.csv"
SIL_CSV = OUT / "silhouette_results.csv"
SAMPLES_PATH = OUT / "silhouette_samples.npz"


def model_path(k, seed):
    return OUT / f"kmeans_k{k}_seed{seed}.pkl"


def silhouette_samples(weights):
    """The matched silhouette samples: created once, then reused."""
    u = len(weights)
    if SAMPLES_PATH.exists():
        saved = np.load(SAMPLES_PATH)
        samples = [saved[f"rep{rep}"] for rep in range(1, SILHOUETTE_REPS + 1)]
        if any(s.max() >= u for s in samples):
            raise RuntimeError("Saved silhouette samples do not match the current data.")
        return samples
    samples = [weighted_sample(weights, SILHOUETTE_SAMPLE_N, SILHOUETTE_BASE_SEED + rep - 1)
               for rep in range(1, SILHOUETTE_REPS + 1)]
    np.savez(SAMPLES_PATH, **{f"rep{rep}": s for rep, s in enumerate(samples, 1)})
    return samples


def main():
    idx = load_index()
    x = np.asarray(np.load(X_PATH, mmap_mode="r"), dtype=np.float32)
    if len(x) != idx["u"]:
        raise RuntimeError(f"umap_5d_unique.npy has {len(x):,} rows; expected {idx['u']:,}.")
    weights = duplicate_weights(idx["unique_counts"])
    total_weight = float(weights.sum())
    log(f"{idx['n']:,} topic threads, {idx['u']:,} distinct texts; weighting={DUPLICATE_WEIGHTING}")

    # -------------------------------------------------------------------------
    # 1. Fit every K x seed (skips fits that are already saved)
    # -------------------------------------------------------------------------
    frows = pd.read_csv(FIT_CSV).to_dict("records") if FIT_CSV.exists() else []
    done = {(int(r["k"]), int(r["fit_seed"])) for r in frows}
    for k in K_VALUES:
        for seed in FIT_SEEDS:
            if (k, seed) in done and model_path(k, seed).exists():
                continue
            log(f"FIT K={k} seed={seed}")
            m = MiniBatchKMeans(n_clusters=k, batch_size=KMEANS_BATCH_SIZE, n_init=KMEANS_N_INIT,
                                max_iter=KMEANS_MAX_ITER,
                                reassignment_ratio=KMEANS_REASSIGNMENT_RATIO, random_state=seed)
            started = time.time()
            m.fit(x, sample_weight=weights)
            minutes = (time.time() - started) / 60
            joblib.dump(m, model_path(k, seed))
            frows = [r for r in frows if not (int(r["k"]) == k and int(r["fit_seed"]) == seed)]
            frows.append({"k": k, "fit_seed": seed, "n_unique_texts": idx["u"],
                          "n_threads": idx["n"], "total_weight": total_weight,
                          "inertia": float(m.inertia_),
                          "inertia_per_weight": float(m.inertia_ / total_weight),
                          "fit_minutes": minutes, "model_path": str(model_path(k, seed))})
            pd.DataFrame(frows).sort_values(["k", "fit_seed"]).to_csv(FIT_CSV, index=False)

    # -------------------------------------------------------------------------
    # 2. Matched silhouettes; each model is loaded once for all its samples
    # -------------------------------------------------------------------------
    samples = silhouette_samples(weights)
    sample_x = [x[s] for s in samples]
    srows = pd.read_csv(SIL_CSV).to_dict("records") if SIL_CSV.exists() else []
    sdone = {(int(r["k"]), int(r["fit_seed"]), int(r["sample_rep"])) for r in srows}
    for k in K_VALUES:
        for seed in FIT_SEEDS:
            reps = [rep for rep in range(1, SILHOUETTE_REPS + 1) if (k, seed, rep) not in sdone]
            if not reps:
                continue
            m = joblib.load(model_path(k, seed))
            for rep in reps:
                xs = sample_x[rep - 1]
                started = time.time()
                score = silhouette_score(xs, m.predict(xs), metric="euclidean")
                minutes = (time.time() - started) / 60
                srows.append({"k": k, "fit_seed": seed, "sample_rep": rep,
                              "sample_seed": SILHOUETTE_BASE_SEED + rep - 1,
                              "sample_n": len(xs), "silhouette": float(score),
                              "silhouette_minutes": minutes})
                pd.DataFrame(srows).sort_values(["k", "fit_seed", "sample_rep"]).to_csv(
                    SIL_CSV, index=False)
            log(f"SILHOUETTE K={k} seed={seed}: {len(reps)} samples done")

    # -------------------------------------------------------------------------
    # 3. Summaries
    # -------------------------------------------------------------------------
    fdf, sdf = pd.read_csv(FIT_CSV), pd.read_csv(SIL_CSV)
    fitmeans = (sdf.groupby(["k", "fit_seed"], as_index=False).silhouette.mean()
                .rename(columns={"silhouette": "fit_mean_silhouette"}))
    summary = (fitmeans.groupby("k").fit_mean_silhouette.agg(["mean", "std", "min", "max"])
               .reset_index()
               .rename(columns={"mean": "mean_silhouette", "std": "sd_across_fit_seeds",
                                "min": "min_fit_mean_silhouette",
                                "max": "max_fit_mean_silhouette"}))
    inertia = fdf.groupby("k").inertia_per_weight.agg(["mean", "std"]).reset_index()
    inertia.columns = ["k", "mean_inertia_per_weight", "sd_inertia_per_weight"]
    summary = summary.merge(inertia, on="k", how="left").sort_values("k")

    # Representative seed of every K: fit-mean silhouette closest to the K mean
    reps = fitmeans.merge(summary[["k", "mean_silhouette"]], on="k")
    reps["abs_distance_from_k_mean"] = (reps.fit_mean_silhouette - reps.mean_silhouette).abs()
    reps = (reps.sort_values(["k", "abs_distance_from_k_mean", "fit_seed"])
            .groupby("k", as_index=False).first())
    reps.to_csv(OUT / "representative_seeds.csv", index=False)

    selected_k = int(summary.loc[summary.mean_silhouette.idxmax(), "k"])
    selected = reps[reps.k == selected_k].iloc[0]
    summary["selected_k"] = summary.k.eq(selected_k)
    summary.to_csv(OUT / "k_selection_summary.csv", index=False)
    fitmeans.to_csv(OUT / "fit_mean_silhouettes.csv", index=False)

    selection = {
        "selection_metric": "mean silhouette across fit seeds; each fit mean uses matched "
                            "weighted silhouette samples of distinct texts",
        "selected_k": selected_k,
        "selected_representative_seed": int(selected.fit_seed),
        "selected_k_mean_silhouette": float(selected.mean_silhouette),
        "representative_fit_mean_silhouette": float(selected.fit_mean_silhouette),
        "k_values": K_VALUES, "fit_seeds": FIT_SEEDS,
        "silhouette_reps": SILHOUETTE_REPS, "silhouette_sample_n": SILHOUETTE_SAMPLE_N,
        "duplicate_weighting": DUPLICATE_WEIGHTING,
        "inertia_role": "diagnostic only",
        "representative_fit_rule": "fit mean silhouette closest to the K mean across fit seeds",
    }
    (OUT / "selected_model.json").write_text(json.dumps(selection, indent=2))
    print(json.dumps(selection, indent=2))
    log("Representative seed per K (copy the wanted K into FINAL_MODELS):")
    for r in reps.itertuples():
        log(f"  {int(r.k)}: {int(r.fit_seed)},   # mean silhouette {r.mean_silhouette:.4f}")
    log("DONE")


if __name__ == "__main__":
    main()
