# Conversation reconstruction and thread diagnostics

This pipeline reconstructs observed Twitter conversations across all cities in the source data and stores them in a **single PostgreSQL `thread_table`**, identified by `(city, conversation_id)`. It also produces city-level diagnostics and a notebook for comparing conversation characteristics. 

## Files and execution

| Step | File | Purpose |
|---|---|---|
| 1 | `01_create_conversation_table.py` | Reconstructs conversations and creates the shared `thread_table`. |
| 2 | `02_calculate_thread_stats.py` | Exports conversation-level diagnostics by city. |
| 3 | `03_thread_descriptives.ipynb` | Visualizes and compares the exported statistics; executed and saved automatically. |
| 4 | `04_clean_thread_text.py` | Adds cleaned conversation text and mention/URL counts as new columns of `thread_table` (all cities). |
| Runner | `run_thread_pipeline.sh` | Executes the steps selected by its `RUN_*` switches (reconstruction, cleaning, statistics, notebook) and saves a timestamped log. |

In `run_thread_pipeline.sh`, choose steps with `RUN_RECONSTRUCTION`, `RUN_CLEANING`, `RUN_STATS` and `RUN_NOTEBOOK` (1 = run). Cleaning runs after reconstruction and before the statistics.

Run from `src/threads/`:

```bash
bash run_thread_pipeline.sh
```

For longer runs, use `tmux`:

```bash
tmux new -s thread_pipeline
bash run_thread_pipeline.sh
```


## Conversation reconstruction (`01_create_conversation_table.py`)

- The script takes all tweets and groups them by `conversation_id`. Each group is one conversation.
- A tweet without a `conversation_id` gets its own `tweet_id` as one. A root tweet then lands with its replies, and every other such tweet becomes a single-tweet conversation.
- When the root tweet is missing, the script tries to recover its text from retweets.
- The output is `thread_table`, with one row per conversation. Each row holds the conversation's text, its tweet and user counts, its duration, and whether the root was observed.

**`thread_table` columns:**

| Column | Content |
|---|---|
| `n_tweets_core` | Tweets in the conversation (retweets not counted) |
| `n_tweets_total` | The same, plus 1 if the root was recovered from retweets |
| `n_tweets_imputed` | Tweets whose `conversation_id` was filled in |
| `n_reply`, `n_quote` | Replies and quotes |
| `n_users_core` | Distinct users |
| `has_root` | The root tweet is in the data |
| `n_retweet`, `has_retweet` | Retweets of the root |
| `root_text`, `root_text_source` | Root text, and where it came from (`observed` or `retweet`) |
| `root_reconstructed` | The root text was recovered from retweets |
| `first_created_at`, `last_created_at`, `duration_minutes` | First and last tweet, and the time between them |
| `core_thread_text` | Joined text of the tweets in the data |
| `corrected_thread_text` | The same, with the recovered root text in front when there is one |

## Cleaned thread text (`04_clean_thread_text.py`)

The script adds seven columns to the existing `thread_table` and fills them for the cities listed in `CITIES` (London, Amsterdam, Portland). Existing columns are not modified.

| Column | Type | Content |
|---|---|---|
| `thread_text_cleaned` | TEXT | Cleaned `corrected_thread_text` (rules below); NULL if there is no text |
| `n_cleaned_words` | INTEGER | Whitespace tokens in `thread_text_cleaned` (0 if no text) |
| `n_content_words` | INTEGER | Tokens with content beyond the `@USER` / `URL` placeholders and punctuation; emoji count as content |
| `n_mentions` | INTEGER | Number of user mentions in the thread text |
| `max_mention_run` | INTEGER | Longest run of consecutive mentions |
| `n_urls` | INTEGER | Number of URLs in the thread text |
| `thread_text_category` | TEXT | `topic` (at least one content word), `link_only` (no content words, a URL), `mention_only` (no content words, no URL, a mention), `no_text` |

**Cleaning rules:**

1. Repair malformed HTML entities, then HTML-unescape.
2. URLs → `URL`.
3. `@handle` → `@USER`.
4. A run of consecutive mentions of any length is replaced by a single `@USER`. Long reply-prefix chains (up to 120 of the 128 embedding tokens in the old corpus) therefore no longer crowd out the text. The exact counts are kept in `n_mentions` and `max_mention_run`, so mass-mentioning remains identifiable from these columns.
5. `#tag` → `tag`.
6. Normalise whitespace.

**Text category.** `thread_text_category` is set from the counts: `topic` if the thread has at least one content word (`MIN_CONTENT_WORDS` in the script), otherwise `link_only` (a URL), `mention_only` (a mention) or `no_text`. Only topic threads enter the topic model (08_topic_models); form-only threads are categorised by rule. Short reactions such as `@USER haha` or `@USER 😂` have content words and remain in the topic model. Tokens consisting only of punctuation (`!!!`) do not count as content.

**Execution.** The script works in pages of 50,000 conversations per city: it cleans the text in Python, loads each page into a temporary staging table with `COPY`, and updates `thread_table` from it in one statement. Each page is committed separately. A row counts as processed once `n_cleaned_words` is not NULL, so an interrupted run resumes where it stopped. At the end it logs a per-city check (unprocessed rows, mass-mention, mention-only, link-only and 1–4 content-word threads).

At the end the script runs `VACUUM ANALYZE thread_table` (switch: `RUN_VACUUM` at the top of the script). PostgreSQL does not overwrite updated rows in place, so updating roughly 139 million rows leaves as many dead row versions; `VACUUM` makes their space reusable (the file does not shrink), and `ANALYZE` collects planner statistics on the new columns for the downstream joins. If `RUN_VACUUM = False`, run the command manually outside a transaction.

**Important:** `01_create_conversation_table.py` drops and recreates `thread_table`, which removes these columns. Whenever reconstruction is re-run, run the cleaning step again (`RUN_CLEANING=1`).

## Thread diagnostics

CSV outputs are saved under:

`/mnt/common-hdd/group-dirs/twitter-2025-project/thread_statistics/`

| File | Measures |
|---|---|
| `city_summary.csv` | Conversation and tweet counts, singletons (w only one tweet), multi-tweet/multi-user conversations, root availability and retweet coverage. |
| `thread_size_distribution.csv` | Distribution of observed tweets per conversation. |
| `users_per_multi_tweet_conversation.csv` | Number of distinct users in multi-tweet conversations. |
| `root_by_thread_size.csv` | Observed-root status by conversation size, capped at 10 tweets. |
| `root_text_sources.csv` | Source and availability of root text. |
| `singleton_composition.csv` | Root/reply/quote composition of singletons. |
| `duration_distribution.csv` | Median, 90th and 99th percentiles of conversation duration. |

All statistics are reported by city. The notebook reads these CSVs, displays distributions and supports cross-city comparisons using relative frequencies.

## Empirical summary

**Source:** `02_calculate_thread_stats.py` pipeline log (`thread_statistics/logs` folder) and `03_thread_descriptives_executed.ipynb`. 

We have **139.4 million observed conversations** across Amsterdam, London and Portland. These are conversations reconstructed from the available tweets, not necessarily complete Twitter threads. The following table combines the pipeline log's conversation and root-reconstruction counts with the notebook's cross-city comparisons.

| Measure | Amsterdam | London | Portland |
|---|---:|---:|---:|
| Observed tweets | 20,936,901 | 130,147,073 | 16,023,618 |
| Conversations | 17,717,944 | 107,558,805 | 14,167,552 |
| Single-tweet conversations | 90.7% | 89.7% | 93.0% |
| Multi-tweet conversations | 1,645,301 | 11,085,197 | 987,137 |
| Multi-user conversations | 0.94% | 1.45% | 0.65% |
| Conversations with observed root | 74.8% | 75.1% | 79.5% |
| Roots reconstructed from retweets | 1,952 | 4,257 | 130 |
| Root recovery among missing-root conversations with retweet evidence | 99.74% | 99.91% | 100.00% |
| 99th percentile of conversation duration | 12.8 h | 17.4 h | 8.0 h |

**Imputed conversations.** The `conversation_id` imputation adds 205,802 conversations (205,827 tweets) in London and 1,436 in Portland; almost all are single-tweet conversations whose only tweet is its own root, so the shares above move by less than 0.05 percentage points. Amsterdam has no tweets without `conversation_id`. The *source tweet table* section of the `02_calculate_thread_stats.py` log still counts only rows with a non-missing `conversation_id` (London: 129,941,246 tweets, 107,353,003 conversations), so its counts differ from the thread-level ones above.

**Main patterns.** Conversation sizes are highly skewed: approximately 90–93% contain only one observed non-retweet tweet. Multi-user conversations are particularly rare (0.65–1.45% of all conversations), even among the much larger London sample. The original root tweet is observed in roughly three-quarters of conversations, with somewhat higher coverage in Portland. Although retweet-based recovery succeeds in almost every missing-root case *where suitable retweet evidence exists*, it reconstructs only a few thousand roots across the three cities and therefore does not substantially reduce overall root missingness.


