# The Rust engine change (one-page note)

**Exam:** MCAT (472–528, four sections 118–132).

## What the change is

A new backend service, `ConfidenceService`, implemented in Rust in the core
engine (`rslib/src/confidence/`) and exposed to every client through protobuf
(`proto/anki/confidence.proto`). It adds an **objective proficiency + readiness
layer** on top of Anki's FSRS memory engine, plus a **mastery/overview query**
that powers the dashboard.

The headline capabilities (all in Rust, all called from Python and Swift):

- `ConceptOverview` — a whole-collection **mastery query**: per topic/sub-concept
  it returns card counts, review counts, FSRS memory, a two-axis proficiency Elo
  (Knowledge + Reasoning), a mastered flag, and the **three product scores**
  (memory, performance, readiness) as `ScoreEstimate`s with point + low/high
  range + coverage + sureness + an abstain reason.
- `GenerateProficiencyTest` — a weak-first, Elo/rung-matched practice test drawn
  from an embedded, vetted MCQ bank, honoring a "seen" gate and an **AI-off
  switch**.
- `RecordQuestionOutcome` / `RecordTestAttempt` / `ListTestAttempts` — objective
  outcomes update a per-concept Glicko-style Elo; test history persists in the
  synced collection config so it travels to every device.
- `GetFlashcards` / `AnswerFlashcard` — render + answer flashcards through the
  **real FSRS scheduler**, so the mobile reviewer is byte-for-byte identical to
  desktop.

The scoring math (two-Elo model, guessing-aware expected score, RD growth/decay,
ladder gating, and the three `ScoreEstimate`s with their **give-up rules**) lives
in `rslib/src/confidence/{proficiency,mod}.rs`.

## Why this belongs in Rust, not Python

1. **One engine, two apps.** Desktop (PyQt) and the iOS companion both call this
   service over the same protobuf. Putting the scoring in Rust means the number
   on the phone and the number on the desktop are computed by the *same code* and
   can never drift. A Python-only implementation would have to be re-written in
   Swift for the phone — exactly what the brief forbids.
2. **It rides the existing sync + undo + transaction machinery.** Outcomes and
   history are stored in the collection config, so Anki's sync replicates them
   for free; flashcard answers go through `Collection::answer_card`, so undo and
   crash-safety come for free.
3. **Speed on big decks.** `ConceptOverview` aggregates the whole collection; on
   50k cards it must stay interactive. Doing that in Rust over SQLite (see the
   optimization below) is far faster than round-tripping rows to Python.

## Tests

- **≥3 Rust unit tests:** 23 tests in `rslib/src/confidence/` (see
  `mod::test` and `proficiency::test`) cover concept bucketing, self-report from
  revlog, topic roll-up, the give-up/abstain behavior, the two-Elo updates,
  guessing floor, RD dynamics, the ladder, the seen-gate, and test-history
  round-tripping via config/sync.
- **A test that calls the change from Python:** `pylib/tests/test_confidence.py`
  exercises the RPCs end to end (`concept_overview`, `get_flashcards`,
  `answer_flashcard`, `record_question_outcome`, `record_test_attempt` +
  `list_test_attempts`, `reset_meercat_state`, `generate_proficiency_test`),
  asserts the give-up rule on an empty collection, proves **undo works and the
  collection stays intact** after a flashcard answer, and verifies the AI-off
  gate.

Run: `just test-rust` (Rust) and `just test-py` (Python).

## Undo + no corruption

- `AnswerFlashcard` calls the normal scheduler `answer_card`, which runs inside
  `transact(Op::AnswerCard, …)` — so it is undoable and rolls back on error. The
  Python test asserts `undo_status().undo != ""`, undoes, and confirms the revlog
  count returns to its prior value, then runs `fix_integrity()` (OK).
- Proficiency/history writes use `transact_no_undo` (they are user progress, not
  card edits) and never touch card data, the revlog, or FSRS scheduling.
- `evals/crash_test.py` hard-kills a review 20× and shows **zero** corrupted
  collections and zero lost reviews.

## Performance optimization

`ConceptOverview` previously called `get_card()` once per card (≈50k SQL
round-trips) just to read FSRS memory state. It now reads the `data` column in
the single tags query and parses `CardData` inline
(`rslib/src/confidence/mod.rs`), eliminating those round-trips. The remaining
dashboard cost on 50k cards is per-bucket revlog aggregation (documented in
`evals/README.md`); button-ack, next-card, cold start, and memory are all within
the brief's targets (`just bench`).

## Upstream files touched & merge difficulty

Almost all logic is isolated in the **new** `rslib/src/confidence/` module and a
**new** proto file, so a future upstream merge is low-risk. The edits to
original Anki files are small and localized:

| Upstream file | Change | Merge risk |
|---|---|---|
| `rslib/src/lib.rs` | `pub mod confidence;` (1 line) | trivial |
| service registration (`rslib/src/services.rs`, proto) | register `ConfidenceService` | low |
| `rslib/src/stats/today.rs`, `rslib/src/storage/revlog/mod.rs`, `studied_today.sql` | pass a "memory fold epoch" so a MeerCAT reset can zero *studied-today* without deleting revlog | low, self-contained |
| `qt/aqt/{main,reviewer,deckbrowser,overview}.py` | route the confidence dashboard/reviewer and confidence buttons | medium (UI wiring) |

New modules (`flashcards.rs`, `study_plan.rs`, the Qt `dashboard.py`,
`practice_test.py`, `study_plan.py`, the whole `mobile/` tree, `evals/`) carry no
merge risk. Because the engine change is shared, it ships to **both** the desktop
and the phone build automatically (the `ankiffi` FFI crate links the same
`anki` crate).
