#!/usr/bin/env python3
"""Quick check: how does the embedding model react to the @USER mention-run buckets?

Run on the server (uses the same model and max_seq_length as 01_generate_embeddings.py):
    python check_mention_bucketing.py

Writes nothing to disk and does not touch the database.

What it reports
  1. How many transformer tokens each mention form uses.
  2. SAME text, different mention prefix: cosine(text without mentions, text with prefix).
     High values (close to 1) = the prefix does not change what the text means to the model.
  3. DIFFERENT texts, same prefix: mean pairwise cosine between unrelated texts.
     If this rises a lot as the prefix grows, the prefix dominates the embedding and
     unrelated short texts would cluster together because of their mentions.
"""
import itertools

import numpy as np
from sentence_transformers import SentenceTransformer

from pipeline_config import MODEL_NAME, MAX_SEQ_LENGTH

PREFIXES = {
    "none": "",
    "1 (@USER)": "@USER ",
    "2-4 (@USER @USER)": "@USER @USER ",
    "5+ (@USER x3)": "@USER @USER @USER ",
    "old: 40 x @USER": "@USER " * 40,
}
TEXTS = [
    "haha",
    "😂😂",
    "thanks!",
    "congrats on the new job, well deserved",
    "brexit vote tomorrow, who are you backing?",
    "arsenal won 3-0 today, what a game",
    "great lunch at the new burger place in soho",
    "the train to brighton is delayed again",
]


def main():
    model = SentenceTransformer(MODEL_NAME)
    model.max_seq_length = MAX_SEQ_LENGTH
    tok = model.tokenizer

    print("1) Tokens used by each mention form (without special tokens)")
    for name, p in PREFIXES.items():
        if p:
            n = len(tok(p.strip(), add_special_tokens=False)["input_ids"])
            print(f"   {name:22s} {n:4d} tokens")

    emb = {}
    for name, p in PREFIXES.items():
        emb[name] = model.encode([p + t for t in TEXTS], normalize_embeddings=True,
                                 convert_to_numpy=True, show_progress_bar=False)
    base = emb["none"]

    print("\n2) Same text, with vs without prefix: cosine (higher = prefix matters less)")
    header = "   " + "text".ljust(44) + "".join(n[:12].rjust(14) for n in PREFIXES if n != "none")
    print(header)
    for i, t in enumerate(TEXTS):
        row = "   " + t[:42].ljust(44)
        for name in PREFIXES:
            if name == "none":
                continue
            row += f"{float(base[i] @ emb[name][i]):14.3f}"
        print(row)

    print("\n3) Different texts, same prefix: mean pairwise cosine (lower = texts stay distinct)")
    for name in PREFIXES:
        e = emb[name]
        sims = [float(e[a] @ e[b]) for a, b in itertools.combinations(range(len(TEXTS)), 2)]
        print(f"   {name:22s} mean={np.mean(sims):.3f}  min={np.min(sims):.3f}  max={np.max(sims):.3f}")

    print("\nRead: section 2 values should stay high and section 3 means should rise only a little"
          "\nfrom 'none' to the bucketed forms. A big jump for '5+' means the prefix dominates short texts.")


if __name__ == "__main__":
    main()
