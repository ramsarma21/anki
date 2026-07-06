# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""AI vs. a simpler baseline (Speedrun: "beat keyword or vector search").

The AI component that gates item correctness is the itemgen *blind-solve
verifier*: an LLM re-solves each generated MCQ from scratch and the item only
ships if the model independently lands on the key. Here we prove that AI step
beats the two simple alternatives the brief names — keyword and vector search —
at the same task: pick the correct option.

Methods (all pick one option per item; ground truth is the known key label):
  * chance   : 1 / (number of options)               — the floor
  * keyword  : option with max token-overlap vs stem  — keyword search
  * vector   : option with max TF-IDF cosine vs stem  — vector search
  * ai       : the recorded blind-solve answer         — our AI

Data: itemgen/data/reports/compute_track_items.json (216 solver-built computable
items with recorded blind-solve verdicts). Lexical baselines are computed here,
so the whole comparison is re-runnable offline.

    python evals/baseline_comparison.py
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter

from common import REPO_ROOT, banner, tokens, write_report

ITEMS_PATH = REPO_ROOT / "itemgen" / "data" / "reports" / "compute_track_items.json"
CLAIM_MIN_LIFT = 0.30  # AI must beat the best lexical baseline by >= 30 points


def _idf(docs: list[list[str]]) -> dict[str, float]:
    df: Counter[str] = Counter()
    for d in docs:
        for t in set(d):
            df[t] += 1
    n = len(docs)
    return {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}


def _tfidf(toks: list[str], idf: dict[str, float]) -> dict[str, float]:
    tf = Counter(toks)
    vec = {t: (tf[t] / len(toks)) * idf.get(t, 1.0) for t in tf} if toks else {}
    norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
    return {t: w / norm for t, w in vec.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(w * b.get(t, 0.0) for t, w in a.items())


def run() -> dict:
    banner("AI (blind-solve) vs keyword/vector search — answer selection")
    if not ITEMS_PATH.exists():
        print(f"Missing {ITEMS_PATH}; run the itemgen compute track first.")
        return {"error": "missing items", "passed": False}

    items = json.loads(ITEMS_PATH.read_text())
    # Corpus IDF over stems + option texts for the vector baseline.
    corpus = []
    for it in items:
        corpus.append(tokens(it["stem"]))
        for o in it["options"]:
            corpus.append(tokens(o.get("text", "")))
    idf = _idf(corpus)

    n = 0
    correct = {"chance": 0.0, "keyword": 0, "vector": 0, "ai": 0}
    for it in items:
        opts = it["options"]
        key = it.get("key_label")
        if not opts or key is None:
            continue
        n += 1
        labels = [o["label"] for o in opts]
        correct["chance"] += 1.0 / len(opts)

        stem_set = set(tokens(it["stem"]))
        # keyword: max token overlap of option text with the stem
        kw = max(opts, key=lambda o: len(stem_set & set(tokens(o.get("text", "")))))
        correct["keyword"] += int(kw["label"] == key)

        # vector: max TF-IDF cosine of option vs stem
        stem_vec = _tfidf(tokens(it["stem"]), idf)
        vec = max(opts, key=lambda o: _cosine(stem_vec, _tfidf(tokens(o.get("text", "")), idf)))
        correct["vector"] += int(vec["label"] == key)

        # ai: recorded blind-solve answer
        blind = it.get("verify", {}).get("blind_answer")
        correct["ai"] += int(blind == key)

    acc = {
        "chance": round(correct["chance"] / n, 4),
        "keyword": round(correct["keyword"] / n, 4),
        "vector": round(correct["vector"] / n, 4),
        "ai": round(correct["ai"] / n, 4),
    }
    print(f"Items: {n}")
    for name in ("chance", "keyword", "vector", "ai"):
        print(f"  {name:8s} accuracy {acc[name]:.3f}")

    best_lex = max(acc["keyword"], acc["vector"])
    lift = acc["ai"] - best_lex
    passed = lift >= CLAIM_MIN_LIFT
    print(f"\nAI lift over best lexical baseline: {lift:+.3f}  (claim >= {CLAIM_MIN_LIFT})")

    report = {
        "items": n,
        "accuracy": acc,
        "ai_lift_over_best_lexical": round(lift, 4),
        "claim": {"min_lift": CLAIM_MIN_LIFT, "passed": passed},
        "note": "AI = recorded blind-solve verdict; lexical baselines computed offline here.",
    }
    path = write_report("baseline_comparison_report.json", report)
    print(f"\nRESULT: {'PASS' if passed else 'FAIL'} — AI beats keyword & vector search")
    print(f"Report: {path}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result.get("claim", {}).get("passed") else 1)
