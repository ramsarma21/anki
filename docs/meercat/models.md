# MeerCAT model descriptions (memory · performance · readiness)

Three separate scores, never blended into one number, each shown with a range
and each with an explicit **give-up rule** (it shows nothing when it lacks data).
All three are computed in Rust by `ConfidenceService::ConceptOverview`
(`rslib/src/confidence/mod.rs`) and returned as `ScoreEstimate { has_value,
point, low, high, coverage, sureness, reason }`.

Evidence for the claims below is produced by `just evals` (see `evals/README.md`).

---

## 1. Memory — "can you recall this fact right now?"

- **Input:** Anki's FSRS retrievability R(t) for every reviewed card, from the
  native revlog/scheduling. Self-report (1–10) drives FSRS as usual; no answer
  time or keystroke data is used.
- **Score:** mean R across reviewed cards, as a retention **percentage**; the
  range is mean ± 1 SD. `coverage` = fraction of cards with memory state.
- **Give-up rule:** abstains until at least **20** reviewed cards have memory
  state (`MIN_CARDS`). Below that it returns `has_value = false` with a reason.
- **Calibration:** `evals/memory_calibration.py` — on held-out reviews the model
  beats a base-rate baseline (positive Brier skill), has ECE < 0.05, and produces
  a reliability diagram (`evals/reports/memory_calibration.png`).

## 2. Performance — "can you answer a new, exam-style question?"

- **Input:** objective correctness on application questions only. Each concept
  carries a two-axis Elo — **Knowledge** (fed by flashcards + recall items,
  capped near 1000) and **Reasoning** (fed by application items, up to 3000) —
  blended into a TOTAL proficiency P (`rslib/src/confidence/proficiency.rs`).
  Updates are guessing-aware (1/k floor) with Glicko-style rating deviation that
  grows with idle time and shrinks with answers.
- **Score:** the questions-answered-weighted mean Elo across concepts that have
  objective data, surfaced on the dashboard as a **projected MCAT band**
  (472–528) via a monotonic Elo→score map; the range is the band from the Elo
  low/high.
- **Give-up rule:** abstains until at least one concept has objective Elo data;
  a concept's questions unlock only after its flashcards have been *seen*.
- **Evidence:** `evals/performance_eval.py` — predicts held-out question
  correctness (AUC ≈0.68) beating base-rate and difficulty-only baselines; and
  `evals/paraphrase_test.py` — performance tracks the *reasoning* axis, not
  memory (it is not a copy of the memory model).

## 3. Readiness — "what would you score today, and how sure are we?"

- **Input:** the Memory and Performance scores above.
- **Score:** a coverage-gated blend that weights performance above memory
  (`0.4·memory% + 0.6·performance%`), because applying a concept is the harder,
  exam-relevant skill. Reported as a point + likely range, with `coverage` =
  fraction of concepts that have **both** channels, and a plain-language
  confidence from `sureness`.
- **Give-up rule:** abstains unless memory **and** performance both have values
  **and** joint coverage ≥ **0.3** (`MIN_JOINT_COVERAGE`). This is the honesty
  rule in action: a huge deck that skips high-weight sections will not show
  "ready."
- **Honest display:** every readiness display carries the point estimate, the
  range, the % of the exam covered, the confidence, and the reason it abstains —
  on both desktop (`qt/aqt/dashboard.py`) and mobile
  (`mobile/MeerCAT/Sources/MeerCATKit/DashboardView.swift`).

---

### Why three scores, not one

Remembering "mitochondria = powerhouse of the cell" (Memory) does not mean you
can answer a passage on cellular respiration (Performance), and neither alone
tells you your test-day score (Readiness). MeerCAT measures the two bridges —
memory→performance and performance→score — and reports the gap instead of hiding
it. The score model is graded as the *steps* of that bridge (§9): memory
calibration and performance accuracy are validated on held-out data; the
score-mapping method and its range are stated here; validating the projected
number against real students who have both study history and practice-test
scores is the remaining (bonus) step, which we do not fake.
