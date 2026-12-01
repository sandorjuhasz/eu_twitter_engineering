#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
PYTHON=/home/ilyesvirag/twitter/venv/bin/python
LOG_DIR="$($PYTHON -c 'from pipeline_config import KMEANS_DIR; print(KMEANS_DIR / "multi_k_logs")')"
mkdir -p "$LOG_DIR"
exec > >(tee -a "$LOG_DIR/multi_k_$(date +%Y%m%d_%H%M%S).log") 2>&1
"$PYTHON" -u run_multi_k.py
"$PYTHON" -u 10_compare_final_models.py
