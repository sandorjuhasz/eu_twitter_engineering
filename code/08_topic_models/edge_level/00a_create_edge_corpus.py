"""Build the edge-thread links and the edges for London.

Inputs: interaction_table, tweet, and thread_table with the columns added by
07_threads (n_tweets_total from 01; cleaned text, text counts and
thread_text_category from 04_clean_thread_text.py).

Outputs (both are DROPPED and recreated):

1. LINK_TABLE (interaction_edge_thread_link_london): one row per edge-thread
   link, i.e. per edge and thread in which the two users interacted, with the
   number of interaction tweets (all, reply, mention only) in that thread.
   Stage 01 reads it to build the edge index used for the edge topic.

2. EDGE_TABLE (interaction_edge_london): one row per edge with interaction,
   thread and text counts, n_topic_threads and edge_text_category: 'topic' if
   the edge has at least one topic thread, otherwise link_only / mention_only /
   no_text from the summed counts. Edge topics are computed in stage 05.

Thread properties (text, counts, category) stay in thread_table. The modelling
population is the topic threads of thread_table with at least one link.

Every interaction tweet has a thread: 07_threads gives tweets without
conversation_id their own id as conversation_id, and 00a applies the same rule.
A thread is counted once per edge, however many interactions the edge had in
it. Thread texts are full observed conversations, so they can contain tweets
by other participants.
"""

import time

from pipeline_config import (
    CITY, INTERACTION_TABLE, TWEET_TABLE, THREAD_TABLE, LINK_TABLE,
    EDGE_TABLE, THREAD_CATEGORY_COLUMN, EDGE_CATEGORY_COLUMN,
    TOPIC_CATEGORY,
)
from topic_utils import connect, log

# Columns of thread_table that this pipeline needs (07_threads/01 and 04)
CLEAN_COLUMNS = ("thread_text_cleaned", "n_cleaned_words", "n_content_words",
                 "n_mentions", "max_mention_run", "n_urls", "thread_text_category",
                 "n_tweets_total")


def run_step(conn, step_name, sql, params=None):
    log(f"START: {step_name}")
    started = time.time()
    with conn.cursor() as cur:
        cur.execute(sql, params)
    conn.commit()
    log(f"FINISHED: {step_name} ({(time.time() - started) / 60:.2f} minutes)")


def check_thread_cleaning(conn):
    """Stop unless 04_clean_thread_text.py has processed every thread of CITY."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_name = %s AND column_name = ANY(%s)
        """, (THREAD_TABLE, list(CLEAN_COLUMNS)))
        present = {r[0] for r in cur.fetchall()}
        missing = sorted(set(CLEAN_COLUMNS) - present)
        if missing:
            raise RuntimeError(f"{THREAD_TABLE} lacks {missing}: "
                               "run 07_threads/04_clean_thread_text.py first.")
        cur.execute(f"SELECT COUNT(*) FROM {THREAD_TABLE} "
                    f"WHERE city = %s AND n_cleaned_words IS NULL", (CITY,))
        pending = cur.fetchone()[0]
    conn.commit()
    if pending:
        raise RuntimeError(f"{pending:,} {CITY} threads are not cleaned yet: "
                           "let 07_threads/04_clean_thread_text.py finish first.")
    log(f"Thread cleaning complete for {CITY}.")


def main():
    conn = connect()
    check_thread_cleaning(conn)

    # -------------------------------------------------------------------------
    # 1. Edge-thread links
    # -------------------------------------------------------------------------
    # interaction_type: 1 = reply only, 2 = mention only, 3 = reply and mention.
    # Only threads present in thread_table are kept (they carry the text).
    run_step(conn, "Create edge-thread link table", f"""
        DROP TABLE IF EXISTS {LINK_TABLE};
        CREATE TABLE {LINK_TABLE} AS
        -- The thread (conversation) of each tweet of the city. Same rule as
        -- 07_threads/01_create_conversation_table.py: a missing conversation_id
        -- is replaced by the tweet's own id (a root joins its thread, any other
        -- tweet becomes a single-tweet thread); a row with conversation_id wins.
        WITH tweet_conversations AS (
            SELECT DISTINCT ON (city, tweet_id)
                city,
                tweet_id,
                COALESCE(conversation_id, tweet_id) AS conversation_id
            FROM {TWEET_TABLE}
            WHERE city = %(city)s
            ORDER BY city, tweet_id, (conversation_id IS NULL), created_at
        )
        SELECT
            e.city,
            LEAST(e.user_id1_source, e.user_id2_interaction)    AS user_id1,
            GREATEST(e.user_id1_source, e.user_id2_interaction) AS user_id2,
            t.conversation_id,
            COUNT(DISTINCT e.tweet_id)::BIGINT
                AS n_interaction_tweets,
            COUNT(DISTINCT e.tweet_id) FILTER (WHERE e.interaction_type IN (1, 3))::BIGINT
                AS n_reply_tweets,
            COUNT(DISTINCT e.tweet_id) FILTER (WHERE e.interaction_type = 2)::BIGINT
                AS n_mention_only_tweets
        FROM {INTERACTION_TABLE} AS e
        INNER JOIN tweet_conversations AS t
            ON e.city = t.city
           AND e.tweet_id = t.tweet_id
        INNER JOIN {THREAD_TABLE} AS th
            ON th.city = t.city
           AND th.conversation_id = t.conversation_id
        WHERE e.city = %(city)s
          AND e.user_id1_source <> e.user_id2_interaction
        GROUP BY 1, 2, 3, 4;

        CREATE UNIQUE INDEX idx_{LINK_TABLE}_edge_thread
            ON {LINK_TABLE} (city, user_id1, user_id2, conversation_id);
        CREATE INDEX idx_{LINK_TABLE}_thread
            ON {LINK_TABLE} (city, conversation_id);
        ANALYZE {LINK_TABLE};
    """, {"city": CITY})

    # -------------------------------------------------------------------------
    # 2. Edges: summed counts, topic threads, text category
    # -------------------------------------------------------------------------
    run_step(conn, "Create edge table", f"""
        DROP TABLE IF EXISTS {EDGE_TABLE};
        CREATE TABLE {EDGE_TABLE} AS
        SELECT
            a.*,
            CASE
                WHEN a.n_topic_threads > 0 THEN %(topic)s
                WHEN a.n_urls > 0          THEN 'link_only'
                WHEN a.n_mentions > 0      THEN 'mention_only'
                ELSE 'no_text'
            END AS {EDGE_CATEGORY_COLUMN}
        FROM (
            SELECT
                l.city,
                l.user_id1,
                l.user_id2,
                SUM(l.n_interaction_tweets)::BIGINT  AS n_interaction_tweets,
                SUM(l.n_reply_tweets)::BIGINT        AS n_reply_tweets,
                SUM(l.n_mention_only_tweets)::BIGINT AS n_mention_only_tweets,
                COUNT(*)::BIGINT                     AS n_threads,
                COUNT(*) FILTER (WHERE th.{THREAD_CATEGORY_COLUMN} = %(topic)s)::BIGINT
                                                     AS n_topic_threads,
                SUM(th.n_tweets_total)::BIGINT       AS n_thread_tweets,
                SUM(th.n_content_words)::BIGINT      AS n_content_words,
                SUM(th.n_mentions)::BIGINT           AS n_mentions,
                MAX(th.max_mention_run)              AS max_mention_run,
                SUM(th.n_urls)::BIGINT               AS n_urls
            FROM {LINK_TABLE} AS l
            INNER JOIN {THREAD_TABLE} AS th
                ON th.city = l.city
               AND th.conversation_id = l.conversation_id
            GROUP BY l.city, l.user_id1, l.user_id2
        ) AS a;

        CREATE UNIQUE INDEX idx_{EDGE_TABLE}_edge
            ON {EDGE_TABLE} (city, user_id1, user_id2);
        CREATE INDEX idx_{EDGE_TABLE}_category
            ON {EDGE_TABLE} ({EDGE_CATEGORY_COLUMN});
        ANALYZE {EDGE_TABLE};
    """, {"topic": TOPIC_CATEGORY})

    # -------------------------------------------------------------------------
    # 3. Output summary
    # -------------------------------------------------------------------------
    with conn.cursor() as cur:
        threads = (f"(SELECT th.{THREAD_CATEGORY_COLUMN} FROM {THREAD_TABLE} th "
                   f"WHERE th.city = '{CITY}' AND EXISTS (SELECT 1 FROM {LINK_TABLE} l "
                   f"WHERE l.city = th.city AND l.conversation_id = th.conversation_id)) AS x")
        for source, column, unit in [(threads, THREAD_CATEGORY_COLUMN, "threads linked to an edge"),
                                     (EDGE_TABLE, EDGE_CATEGORY_COLUMN, "edges")]:
            cur.execute(f"""
                SELECT {column}, COUNT(*),
                       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2)
                FROM {source} GROUP BY 1 ORDER BY 2 DESC
            """)
            log(f"OUTPUT SUMMARY: {unit} by text category")
            for category, count, pct in cur.fetchall():
                log(f"  {category:13s} {count:>12,} {unit} ({pct}%)")

        cur.execute(f"""
            SELECT COUNT(*),
                   COUNT(*) FILTER (WHERE n_topic_threads > 1),
                   SUM(n_topic_threads)
            FROM {EDGE_TABLE} WHERE {EDGE_CATEGORY_COLUMN} = %s
        """, (TOPIC_CATEGORY,))
        n_topic_edges, n_aggregated, n_links = cur.fetchone()
        log(f"  topic edges: {n_topic_edges:,}; with more than one topic thread "
            f"(edge topic by vote): {n_aggregated:,}; topic edge-thread links: {n_links:,}")
    conn.commit()
    conn.close()
    log(f"Finished. Tables: {LINK_TABLE}, {EDGE_TABLE}")


if __name__ == "__main__":
    main()
