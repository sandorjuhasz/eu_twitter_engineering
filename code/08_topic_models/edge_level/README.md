# User-user topic modeling: London Twitter interaction network

## 1. Overview

**Upstream dependency:** `07_threads/` must first build the shared `thread_table` **and** run `04_clean_thread_text.py`, which adds the cleaned text and the mention / URL / content-word counts to every thread.

The goal is to find, for each pair of users who interacted, the main topic that connects them. The model works on **threads**: every thread in which at least one pair interacted gets a **thread topic**. The **edge topic** of a pair is then the majority thread topic of its threads. **We focus on London.**

### Terms

| Term | Meaning |
|---|---|
| **thread** | one conversation (`conversation_id`): a row of `thread_table` with its cleaned text |
| **edge** | an undirected user-user pair with at least one reply/mention interaction |
| **edge-thread link** | a thread in which the two users of an edge interacted, with the number of interaction tweets |
| **thread topic** | the topic the model assigns to a thread |
| **edge topic** | the majority thread topic of an edge's threads (weighted and unweighted, see section 6) |
| **dominance** | the share of the edge topic among the edge's threads (1.0 = all threads in the same topic) |
| **aggregated edge** | an edge with more than one topic thread, whose edge topic comes from a vote |

Outputs are saved under `/mnt/common-hdd/group-dirs/twitter-2025-project/topic_models/edge_level/thread_based/`:
```text
thread_based/
├── shared/                 # thread and edge index, embeddings, UMAP
├── umap_kmeans/
│   ├── k_selection/        # K x seed fits and silhouette results
│   ├── final_models/k{K}/  # thread topics and edge topics of each model in FINAL_MODELS
│   ├── representation/     # shared c-TF-IDF vocabulary
│   └── cross_k_comparison/ # stage 10
├── corpus_descriptives/    # executed 00b notebook
├── logs/                   # one log per run of run_topic_pipeline.sh
├── bertopic/               # reserved for later comparison
└── taxonomy/               # topic labels / taxonomy (later)
```

All settings are in `pipeline_config.py`; helpers shared by the stages are in `topic_utils.py`.

## 2. Pipeline and execution
Run the pipeline from this directory, after completing `07_threads/` (including `04_clean_thread_text.py`):
```bash
bash run_topic_pipeline.sh
```

Choose the stages with `START_STEP` and `END_STEP` at the top of the script. Every run writes a log to `thread_based/logs/`.

1. Run `00a` to `04`.
2. Inspect `umap_kmeans/k_selection/` (`k_selection_summary.csv`, `representative_seeds.csv`).
3. Set `FINAL_MODELS = {K: seed, ...}` in `pipeline_config.py`. One entry gives one final model; several entries give a cross-K comparison.
4. Run `05` to `10`.

| Stage | Script | Purpose and main output |
|---|---|---|
| 00a | `00a_create_edge_corpus.py` | **Recreates** the two tables of section 3. Stops if the `thread_table` columns from 07_threads are missing or cleaning is incomplete. |
| 00b | `00b_edge_corpus_descriptives.ipynb` | Edges and threads by text category, topic threads per edge, short threads, mentions, thread sharing; executed and saved automatically |
| 01 | `01_generate_embeddings.py` | Thread index and edge index; embeddings of the **distinct** topic-thread texts |
| 02 | `02_train_umap_5m.py` | UMAP fitted on up to 5M distinct texts |
| 03 | `03_transform_full_corpus_umap.py` | 5D UMAP coordinates of all distinct texts |
| 04 | `04_select_k_multiseed.py` | Weighted K x seed MiniBatchKMeans fits and matched silhouettes |
| 05 | `05_finalize_selected_model.py` | Thread topics and edge topics (weighted and unweighted, dominance, aggregation flag) of every model in `FINAL_MODELS` |
| 06 | `06_final_confidence.py` | Robust within-topic distance scores and low-confidence flags of threads |
| 07 | `07_final_topic_representation.py` | Shared vocabulary and c-TF-IDF top terms for all final models in one pass |
| 08 | `08_final_semantic_examples.py` | Random and core / typical / periphery thread examples per topic |
| 10 | `10_compare_final_models.py` | Cross-K agreement of thread topics and edge topics; topic overlap tables |

`09_attach_edge_topics.py` (write-back of topics and taxonomy to PostgreSQL) has **not yet been adapted** to this version and is not part of the runner. Do not run it until it has been updated.

### Restarts and safety checks
- 01 (embeddings) and 03 (UMAP transform) save their progress and resume after an interruption; 04 skips fits and silhouettes already saved; 05 skips models already finalized with the same seed.
- 01 saves the `conversation_id` of every topic thread (`thread_keys.npy`). Every later stage that reads the database checks these keys or the number of topic threads, and stops if the tables changed after 01.
- 00a stops unless every London thread has been cleaned.

## 3. Tables (stage 00a)

00a reads `interaction_table`, `tweet` and `thread_table`, and creates two tables. Thread properties are not copied: they are columns of `thread_table`, set by 07_threads (`n_tweets_total` in 01; `thread_text_cleaned`, the text counts and `thread_text_category` in 04). The modelling population is the topic threads of `thread_table` with at least one edge-thread link.

Every interaction tweet has a thread. Tweets without `conversation_id` get their own `tweet_id` as `conversation_id`, in `07_threads/01_create_conversation_table.py` and with the same rule in 00a. A root tweet whose `conversation_id` is missing thus joins the thread its replies belong to; any other such tweet becomes a single-tweet thread. `thread_table.n_tweets_imputed` counts these tweets per thread.

**`interaction_edge_thread_link_london`**: one row per edge-thread link, with `n_interaction_tweets`, `n_reply_tweets` (reply or reply + mention) and `n_mention_only_tweets`. Stage 01 builds the edge index from it.

**`interaction_edge_london`**: one row per edge.

| Column | Content |
|---|---|
| `n_interaction_tweets`, `n_reply_tweets`, `n_mention_only_tweets` | direct interaction tweets between the two users |
| `n_threads`, `n_topic_threads` | threads / topic threads linked to the edge |
| `n_thread_tweets` (sum of `thread_table.n_tweets_total`), `n_content_words`, `n_mentions`, `max_mention_run`, `n_urls` | summed / maximal over its threads |
| `edge_text_category` | `topic` / `link_only` / `mention_only` / `no_text` |

### Text categories
Thread categories are `thread_table.thread_text_category` (07_threads/04); edge categories are set in 00a.

| Category | Thread | Edge |
|---|---|---|
| `topic` | at least one content word | at least one topic thread |
| `link_only` | no content words, at least one URL | no topic thread, at least one URL |
| `mention_only` | no content words, no URL, at least one mention | no topic thread, no URL, at least one mention |
| `no_text` | none of the above | none of the above |

Content words are tokens other than the `@USER` / `URL` placeholders and punctuation; emoji count as content. Short reactions (`@USER haha`, `@USER 😂`) are therefore topic threads, so reaction-type topics can form. Topic threads are the modelling population; only topic edges receive an edge topic. The other edges keep their rule-based category.

### Mentions
The cleaning step (07_threads) replaces every run of mentions with one `@USER` and keeps the exact numbers in `n_mentions` and `max_mention_run`. The stored text keeps that single `@USER` for readability. **The model does not see it:** before embedding and c-TF-IDF, `@USER` is removed (`STRIP_MENTIONS_FOR_MODEL`). A check with the embedding model (`check_mention_bucketing.py`) showed that even one `@USER` pulls unrelated short texts together, while long mention chains (up to 120 of the 128 tokens) made unrelated texts nearly identical. Whether an edge is a pure mention is kept in `n_mention_only_tweets` / `n_reply_tweets` and in the text categories.

## 4. Thread index, edge index and distinct texts (stage 01)

Thread index (`shared/`), one row per topic thread in `conversation_id` order:

| File | Content |
|---|---|
| `thread_keys.npy` | `conversation_id` of thread i |
| `doc_to_unique.npy` | distinct-text id of thread i |
| `unique_counts.npy` | threads sharing each distinct text |
| `unique_first_row.npy` | first thread of each distinct text |

Edge index, one row per topic edge (ordered by `user_id1`, `user_id2`) and one entry per link to a topic thread:

| File | Content |
|---|---|
| `edge_keys.npy` | `user_id1`, `user_id2` of edge e |
| `link_edge.npy`, `link_thread.npy`, `link_weight.npy` | edge, thread row and interaction tweets of each edge-thread link |
| `index_metadata.json` | counts, distinct texts, largest duplicate groups, aggregated edges |

Different threads can have identical model texts, e.g. the same promotional template posted many times. Each **distinct text** is embedded, projected and clustered once, and every thread gets the topic of its text. In the KMeans fit, the silhouette samples and c-TF-IDF, a distinct text counts with weight `log(1 + number of threads with that text)` (`DUPLICATE_WEIGHTING`). Repeated texts still matter and can form their own topics, without dominating the centroids.

A thread linked to many edges (a conversation with many participants) is embedded once; its thread topic counts for each of those edges.

## 5. Embeddings, UMAP and K selection
`01_generate_embeddings.py` uses `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384 dimensions, `max_seq_length = 128`, batch size 64). Long threads are truncated at 128 transformer tokens, so they are represented mainly by their beginning.

`02_train_umap_5m.py` fits UMAP (`n_neighbors=15`, `n_components=5`, `min_dist=0.0`, `metric='cosine'`, `low_memory=True`) on a uniform sample of up to 5,000,000 distinct texts (seed 12345). `03_transform_full_corpus_umap.py` transforms all distinct texts in restartable chunks of 50,000 (`umap_5d_unique.npy`).

The grid is `K_VALUES = [50, 75, 90, 100, 110, 120, 125, 150, 175, 200, 225, 250, 300]` with 10 fit seeds per K. `04_select_k_multiseed.py` fits weighted MiniBatchKMeans on the distinct texts (`batch_size=10,000`, `n_init=10`, `max_iter=300`, `reassignment_ratio=0.01`). Silhouettes are computed on 10 matched samples of 100,000 distinct texts drawn with probability proportional to weight, averaged within seed and then across seeds. Exact silhouettes are O(n²) per sample and the full grid needs 1,300 of them, so this stage is the most expensive part of the pipeline. Inertia (per unit weight) is a diagnostic, not an elbow rule.

The script reports the K with the highest mean silhouette and, in `representative_seeds.csv`, the representative seed of every K (fit-mean silhouette closest to that K's mean). **It does not choose the final model:** set `FINAL_MODELS` manually.

## 6. Thread topics and edge topics (stage 05)
`05_finalize_selected_model.py` reuses the fitted models (it never refits). Per model, in `final_models/k{K}/`:

**Thread topics:** `thread_topics_k{K}.npy` and `thread_distance_k{K}.npy` (distance to the centroid in UMAP space), per topic thread; the same per distinct text (`topics_unique_k{K}.npy`, `assigned_centroid_distance_unique_k{K}.npy`).

**Edge topics:** two variants, both majority votes over the edge's topic threads:

| Variant | Each thread counts with | Files |
|---|---|---|
| weighted | the edge's interaction tweets in that thread | `edge_topic_weighted_k{K}.npy`, `edge_dominance_weighted_k{K}.npy` |
| unweighted | 1 (one vote per thread) | `edge_topic_unweighted_k{K}.npy`, `edge_dominance_unweighted_k{K}.npy` |

Dominance = the winning topic's share of the edge's votes. Ties go to the topic whose threads lie closer to their centroid (smaller mean distance), then to the lower topic number.

**Aggregation flag** (`shared/edge_aggregated.npy`, with `edge_n_topic_threads.npy`): True for edges with more than one topic thread. For the other edges, both variants equal the thread topic of their single thread and dominance is 1.

`topic_sizes_k{K}.csv` gives threads, distinct texts, weight and edges (both variants) per topic. The log reports how often the two variants agree. Edge arrays follow `edge_keys.npy`. Centroid distance is **not** a probability that a topic is correct.

## 7. Topic interpretation and validation
`06_final_confidence.py` estimates each topic's median and MAD of centroid distance **on its distinct texts**, so a heavily repeated text cannot collapse the scale. From these it computes a robust z-score and a low-confidence flag per thread: the 0.85 quantile of z over distinct texts, and z > 0. At edge level, dominance shows how clearly an edge belongs to its edge topic.

`07_final_topic_representation.py` fits one vocabulary (unigrams and bigrams, up to 100,000 terms) on 2,000,000 random distinct texts. It then counts terms of every distinct text once, with its weight, for all final models in a single pass, and computes c-TF-IDF (BERTopic `ClassTfidfTransformer`, `reduce_frequent_words=True`). The model text is used, so `@USER` is not a term; `url` remains one.

`08_final_semantic_examples.py` draws thread examples from distinct texts, so the same text is never shown twice; it reports `n_threads_with_text` and the `conversation_id`:
- 10 random texts per topic;
- 5 texts each nearest to the 10th, 50th and 90th within-topic distance percentiles (core, typical, periphery).

Texts are shown as stored, with placeholders.

`10_compare_final_models.py` compares every pair of final models: ARI and NMI of thread topics (over threads and distinct texts) and of edge topics (both variants), plus topic x topic overlap tables over threads.

## 8. Important interpretation caveats
#### Text from other participants
A thread is the full observed conversation and can contain tweets by users other than the two endpoints of an edge.

#### Incomplete conversations
About 90% of observed London conversations contain one tweet, and the root tweet is missing in about a quarter (see `07_threads/README.md`). Many threads are a single mention or reply tweet.

#### One topic per thread, one edge topic per edge
KMeans assigns one topic to every topic thread, even if it covers several subjects or fits no cluster well; there is no noise class. The edge topic is a majority over threads and does not describe everything a pair discussed, nor either user's interests. For aggregated edges, dominance shows whether the pair's threads share one topic or are spread over several.

#### Truncation
The embedding sees at most 128 transformer tokens of a thread.
