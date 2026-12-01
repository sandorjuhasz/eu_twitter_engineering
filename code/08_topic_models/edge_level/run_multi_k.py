#!/usr/bin/env python3
"""Run existing stages 05–08 with isolated outputs, without changing pipeline_config.py."""
import argparse
import os
import runpy
import subprocess
import sys
from pathlib import Path
import pipeline_config as cfg

MODELS = {110: 102345, 150: 62345, 175: 12345, 250: 22345}
SCRIPTS = {5: '05_finalize_selected_model.py', 6: '06_final_confidence.py',
           7: '07_final_topic_representation.py', 8: '08_final_semantic_examples.py'}
ROOT = cfg.KMEANS_DIR / 'final_models'
HERE = Path(__file__).resolve().parent


def run_stage(k, stage):
    seed = MODELS[k]
    selection = cfg.KMEANS_DIR / 'k_selection'
    model = f'kmeans_k{k}_seed{seed}.pkl'
    if not any(p.is_file() for p in (selection / model, selection / 'models' / model)):
        raise FileNotFoundError(selection / model)
    # Existing scripts expect KMEANS_DIR/final_model and KMEANS_DIR/k_selection.
    # Override only in this subprocess; shared embeddings and DB settings stay unchanged.
    work = ROOT / f'k{k}'
    work.mkdir(parents=True, exist_ok=True)
    link = work / 'k_selection'
    if not link.exists():
        link.symlink_to(selection.resolve(), target_is_directory=True)
    if link.resolve() != selection.resolve():
        raise RuntimeError(f'Unexpected selection directory: {link}')
    cfg.KMEANS_DIR = work
    cfg.FINAL_K = k
    cfg.FINAL_FIT_SEED = seed
    runpy.run_path(str(HERE / SCRIPTS[stage]), run_name='__main__')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--k', nargs='+', type=int, choices=MODELS, default=list(MODELS))
    p.add_argument('--stage', type=int, choices=SCRIPTS, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.stage is not None:
        if len(args.k) != 1: p.error('One K required for a worker')
        run_stage(args.k[0], args.stage)
        return
    for k in args.k:
        work = ROOT / f'k{k}'
        work.mkdir(parents=True, exist_ok=True)
        for stage, script in SCRIPTS.items():
            marker = work / f'stage_{stage:02d}.done'
            if marker.exists():
                print(f'SKIP K={k} stage={stage:02d}', flush=True)
                continue
            if stage == 5:
                # Stage 05 reuses existing arrays by filename, even if interrupted.
                # Remove only its known incomplete outputs in the isolated model directory.
                final = work / 'final_model'
                for name in (f'topics_k{k}.npy', f'assigned_centroid_distance_k{k}.npy'):
                    (final / name).unlink(missing_ok=True)
                if (final / 'topics.npy').exists() or (final / 'kmeans_model.pkl').exists():
                    raise RuntimeError(f'Unexpected migrated files in {final}')
            print(f'RUN K={k} seed={MODELS[k]} stage={stage:02d}: {script}', flush=True)
            subprocess.run([sys.executable, '-u', __file__, '--k', str(k), '--stage', str(stage)], check=True)
            marker.touch()
    print('Requested models completed.', flush=True)


if __name__ == '__main__':
    main()
