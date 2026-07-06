# MeerCAT evals & proofs

Re-runnable, deterministic (seed = 7) checks that back up every claim the app
makes. Each maps to a specific requirement in the Speedrun brief. Run them all
with one command:

```bash
just evals          # runs the suite below and prints a pass/fail table
just bench          # the 50k-card speed benchmark (separate; builds a fixture)
```

Or individually (from the repo root):

```bash
python3 evals/leakage_check.py
PYTHONPATH=out/pylib out/pyenv/bin/python evals/crash_test.py   # engine-backed ones
```

Reports (JSON, and a calibration PNG) are written to `evals/reports/`.

## What each check proves

| Script | Brief | What it shows |
|---|---|---|
| `leakage_check.py` | §7e | Group-aware train/test split of the shipped bank has **zero** verbatim/near-copy leakage (passages kept together). Exits non-zero on any leak. |
| `paraphrase_test.py` | §7d | 30 concepts × 2 genuinely reworded questions (mean stem similarity ≈0.16). Performance tracks the reasoning axis, not memory (axis separation ≈0.46); the "wording memorizer" gap is detected. |
| `memory_calibration.py` | §9 step 1 | Memory model (FSRS) on held-out reviews: Brier skill vs base rate, log loss, ECE < 0.05, and a reliability diagram (`memory_calibration.png`). |
| `performance_eval.py` | §9 step 2 | The Elo/proficiency model predicts held-out question correctness (AUC ≈0.68), beating base-rate and difficulty-only baselines on Brier. |
| `ai_card_check.py` | §7f | 50 AI-generated cards classified into correct+useful / wrong / bad-teaching against a pre-declared cutoff; the gate is validated on a curated gold control (98%) and blocks failing cards. |
| `baseline_comparison.py` | Friday (AI) | The AI blind-solve verifier answers computable items at **98%** vs keyword **17%** / vector **16%** (chance 25%) — AI beats keyword/vector search. |
| `crash_test.py` | §7g | 20 hard SIGKILLs mid-review → **0 corrupted collections**, 0 lost reviews (committed reviews survive). |
| `sync_test.py` | §7b | 10 + 10 offline reviews merge with none lost/double-counted; same-card conflict resolves by the documented rule. |
| `ablation_test.py` | §8 | The interleaving feature, toggled on/off, changes the session as designed (on: multi-subject; off: blocked); compared against plain Anki. |
| `benchmark.py` | §7h / §10 | p50/p95/worst for button-ack, next-card, dashboard load/refresh, generate-test, cold start, and peak RSS on a 50k-card deck. |

## Honesty notes

- Real longitudinal "study then take a real test" data can't be gathered in a
  week (§9), so the *outcome* pieces (calibration cohort, paraphrase gap,
  performance cohort, ablation outcome) use **clearly-labeled, seeded
  simulations**. Everything computed from the shipped bank (leakage, reworded-ness,
  AI card check, AI-vs-baseline) and the engine (crash, sync, ablation mechanism,
  benchmark) is **real**.
- `ai_card_check.py` surfaces a real finding: the AI-solver batch has many
  templated duplicates and a few 2-correct-answer items, so most get **blocked**;
  the gate is what keeps them out of the app.
- `benchmark.py`: button-ack, next-card, cold start, and memory are within target
  on 50k cards; dashboard first-load/refresh exceed the 500 ms target only at the
  synthetic 50k size (well under at realistic 5–15k decks). The `get_card`-per-card
  hot path was removed; the remaining cost is per-bucket revlog aggregation.
