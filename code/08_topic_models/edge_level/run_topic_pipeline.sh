#!/usr/bin/env bash
set -Eeuo pipefail

# =============================================================================
# THREAD TOPICS AND EDGE TOPICS
# =============================================================================
# Requires 07_threads to have run, including 04_clean_thread_text.py.

cd "$(dirname "${BASH_SOURCE[0]}")"

# Python environment
PYTHON="/home/ilyesvirag/twitter/venv/bin/python"

# First and last stages to run (inclusive)
# Available: 00a, 00b, 01, 02, 03, 04, 05, 06, 07, 08, 10
START_STEP="00a"
END_STEP="04"

# Stage 00a DROPS and recreates the edge-thread link, thread and edge tables.
# Stages 05-08 and 10 need FINAL_MODELS in pipeline_config.py (set after 04).

STAGES=("00a" "00b" "01" "02" "03" "04" "05" "06" "07" "08" "10")

SCRIPTS=(
    "00a_create_edge_corpus.py"
    "00b_edge_corpus_descriptives.ipynb"
    "01_generate_embeddings.py"
    "02_train_umap_5m.py"
    "03_transform_full_corpus_umap.py"
    "04_select_k_multiseed.py"
    "05_finalize_selected_model.py"
    "06_final_confidence.py"
    "07_final_topic_representation.py"
    "08_final_semantic_examples.py"
    "10_compare_final_models.py"
)

# Log of every run
LOG_DIR="$("$PYTHON" -c 'from pipeline_config import UNIT_DIR; print(UNIT_DIR / "logs")')"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/topic_pipeline_${START_STEP}_${END_STEP}_$(date +%Y%m%d_%H%M%S).log"
exec > >(tee -a "$LOG_FILE") 2>&1

# Find stage indices without interpreting leading zeros as octal
start_index=-1
end_index=-1
for i in "${!STAGES[@]}"; do
    [[ "${STAGES[i]}" == "$START_STEP" ]] && start_index=$i
    [[ "${STAGES[i]}" == "$END_STEP" ]] && end_index=$i
done

if (( start_index < 0 || end_index < 0 || start_index > end_index )); then
    echo "ERROR: Invalid START_STEP / END_STEP: $START_STEP / $END_STEP" >&2
    exit 1
fi

if [[ ! -x "$PYTHON" ]]; then
    echo "ERROR: Python executable not found: $PYTHON" >&2
    exit 1
fi

for (( i=start_index; i<=end_index; i++ )); do
    if [[ ! -f "${SCRIPTS[i]}" ]]; then
        echo "ERROR: Missing script: ${SCRIPTS[i]}" >&2
        exit 1
    fi
done

echo "Running topic pipeline: $START_STEP through $END_STEP"
echo "Log: $LOG_FILE"

# =============================================================================
# RUN PIPELINE
# =============================================================================

for (( i=start_index; i<=end_index; i++ )); do

    echo
    echo "============================================================"
    echo "Stage ${STAGES[i]}: ${SCRIPTS[i]}"
    echo "Started: $(date '+%Y-%m-%d %H:%M:%S')"
    echo "============================================================"

    if [[ "${STAGES[i]}" == "00b" ]]; then
        # Execute the notebook and save it with its outputs
        NOTEBOOK_DIR="$("$PYTHON" -c 'from pipeline_config import DESCRIPTIVES_DIR; print(DESCRIPTIVES_DIR / "executed_notebooks")')"
        mkdir -p "$NOTEBOOK_DIR"
        "$PYTHON" -m jupyter nbconvert \
            --to notebook --execute \
            --ExecutePreprocessor.timeout=-1 \
            --output-dir "$NOTEBOOK_DIR" \
            --output "00b_edge_corpus_descriptives_executed.ipynb" \
            "${SCRIPTS[i]}"
    else
        "$PYTHON" -u "${SCRIPTS[i]}"
    fi

    echo "Completed stage ${STAGES[i]} at $(date '+%Y-%m-%d %H:%M:%S')"
done

echo
echo "Pipeline finished through stage $END_STEP."

if [[ "$END_STEP" == "04" ]]; then
    echo "Review umap_kmeans/k_selection/, then set FINAL_MODELS in pipeline_config.py."
fi
