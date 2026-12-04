#!/usr/bin/env python3
"""Add cleaned conversation text to the shared thread_table.

Adds (if missing) and fills seven columns on thread_table:
    thread_text_cleaned  TEXT     cleaned corrected_thread_text (rules below)
    n_cleaned_words      INTEGER  whitespace tokens in thread_text_cleaned (0 if no text)
    n_content_words      INTEGER  tokens that carry text beyond the @USER / URL
                                  placeholders and punctuation (emoji count as content)
    n_mentions           INTEGER  number of user mentions in the thread text
    max_mention_run      INTEGER  longest run of consecutive mentions
    n_urls               INTEGER  number of URLs in the thread text
    thread_text_category TEXT     topic        - at least MIN_CONTENT_WORDS content words
                                  link_only    - no content words, at least one URL
                                  mention_only - no content words, no URL, a mention
                                  no_text      - none of the above (no observed text)

Topic threads can enter the topic model (08_topic_models); the other categories
are form-only text (mentions and/or links), categorised by rule.

Cleaning rules (mention runs are collapsed so that long reply-prefix chains do
not fill the embedding window; the exact counts are kept in n_mentions /
max_mention_run):
    1. repair malformed HTML entities, then HTML-unescape
    2. URLs        -> URL
    3. @handles    -> @USER
    4. a run of consecutive @USER tokens (any length) -> a single "@USER"
    5. '#tag'      -> 'tag'
    6. normalise whitespace

IMPORTANT: 01_create_conversation_table.py DROPS and recreates thread_table,
which removes these columns. Re-run this script after every reconstruction
(RUN_CLEANING=1 in run_thread_pipeline.sh).

At the end (RUN_VACUUM = True) the script runs VACUUM ANALYZE thread_table.

Restart-safe: rows are processed in (city, conversation_id) pages; a row counts
as done once n_cleaned_words IS NOT NULL. Each page is committed separately.
Only the seven new columns are written; no existing column is modified.
"""

import html
import io
import json
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import psycopg2

CONNECTION_PATH = Path("/home/ilyesvirag/twitter/venv/connection.json")
TABLE = "thread_table"
CITIES = ["london", "amsterdam", "portland"]   # city values as stored in thread_table
PAGE_SIZE = 50_000
# Run VACUUM ANALYZE on thread_table at the end: marks the old row versions left by
# the updates as reusable and collects planner statistics on the new columns.
RUN_VACUUM = True
# Threads with at least this many content words are 'topic' threads.
MIN_CONTENT_WORDS = 1

URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]+")
MENTION_RUN_RE = re.compile(r"@USER(?:\s+@USER)*")
HASHTAG_RE = re.compile(r"#([^\s#]+)")
MALFORMED_ENTITY_RE = re.compile(r"&(amp|gt|lt|quot|apos);+", re.IGNORECASE)
WHITESPACE_RE = re.compile(r"\s+")

PLACEHOLDER_RE = re.compile(r"@USER|URL")



def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def is_content_token(token):
    """True if the token has any non-punctuation character once placeholders are removed."""
    rest = PLACEHOLDER_RE.sub("", token)
    return any(not unicodedata.category(ch).startswith("P") for ch in rest)


def text_category(n_content, n_urls, n_mentions):
    """Text category of a thread from its cleaned counts."""
    if n_content >= MIN_CONTENT_WORDS:
        return "topic"
    if n_urls > 0:
        return "link_only"
    if n_mentions > 0:
        return "mention_only"
    return "no_text"


def clean_text(value):
    """Return (cleaned_text, n_words, n_content_words, n_mentions, max_mention_run, n_urls)."""
    if value is None or not value.strip():
        return None, 0, 0, 0, 0, 0
    value = MALFORMED_ENTITY_RE.sub(lambda m: f"&{m.group(1)};", value)
    value = html.unescape(value)
    value, n_urls = URL_RE.subn("URL", value)
    value = MENTION_RE.sub("@USER", value)

    n_mentions = 0
    max_run = 0

    def repl(m):
        nonlocal n_mentions, max_run
        run = m.group(0).count("@USER")
        n_mentions += run
        max_run = max(max_run, run)
        return "@USER"

    value = MENTION_RUN_RE.sub(repl, value)
    value = HASHTAG_RE.sub(r"\1", value)
    value = WHITESPACE_RE.sub(" ", value).strip()
    if not value:
        return None, 0, 0, n_mentions, max_run, n_urls
    tokens = value.split()
    n_content = sum(is_content_token(t) for t in tokens)
    return value, len(tokens), n_content, n_mentions, max_run, n_urls


def copy_value(x):
    if x is None:
        return r"\N"
    return (str(x).replace("\\", "\\\\").replace("\t", " ")
            .replace("\n", " ").replace("\r", " "))


def connect():
    with open(CONNECTION_PATH, encoding="utf-8") as f:
        c = json.load(f)
    return psycopg2.connect(dbname=c["database"], user=c["user"], password=c["password"],
                            host=c["host"], port=c["port"])


def main():
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()

    for col, typ in [("thread_text_cleaned", "TEXT"), ("n_cleaned_words", "INTEGER"),
                     ("n_content_words", "INTEGER"), ("n_mentions", "INTEGER"),
                     ("max_mention_run", "INTEGER"), ("n_urls", "INTEGER"),
                     ("thread_text_category", "TEXT")]:
        cur.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.commit()
    log("columns present")

    # Staging table with exactly the target column types; lives for this session.
    cur.execute(f"""
        CREATE TEMP TABLE tmp_thread_clean AS
        SELECT city, conversation_id, thread_text_cleaned, n_cleaned_words,
               n_content_words, n_mentions, max_mention_run, n_urls, thread_text_category
        FROM {TABLE} WITH NO DATA
    """)
    conn.commit()

    update_sql = f"""
        UPDATE {TABLE} AS t
        SET thread_text_cleaned = s.thread_text_cleaned,
            n_cleaned_words     = s.n_cleaned_words,
            n_content_words     = s.n_content_words,
            n_mentions          = s.n_mentions,
            max_mention_run     = s.max_mention_run,
            n_urls              = s.n_urls,
            thread_text_category = s.thread_text_category
        FROM tmp_thread_clean AS s
        WHERE t.city = s.city AND t.conversation_id = s.conversation_id
          AND t.n_cleaned_words IS NULL
    """

    for city in CITIES:
        cur.execute(f"""SELECT COUNT(*), COUNT(*) FILTER (WHERE n_cleaned_words IS NULL)
                        FROM {TABLE} WHERE city = %s""", (city,))
        total, pending = cur.fetchone()
        conn.commit()
        log(f"{city}: {total:,} threads, {pending:,} to clean")
        if total == 0:
            log(f"WARNING: no rows for city={city!r}; check the spelling in CITIES")
            continue
        if pending == 0:
            continue

        started = time.time()
        done = 0
        last_id = None
        while True:
            if last_id is None:
                cur.execute(f"""
                    SELECT conversation_id, corrected_thread_text FROM {TABLE}
                    WHERE city = %s AND n_cleaned_words IS NULL
                    ORDER BY conversation_id LIMIT %s""", (city, PAGE_SIZE))
            else:
                cur.execute(f"""
                    SELECT conversation_id, corrected_thread_text FROM {TABLE}
                    WHERE city = %s AND conversation_id > %s AND n_cleaned_words IS NULL
                    ORDER BY conversation_id LIMIT %s""", (city, last_id, PAGE_SIZE))
            rows = cur.fetchall()
            if not rows:
                conn.commit()
                break

            buf = io.StringIO()
            for conv_id, raw in rows:
                cleaned, n_words, n_content, n_ment, max_run, n_urls = clean_text(raw)
                category = text_category(n_content, n_urls, n_ment)
                buf.write("\t".join([copy_value(city), copy_value(conv_id), copy_value(cleaned),
                                     str(n_words), str(n_content), str(n_ment), str(max_run),
                                     str(n_urls), category]) + "\n")
            buf.seek(0)

            cur.execute("TRUNCATE tmp_thread_clean")
            cur.copy_expert("COPY tmp_thread_clean FROM STDIN WITH (FORMAT text)", buf)
            cur.execute(update_sql)
            if cur.rowcount != len(rows):
                conn.rollback()
                raise RuntimeError(f"{city}: page after {last_id}: staged {len(rows):,}, "
                                   f"updated {cur.rowcount:,}; page rolled back")
            conn.commit()

            last_id = rows[-1][0]
            done += len(rows)
            rate = done / max(time.time() - started, 1e-9)
            eta = (pending - done) / rate / 3600 if rate else float("nan")
            log(f"{city}: {done:,}/{pending:,} ({done / pending:.1%}) | {rate:,.0f} rows/s | ETA {eta:.1f} h")

        cur.execute(f"""
            SELECT COUNT(*)                                             AS n_threads,
                   COUNT(*) FILTER (WHERE n_cleaned_words IS NULL)       AS n_not_processed,
                   COUNT(*) FILTER (WHERE corrected_thread_text IS NOT NULL
                                      AND thread_text_cleaned IS NULL)  AS n_text_but_empty_clean,
                   COUNT(*) FILTER (WHERE max_mention_run >= 5)          AS n_threads_mass_mention,
                   COUNT(*) FILTER (WHERE n_cleaned_words > 0 AND n_content_words = 0
                                      AND n_urls = 0)                   AS n_mention_only,
                   COUNT(*) FILTER (WHERE n_cleaned_words > 0 AND n_content_words = 0
                                      AND n_urls > 0)                   AS n_link_only,
                   COUNT(*) FILTER (WHERE n_content_words BETWEEN 1 AND 4) AS n_short_1_4_content_words,
                   AVG(n_cleaned_words)                                  AS mean_cleaned_words
            FROM {TABLE} WHERE city = %s""", (city,))
        cols = [d[0] for d in cur.description]
        log(f"{city} check: {dict(zip(cols, cur.fetchone()))}")
        conn.commit()

    cur.close()

    if RUN_VACUUM:
        # VACUUM cannot run inside a transaction block.
        conn.autocommit = True
        cur = conn.cursor()
        log(f"START  VACUUM ANALYZE {TABLE}")
        t = time.time()
        cur.execute(f"VACUUM ANALYZE {TABLE}")
        log(f"DONE   VACUUM ANALYZE {TABLE} ({(time.time() - t) / 60:.1f} min)")
        cur.close()
    else:
        log(f"Skipped VACUUM. Recommended (outside a transaction): VACUUM ANALYZE {TABLE};")

    conn.close()
    log("DONE")


if __name__ == "__main__":
    main()
