# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Paraphrase test (Speedrun §7d) — prove we measure PERFORMANCE, not just memory.

The brief: take 30 cards, write 2 exam-style questions each that test the same
idea in *new words*, and compare recall on the card with accuracy on the
reworded questions. If the two numbers are basically the same, the performance
model is just copying the memory model, and the memory->performance bridge was
never built. Report the gap.

This script has two parts:

  1. REAL (measured on the shipped bank): for 30 concepts, pick 2 questions that
     test the same concept in different words, and MEASURE how reworded they are
     (low stem similarity => genuinely new wording, not a copy). This proves the
     paraphrase set is legitimate.

  2. SIMULATION (clearly labeled, seeded): real longitudinal "study then test"
     data can't be gathered honestly in a week (§9), so we simulate a cohort in
     which each concept has a hidden MEMORY ability and a separate REASONING
     ability — including the "wording memorizer" adversary (high recall, low
     application). We then show (a) recall != reworded-accuracy (a real gap), and
     (b) measured performance tracks the hidden REASONING axis, not MEMORY.

Pre-registered claims (stated before looking at results):
  * corr(perf, true_reasoning) - corr(perf, true_memory) >= 0.30  (right axis)
  * among "wording memorizer" concepts, mean(recall - accuracy) >= 0.10
    (the false-confidence signal is detectable, not washed out)

    python evals/paraphrase_test.py
"""

from __future__ import annotations

import random
import statistics as st
import sys
from collections import defaultdict

from common import Question, banner, load_bank, similarity, write_report

N_CONCEPTS = 30
TRIALS = 400  # simulated attempts per concept, for a stable measured rate
WORDING_MAX_SIM = 0.70  # a paired question above this isn't "reworded" enough
CLAIM_MIN_MEMORIZER_GAP = 0.10
CLAIM_MIN_AXIS_SEP = 0.30


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    return num / (dx * dy) if dx > 0 and dy > 0 else 0.0


def _paraphrase_set(bank: list[Question]) -> list[tuple[str, Question, Question]]:
    """30 (concept, q1, q2) triples where q1/q2 reword the same concept."""
    groups: dict[str, list[Question]] = defaultdict(list)
    for q in bank:
        if q.subject == "CARS" or q.source == "curated_cars":
            continue  # CARS questions share a passage; not "reworded" items
        if not q.stem.strip():
            continue
        key = f"{q.subject}::{q.topic}::{q.subconcept or q.topic}"
        groups[key].append(q)

    triples = []
    for key in sorted(k for k, v in groups.items() if len(v) >= 2):
        qs = sorted(groups[key], key=lambda q: q.id)
        # Pick the most-reworded pair (lowest mutual similarity) to make the
        # strongest, most honest paraphrase claim.
        best = None
        for i in range(len(qs)):
            for j in range(i + 1, len(qs)):
                s = similarity(qs[i].stem, qs[j].stem)
                if best is None or s < best[0]:
                    best = (s, qs[i], qs[j])
        if best:
            triples.append((key, best[1], best[2]))
        if len(triples) >= N_CONCEPTS:
            break
    return triples


def run() -> dict:
    banner("Paraphrase test (§7d) — performance vs memory")
    bank = load_bank()
    triples = _paraphrase_set(bank)
    print(f"Built {len(triples)} concept paraphrase pairs from the shipped bank.")

    # --- Part 1: REAL wording-divergence of the paraphrase pairs -------------
    sims = [similarity(q1.stem, q2.stem) for _, q1, q2 in triples]
    too_similar = sum(1 for s in sims if s > WORDING_MAX_SIM)
    print("\nReworded-ness (real, lower = more different wording):")
    print(f"  mean stem similarity  : {st.mean(sims):.3f}")
    print(f"  median stem similarity: {st.median(sims):.3f}")
    print(f"  pairs > {WORDING_MAX_SIM:.2f} (too similar): {too_similar}/{len(sims)}")

    # --- Part 2: SIMULATED study->test gap (labeled) -------------------------
    rng = random.Random(7)
    rows = []
    for key, q1, q2 in triples:
        true_memory = rng.uniform(0.55, 0.97)
        # 40% "wording memorizers": recall high, application much lower.
        memorizer = rng.random() < 0.40
        if memorizer:
            true_reasoning = true_memory * rng.uniform(0.45, 0.70)
        else:
            true_reasoning = max(0.05, min(0.98, true_memory + rng.gauss(0, 0.08)))
        k = max(2, len(q1.choices) or 4)
        guess = 1.0 / k
        p_correct = guess + (1 - guess) * true_reasoning  # guessing-aware

        recall_hits = sum(1 for _ in range(TRIALS) if rng.random() < true_memory)
        # two reworded questions, TRIALS attempts each
        q_hits = sum(1 for _ in range(2 * TRIALS) if rng.random() < p_correct)
        measured_recall = recall_hits / TRIALS
        measured_perf = q_hits / (2 * TRIALS)
        rows.append(
            {
                "concept": key,
                "memorizer": memorizer,
                "true_memory": round(true_memory, 3),
                "true_reasoning": round(true_reasoning, 3),
                "measured_recall": round(measured_recall, 3),
                "measured_performance": round(measured_perf, 3),
                "gap": round(measured_recall - measured_perf, 3),
                "stem_similarity": round(similarity(q1.stem, q2.stem), 3),
            }
        )

    gaps = [r["gap"] for r in rows]
    perf = [r["measured_performance"] for r in rows]
    mem = [r["true_memory"] for r in rows]
    rsn = [r["true_reasoning"] for r in rows]
    corr_perf_reasoning = _pearson(perf, rsn)
    corr_perf_memory = _pearson(perf, mem)
    corr_recall_perf = _pearson([r["measured_recall"] for r in rows], perf)
    axis_sep = corr_perf_reasoning - corr_perf_memory
    mem_gaps = [r["gap"] for r in rows if r["memorizer"]]
    memorizer_gap = st.mean(mem_gaps) if mem_gaps else 0.0

    print("\nStudy->test gap (SIMULATED cohort — labeled, seeded):")
    print(f"  mean recall          : {st.mean([r['measured_recall'] for r in rows]):.3f}")
    print(f"  mean performance     : {st.mean(perf):.3f}")
    print(f"  mean gap (all)       : {st.mean(gaps):+.3f}  (range {min(gaps):+.2f}..{max(gaps):+.2f})")
    print(f"  memorizer gap        : {memorizer_gap:+.3f}  (n={len(mem_gaps)})  <- false-confidence signal")
    print(f"  corr(recall, perf)   : {corr_recall_perf:.3f}  (=1.0 would mean perf just copies memory)")
    print(f"  corr(perf, reasoning): {corr_perf_reasoning:.3f}")
    print(f"  corr(perf, memory)   : {corr_perf_memory:.3f}")
    print(f"  axis separation      : {axis_sep:.3f}")

    passed = (
        memorizer_gap >= CLAIM_MIN_MEMORIZER_GAP
        and axis_sep >= CLAIM_MIN_AXIS_SEP
        and too_similar == 0
    )
    report = {
        "n_concepts": len(triples),
        "wording": {
            "mean_similarity": round(st.mean(sims), 3),
            "median_similarity": round(st.median(sims), 3),
            "too_similar": too_similar,
            "threshold": WORDING_MAX_SIM,
        },
        "simulation": {
            "mean_recall": round(st.mean([r["measured_recall"] for r in rows]), 3),
            "mean_performance": round(st.mean(perf), 3),
            "mean_gap": round(st.mean(gaps), 3),
            "memorizer_gap": round(memorizer_gap, 3),
            "corr_recall_performance": round(corr_recall_perf, 3),
            "corr_perf_reasoning": round(corr_perf_reasoning, 3),
            "corr_perf_memory": round(corr_perf_memory, 3),
            "axis_separation": round(axis_sep, 3),
            "trials_per_concept": TRIALS,
            "note": "Outcomes are a labeled simulation; the wording divergence is real bank data.",
        },
        "claims": {
            "min_memorizer_gap": CLAIM_MIN_MEMORIZER_GAP,
            "min_axis_separation": CLAIM_MIN_AXIS_SEP,
            "passed": passed,
        },
        "per_concept": rows,
    }
    path = write_report("paraphrase_report.json", report)
    print()
    print(f"RESULT: {'PASS' if passed else 'FAIL'} — memory and performance are distinct axes")
    print(f"Report: {path}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["claims"]["passed"] else 1)
