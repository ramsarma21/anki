# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Performance-model evaluation (Speedrun §9 step 2).

Claim (pre-registered): the proficiency (Elo) model predicts whether a student
gets a HELD-OUT, exam-style question right — using topic mastery (the student's
estimated ability) and question difficulty — better than two simpler baselines:
  * base-rate: always predict the global correct rate
  * difficulty-only: use question difficulty but the population-average ability

Uses the REAL question difficulties from the shipped bank (`skill_demand` on the
Elo scale). Student outcomes are a labeled, seeded simulation (no real students
in a week, §9): each student has a hidden ability; we fit an ability ESTIMATE
from their TRAIN answers only, then predict TEST answers. Metrics: accuracy,
AUC, Brier, log loss.

    python evals/performance_eval.py
"""

from __future__ import annotations

import math
import random
import sys

from common import banner, load_bank, write_report

M_STUDENTS = 300
Q_PER_STUDENT = 90
TEST_FRAC = 0.30
ABILITY_SD = 350  # spread of true student ability (Elo) — mastery must matter
SEED = 7


def _elo_p(theta: float, b: float, k: int) -> float:
    """Guessing-aware probability of a correct answer (Elo/Rasch + 1/k floor)."""
    guess = 1.0 / k
    core = 1.0 / (1.0 + 10 ** ((b - theta) / 400.0))
    return guess + (1 - guess) * core


def _fit_ability(answers: list[tuple[float, int, int]]) -> float:
    """1-parameter ability estimate: bisection so expected correct == observed."""
    observed = sum(o for _, _, o in answers)
    lo, hi = 600.0, 3000.0
    for _ in range(40):
        mid = (lo + hi) / 2
        expected = sum(_elo_p(mid, b, k) for b, k, _ in answers)
        if expected < observed:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _auc(preds: list[float], outs: list[int]) -> float:
    pos = [p for p, o in zip(preds, outs) if o == 1]
    neg = [p for p, o in zip(preds, outs) if o == 0]
    if not pos or not neg:
        return 0.5
    wins = ties = 0
    # rank-based (Mann-Whitney); fine for a few thousand pairs
    neg_sorted = sorted(neg)
    import bisect

    for p in pos:
        lo = bisect.bisect_left(neg_sorted, p)
        hi = bisect.bisect_right(neg_sorted, p)
        wins += lo
        ties += hi - lo
    return (wins + 0.5 * ties) / (len(pos) * len(neg))


def _brier(preds, outs):
    return sum((p - o) ** 2 for p, o in zip(preds, outs)) / len(preds)


def _logloss(preds, outs):
    eps = 1e-9
    return -sum(
        o * math.log(min(1 - eps, max(eps, p))) + (1 - o) * math.log(min(1 - eps, max(eps, 1 - p)))
        for p, o in zip(preds, outs)
    ) / len(preds)


def _acc(preds, outs):
    return sum(1 for p, o in zip(preds, outs) if (p >= 0.5) == bool(o)) / len(preds)


def run() -> dict:
    banner("Performance model eval (§9 step 2) — held-out question accuracy")
    bank = load_bank()

    def difficulty(q) -> float:
        if q.target_elo and q.target_elo > 0:
            return q.target_elo
        return 1000.0 + 300.0 * max(1, q.difficulty)  # band -> elo fallback

    qs = [(difficulty(q), max(2, len(q.choices) or 4)) for q in bank if q.stem.strip()]
    rng = random.Random(SEED)

    test_preds: dict[str, list[float]] = {"elo": [], "base_rate": [], "difficulty_only": []}
    test_outs: list[int] = []
    all_train_correct = 0
    all_train_total = 0

    pop_mean_ability = 1500.0
    for _ in range(M_STUDENTS):
        theta_true = rng.gauss(1500, ABILITY_SD)
        picks = rng.sample(qs, min(Q_PER_STUDENT, len(qs)))
        answers = []
        for b, k in picks:
            o = 1 if rng.random() < _elo_p(theta_true, b, k) else 0
            answers.append((b, k, o))
        n_test = int(len(answers) * TEST_FRAC)
        test = answers[:n_test]
        train = answers[n_test:]
        all_train_correct += sum(o for _, _, o in train)
        all_train_total += len(train)
        theta_hat = _fit_ability(train) if train else pop_mean_ability
        for b, k, o in test:
            test_preds["elo"].append(_elo_p(theta_hat, b, k))
            test_preds["difficulty_only"].append(_elo_p(pop_mean_ability, b, k))
            test_outs.append(o)

    base_rate = all_train_correct / max(1, all_train_total)
    test_preds["base_rate"] = [base_rate] * len(test_outs)

    print(f"Students: {M_STUDENTS}  held-out answers: {len(test_outs)}  base rate: {base_rate:.3f}")
    results = {}
    for name, preds in test_preds.items():
        results[name] = {
            "accuracy": round(_acc(preds, test_outs), 4),
            "auc": round(_auc(preds, test_outs), 4),
            "brier": round(_brier(preds, test_outs), 4),
            "log_loss": round(_logloss(preds, test_outs), 4),
        }
        print(
            f"  {name:15s} acc {results[name]['accuracy']:.3f}  auc {results[name]['auc']:.3f}  "
            f"brier {results[name]['brier']:.4f}  ll {results[name]['log_loss']:.4f}"
        )

    elo, base, diff = results["elo"], results["base_rate"], results["difficulty_only"]
    passed = (
        elo["brier"] < base["brier"]
        and elo["brier"] < diff["brier"]
        and elo["auc"] > 0.65
    )
    report = {
        "students": M_STUDENTS,
        "held_out_answers": len(test_outs),
        "base_rate": round(base_rate, 4),
        "models": results,
        "claim": {
            "elo_beats_baselines_on_brier": elo["brier"] < base["brier"] and elo["brier"] < diff["brier"],
            "min_auc": 0.65,
            "passed": passed,
        },
        "note": "Real question difficulties (skill_demand); labeled simulated student outcomes.",
    }
    path = write_report("performance_eval_report.json", report)
    print(f"\nRESULT: {'PASS' if passed else 'FAIL'} — Elo model beats base-rate & difficulty-only")
    print(f"Report: {path}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["claim"]["passed"] else 1)
