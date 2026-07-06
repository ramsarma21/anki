# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Leakage check (Speedrun §7e).

Scans the question bank for test items — or near-copies of them — that leaked
into the "training"/serving pool. Leaked data makes a model look smarter than it
is, so the brief zeroes that score. This gate proves the split is clean.

Two independent scans:

  1. HELD-OUT SPLIT LEAKAGE: carve a deterministic held-out *test* split out of
     the bank (the items the performance/calibration evals score on) and confirm
     no test stem is an exact or near copy of any *train* stem.

  2. CROSS-SOURCE LEAKAGE: confirm no AI-generated item (`source == "ai_solver"`)
     is a near-copy of a human-curated item (our gold reference), which would let
     the AI "beat" the baseline by regurgitating the answer key.

Near-copy = similarity >= THRESHOLD (token-Jaccard or char-ratio; see common.py).
Exit code is non-zero when anything leaks, so this can gate CI.

    python evals/leakage_check.py
"""

from __future__ import annotations

import sys

from collections import Counter

from common import (
    Question,
    banner,
    jaccard,
    load_bank,
    passage_groups,
    ratio,
    token_set,
    train_test_split,
    write_report,
)

THRESHOLD = 0.85  # >= this similarity between two different items == a near-copy
# Only pay for the expensive char-level diff when tokens already overlap a lot;
# a genuine near-copy always clears this cheap token-Jaccard prefilter.
_PREFILTER = 0.6


def _worst_match(
    needle: Question, pool: list[tuple[Question, set[str]]], needle_ts: set[str]
) -> tuple[float, Question | None]:
    best, best_q = 0.0, None
    for h, h_ts in pool:
        if h.id == needle.id:
            continue
        s = jaccard(needle_ts, h_ts)
        if s >= _PREFILTER:  # candidate — confirm with the char-level ratio
            s = max(s, ratio(needle.stem, h.stem))
        if s > best:
            best, best_q = s, h
    return best, best_q


def _scan(label: str, probes: list[Question], pool: list[Question]) -> dict:
    pool_ts = [(h, token_set(h.stem)) for h in pool]
    leaks = []
    worst = 0.0
    for q in probes:
        s, match = _worst_match(q, pool_ts, token_set(q.stem))
        worst = max(worst, s)
        if s >= THRESHOLD and match is not None:
            leaks.append(
                {
                    "similarity": round(s, 3),
                    "probe_id": q.id,
                    "match_id": match.id,
                    "probe_stem": q.stem[:120],
                    "match_stem": match.stem[:120],
                }
            )
    print(
        f"{label}: {len(probes)} probes vs {len(pool)} pool items — "
        f"worst similarity {worst:.3f}, {len(leaks)} leak(s)"
    )
    for lk in leaks[:10]:
        print(f"    ! {lk['similarity']}  test#{lk['probe_id']} ~= train#{lk['match_id']}")
        print(f"        probe: {lk['probe_stem']}")
        print(f"        match: {lk['match_stem']}")
    return {"probes": len(probes), "pool": len(pool), "worst": round(worst, 3), "leaks": leaks}


def run() -> dict:
    banner("Leakage check (§7e) — is the held-out split clean?")
    bank = load_bank()

    # Passage-aware grouping: several CARS questions share one reading passage,
    # so they must stay in the same split. Report how many multi-item groups
    # exist so the split is transparent, not magic.
    groups = passage_groups(bank)
    sizes = Counter(groups.values())
    multi = {g: n for g, n in sizes.items() if n > 1}
    grouped_items = sum(multi.values())
    print(
        f"Passage grouping: {len(sizes)} groups "
        f"({len(multi)} multi-question passages covering {grouped_items} items)"
    )

    train, test = train_test_split(bank)
    print(f"Bank: {len(bank)} items  ->  train {len(train)} / held-out test {len(test)}")

    split_scan = _scan("Held-out split leakage", test, train)

    ai = [q for q in bank if q.source == "ai_solver"]
    curated = [q for q in bank if q.source != "ai_solver"]
    cross_scan = _scan("Cross-source (AI vs curated) leakage", ai, curated)

    total_leaks = len(split_scan["leaks"]) + len(cross_scan["leaks"])
    clean = total_leaks == 0
    report = {
        "threshold": THRESHOLD,
        "bank_size": len(bank),
        "passage_groups": {"total": len(sizes), "multi_question": len(multi), "grouped_items": grouped_items},
        "held_out_split": split_scan,
        "cross_source": cross_scan,
        "total_leaks": total_leaks,
        "clean": clean,
    }
    path = write_report("leakage_report.json", report)
    print()
    print(f"RESULT: {'CLEAN — no leakage' if clean else f'LEAKAGE FOUND ({total_leaks})'}")
    print(f"Report: {path}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["clean"] else 1)
