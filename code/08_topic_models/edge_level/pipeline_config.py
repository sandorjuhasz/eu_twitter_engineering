"""Shared settings for the thread-based edge topic pipeline (London).

Every stage imports its settings from here. Change values here, not in the
stage scripts.

Terms used throughout the pipeline:
    thread              one conversation (conversation_id): a row of thread_table
                        with its cleaned text
    edge                an undirected user-user pair with at least one interaction
    edge-thread link    a thread in which the two users of an edge interacted,
                        with the number of interaction tweets
    thread topic        the topic the model assigns to a thread
    edge topic          the majority thread topic of an edge's threads
    dominance           the share of the edge topic among the edge's threads

Upstream requirement: 07_threads must have run, including
04_clean_thread_text.py, which adds thread_text_cleaned, n_cleaned_words,
n_content_words, n_mentions, max_mention_run, n_urls and thread_text_category
to thread_table (01 provides n_tweets_total).
"""

from pathlib import Path

# =============================================================================
# DATA
# =============================================================================
CITY = "london"
CONNECTION_PATH = "/home/ilyesvirag/twitter/venv/connection.json"

# Inputs
INTERACTION_TABLE = "interaction_table"
TWEET_TABLE = "tweet"
THREAD_TABLE = "thread_table"
THREAD_TEXT_COLUMN = "thread_text_cleaned"

# Outputs of 00a (both are DROPPED and recreated by 00a)
LINK_TABLE = "interaction_edge_thread_link_london"   # one row per edge-thread link
EDGE_TABLE = "interaction_edge_london"               # one row per edge
EDGE_CATEGORY_COLUMN = "edge_text_category"

# Text categories. Threads: thread_table.thread_text_category, set by
# 07_threads/04_clean_thread_text.py from the cleaned counts:
#   topic        - at least one content word; topic threads enter the model
#   link_only    - no content words, at least one URL
#   mention_only - no content words, no URL, at least one mention
#   no_text      - none of the above (no observed text)
# Edges (00a): topic if the edge has at least one topic thread, otherwise the
# same rules applied to the summed counts of its threads.
THREAD_CATEGORY_COLUMN = "thread_text_category"      # column of thread_table
TOPIC_CATEGORY = "topic"

# The modelling population: topic threads of thread_table (city CITY) with at
# least one edge-thread link, in this order. Every thread-level array of stages
# 01-08 follows it, so that row i is always the same thread.
ORDER_COLS = ("city", "conversation_id")

# Text given to the embedding model and to c-TF-IDF. The stored text keeps a
# single @USER per mention run for readability; the model does not see it
# (a check with the embedding model showed that even one @USER pulls short texts together).
MENTION_PLACEHOLDER = "@USER"
STRIP_MENTIONS_FOR_MODEL = True

# =============================================================================
# DIRECTORY LAYOUT
# =============================================================================
ROOT_DIR = Path("/mnt/common-hdd/group-dirs/twitter-2025-project/topic_models/edge_level")
UNIT_DIR = ROOT_DIR / "thread_based"
SHARED_DIR = UNIT_DIR / "shared"                  # thread and edge index, embeddings, UMAP
KMEANS_DIR = UNIT_DIR / "umap_kmeans"             # K selection and final models
DESCRIPTIVES_DIR = UNIT_DIR / "corpus_descriptives"
BERTOPIC_DIR = UNIT_DIR / "bertopic"              # reserved for a later comparison
TAXONOMY_DIR = UNIT_DIR / "taxonomy"              # topic labels / taxonomy (later)

for path in (ROOT_DIR, UNIT_DIR, SHARED_DIR, KMEANS_DIR, DESCRIPTIVES_DIR,
             BERTOPIC_DIR, TAXONOMY_DIR):
    path.mkdir(parents=True, exist_ok=True)

# =============================================================================
# DUPLICATE THREAD TEXTS
# =============================================================================
# Different threads can have identical model texts (e.g. the same promotional
# template posted many times). Each distinct thread text is embedded, projected
# and clustered once. In fitting and in c-TF-IDF a distinct text counts with
# weight log(1 + number of threads with that text), so repeated texts still
# matter without dominating. Every thread then gets the topic of its text.
DUPLICATE_WEIGHTING = "log1p"

# =============================================================================
# EDGE TOPIC (aggregation of thread topics, stage 05)
# =============================================================================
# Two edge topics are computed for every edge with at least one topic thread:
#   weighted   - each thread counts with the number of the edge's interaction
#                tweets in it
#   unweighted - each thread counts once
# Ties: the topic whose threads lie closer to their centroid (smaller mean
# distance) wins; a remaining tie goes to the lower topic number.
# edge_aggregated marks edges with more than one topic thread, i.e. edges whose
# topic comes from a vote rather than from a single thread.

# =============================================================================
# EMBEDDINGS
# =============================================================================
MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MAX_SEQ_LENGTH = 128
EMBEDDING_DIM = 384
EMBED_BATCH_SIZE = 64
DB_FETCH_SIZE = 10_000
EMBED_FLUSH_EVERY = 100_000          # distinct texts between progress saves

# =============================================================================
# UMAP (fitted on a sample of distinct texts, applied to all distinct texts)
# =============================================================================
UMAP_TRAIN_SIZE = 5_000_000
UMAP_RANDOM_STATE = 12345
UMAP_N_NEIGHBORS = 15
UMAP_N_COMPONENTS = 5
UMAP_MIN_DIST = 0.0
UMAP_METRIC = "cosine"
UMAP_TRANSFORM_CHUNK = 50_000

# =============================================================================
# K SELECTION / KMEANS
# =============================================================================
K_VALUES = [50, 75, 90, 100, 110, 120, 125, 150, 175, 200, 225, 250, 300]
FIT_SEEDS = [12345, 22345, 32345, 42345, 52345, 62345, 72345, 82345, 92345, 102345]
KMEANS_BATCH_SIZE = 10_000
KMEANS_N_INIT = 10
KMEANS_MAX_ITER = 300
KMEANS_REASSIGNMENT_RATIO = 0.01
SILHOUETTE_REPS = 10
SILHOUETTE_SAMPLE_N = 100_000        # distinct texts per sample, drawn with p ~ weight
SILHOUETTE_BASE_SEED = 24680
ASSIGN_CHUNK_SIZE = 1_000_000

# Final models used by stages 05-08 and 10. Set MANUALLY after inspecting the
# 04 outputs, as {K: fit_seed}; each model must exist in KMEANS_DIR / "k_selection".
# One entry = one final model; several entries = a cross-K comparison (stage 10).
# Example: FINAL_MODELS = {150: 62345, 175: 12345}
FINAL_MODELS = {}

# =============================================================================
# FINAL-MODEL DIAGNOSTICS
# =============================================================================
MAD_SCALE = 1.4826
LOW_CONFIDENCE_QUANTILE = 0.85

# =============================================================================
# TOPIC REPRESENTATION
# =============================================================================
VOCAB_SAMPLE_SIZE = 2_000_000        # distinct texts used to fit the shared vocabulary
VOCAB_RANDOM_STATE = 12345
MAX_FEATURES = 100_000
NGRAM_RANGE = (1, 2)
TOP_N_TERMS = 25
REPRESENTATION_FETCH_SIZE = 25_000

# Examples (drawn from distinct texts, so the same text is never shown twice)
N_RANDOM_EXAMPLES = 10
EXAMPLE_RANDOM_STATE = 12346
EXAMPLE_QUANTILES = {"core": 0.10, "typical": 0.50, "periphery": 0.90}
N_EXAMPLES_PER_BAND = 5
