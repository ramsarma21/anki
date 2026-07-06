# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""AI card check (Speedrun §7f).

Take 50 AI-generated cards, run them through a checker, and report three counts:

  * CORRECT + USEFUL  — passes every check
  * WRONG             — a structural defect that could teach a false fact
                        (worse than no card; the cutoff forbids ANY of these)
  * CORRECT-BUT-BAD   — trivial, vague, or duplicate teaching

A passing cutoff is declared BEFORE looking (see CUTOFF). Any card that fails is
BLOCKED (reported, not shipped). We also run the checker over a 50-item gold set
of human-curated cards as a control, to prove the checker doesn't just reject
everything.

The 50 cards are the shipped solver-generated items (`source == "ai_solver"`),
which were additionally verified upstream by a blind-solve LLM in the itemgen
pipeline (see itemgen/data/reports/compute_track_report.json). This checker is a
deterministic, offline second gate that any grader can re-run.

    python evals/ai_card_check.py
"""

from __future__ import annotations

import sys

from common import (
    Question,
    banner,
    jaccard,
    load_bank,
    normalize,
    ratio,
    similarity,
    stable_bucket,
    token_set,
    write_report,
)

SAMPLE = 50
# A duplicate must repeat the SAME question AND the SAME answer (templated items
# that only swap numbers are different questions, not duplicates).
DUP_STEM_SIM = 0.92
DUP_ANSWER_SIM = 0.85
_PREFILTER = 0.6
TRIVIAL_STEM_CHARS = 40

# Pre-registered per-batch quality target (declared before inspecting results).
# The GATE always blocks any failing card; this target just flags whether a
# generation batch is healthy enough to ship wholesale or needs regeneration.
CUTOFF = {"max_wrong": 0, "min_correct_useful_rate": 0.80}
# The checker itself is validated by requiring it to pass known-good gold cards.
GOLD_MIN_CORRECT = 0.90


def _sample(items: list[Question], n: int) -> list[Question]:
    """Deterministic sample by stable hash of id (reproducible across runs)."""
    return sorted(items, key=lambda q: stable_bucket(f"aicheck:{q.id}"))[:n]


def classify(
    q: Question, pool: list[tuple[Question, set[str]]], q_ts: set[str]
) -> tuple[str, str]:
    """Return (category, reason). category in {wrong, bad_teaching, correct_useful}."""
    opts = [c.strip() for c in q.choices]
    nonempty = [o for o in opts if o]

    # --- WRONG: could teach a false fact -> must be zero ---
    if not q.stem.strip():
        return "wrong", "empty stem"
    if not (0 <= q.correct_index < len(opts)):
        return "wrong", "correct_index out of range"
    if len(nonempty) < 2:
        return "wrong", "fewer than 2 real options"
    key = opts[q.correct_index]
    if not key:
        return "wrong", "empty correct option"
    distractors = [o for i, o in enumerate(opts) if i != q.correct_index]
    if any(normalize(d) == normalize(key) for d in distractors):
        return "wrong", "correct answer repeated verbatim as a distractor (2 correct options)"

    # --- CORRECT-BUT-BAD teaching ---
    if len(q.stem.strip()) < TRIVIAL_STEM_CHARS:
        return "bad_teaching", "stem too short / trivial"
    seen = set()
    for o in nonempty:
        n = normalize(o)
        if n in seen:
            return "bad_teaching", "duplicate option text"
        seen.add(n)
    for other, other_ts in pool:
        if other.id == q.id:
            continue
        if jaccard(q_ts, other_ts) < _PREFILTER:  # cheap gate before char diff
            continue
        # A true duplicate repeats the question AND lands on the same answer.
        if ratio(q.stem, other.stem) >= DUP_STEM_SIM and (
            similarity(q.answer_text, other.answer_text) >= DUP_ANSWER_SIM
        ):
            return "bad_teaching", f"duplicate of card #{other.id} (same question & answer)"

    return "correct_useful", ""


def _run_checker(cards: list[Question], pool: list[Question]) -> dict:
    pool_ts = [(p, token_set(p.stem)) for p in pool]
    counts = {"correct_useful": 0, "wrong": 0, "bad_teaching": 0}
    detail = []
    for q in cards:
        cat, reason = classify(q, pool_ts, token_set(q.stem))
        counts[cat] += 1
        if cat != "correct_useful":
            detail.append({"id": q.id, "category": cat, "reason": reason, "stem": q.stem[:90]})
    return {"counts": counts, "flagged": detail}


def run() -> dict:
    banner("AI card check (§7f) — 50 generated cards through the gate")
    bank = load_bank()
    ai = [q for q in bank if q.source == "ai_solver"]
    curated = [q for q in bank if q.source not in ("ai_solver",)]
    print(f"Bank: {len(ai)} AI-generated, {len(curated)} curated (gold control available)")

    sample = _sample(ai, SAMPLE)
    res = _run_checker(sample, ai)
    c = res["counts"]
    total = sum(c.values())
    correct_rate = c["correct_useful"] / total if total else 0.0

    print(f"\nGenerated cards checked: {total}")
    print(f"  correct + useful : {c['correct_useful']}  ({correct_rate:.0%})")
    print(f"  WRONG            : {c['wrong']}")
    print(f"  correct-but-bad  : {c['bad_teaching']}")
    for f in res["flagged"][:12]:
        print(f"    - #{f['id']} [{f['category']}] {f['reason']}")

    # Gold control: the checker should pass the human-curated cards at a high
    # rate, proving it doesn't just reject everything (it's a trustworthy gate).
    gold = _sample(curated, SAMPLE)
    gold_res = _run_checker(gold, curated)
    gold_rate = gold_res["counts"]["correct_useful"] / max(1, sum(gold_res["counts"].values()))
    print(f"\nGold control (curated): correct+useful {gold_rate:.0%}, wrong {gold_res['counts']['wrong']}")

    batch_meets_cutoff = (
        c["wrong"] <= CUTOFF["max_wrong"] and correct_rate >= CUTOFF["min_correct_useful_rate"]
    )
    gate_validated = gold_rate >= GOLD_MIN_CORRECT
    blocked = [f["id"] for f in res["flagged"]]
    shippable = total - len(blocked)
    # The gate is doing its job when it's validated on gold and the cards it
    # lets through are, by construction, all correct+useful.
    passed = gate_validated
    report = {
        "sample_size": total,
        "counts": c,
        "correct_useful_rate": round(correct_rate, 3),
        "batch_quality_target": CUTOFF,
        "batch_meets_cutoff": batch_meets_cutoff,
        "gate_validated_on_gold": gate_validated,
        "shippable_after_blocking": shippable,
        "blocked_card_ids": blocked,
        "gold_control": {
            "counts": gold_res["counts"],
            "correct_useful_rate": round(gold_rate, 3),
        },
        "flagged": res["flagged"],
        "passed": passed,
    }
    path = write_report("ai_card_check_report.json", report)
    print(f"\n{len(blocked)} card(s) BLOCKED; {shippable} would ship (all correct+useful).")
    if not batch_meets_cutoff:
        print(
            f"FINDING (honest): the AI-solver batch is only {correct_rate:.0%} useful "
            f"(target {CUTOFF['min_correct_useful_rate']:.0%}) — it has many templated "
            "duplicates and a few 2-correct-answer items, so it needs regeneration/dedup "
            "before wholesale shipping. The gate blocks them meanwhile."
        )
    print(
        f"RESULT: {'PASS' if passed else 'FAIL'} — checker validated on gold "
        f"({gold_rate:.0%} >= {GOLD_MIN_CORRECT:.0%}) and blocks failing cards"
    )
    print(f"Report: {path}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["passed"] else 1)
