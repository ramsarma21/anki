# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import anki.confidence_pb2 as confidence_pb2
from anki.confidence import (
    EASE_TO_CONFIDENCE,
    NEUTRAL_CONFIDENCE,
    confidence_to_ease,
    ease_to_confidence,
)
from tests.shared import getEmptyCol

# A hierarchical MileDown-style tag: MileDown::Subject::Topic. The sub-concept
# bucket key and the topic key coincide for a 3-level tag, which keeps the
# assertions below simple.
_TAG = "MileDown::Biochemistry::Enzymes"
_BUCKET = f"tag:{_TAG}"


def test_ease_to_confidence_uses_bucket_midpoints():
    assert ease_to_confidence(1) == 1.25
    assert ease_to_confidence(2) == 3.75
    assert ease_to_confidence(3) == 6.25
    assert ease_to_confidence(4) == 8.75
    # Unknown ease falls back to neutral.
    assert ease_to_confidence(0) == NEUTRAL_CONFIDENCE
    assert ease_to_confidence(99) == NEUTRAL_CONFIDENCE


def test_confidence_to_ease_round_trips_each_button():
    for ease in EASE_TO_CONFIDENCE:
        assert confidence_to_ease(ease_to_confidence(ease)) == ease


def test_confidence_to_ease_clamps_out_of_range():
    assert confidence_to_ease(-100.0) == 1
    assert confidence_to_ease(0.0) == 1
    assert confidence_to_ease(100.0) == 4


def test_confidence_to_ease_is_monotonic():
    eases = [confidence_to_ease(v) for v in (1, 2, 4, 6, 8, 9, 10)]
    assert eases == sorted(eases)
    assert eases[0] == 1
    assert eases[-1] == 4


# --- Rust ConfidenceService, exercised through Python (Speedrun §7a) -----------
#
# These call the new Rust engine change (the ConfidenceService RPCs) end to end
# from Python: the "1 test that calls your change from Python" deliverable, plus
# proof that the give-up rule holds, that undo still works, and that our engine
# path does not corrupt the collection.


def _add_tagged_card(col, tag=_TAG, front="q", back="a"):
    """Add a Basic note carrying `tag` and return its card id."""
    note = col.newNote()
    note["Front"] = front
    note["Back"] = back
    note.tags = [tag]
    col.addNote(note)
    return col.find_cards(f"nid:{note.id}")[0]


def test_backend_abstains_without_data():
    # The honesty / give-up rule: with no study data the engine must refuse to
    # show any of the three scores, and explain why instead of inventing one.
    col = getEmptyCol()
    try:
        ov = col._backend.concept_overview()
        assert ov.memory.has_value is False
        assert ov.performance.has_value is False
        assert ov.readiness.has_value is False
        assert ov.performance.reason
        assert ov.readiness.reason
    finally:
        col.close()


def test_concept_overview_lists_tagged_concepts():
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, front=f"q{i}")
        ov = col._backend.concept_overview()
        assert ov.total_cards == 3
        assert _BUCKET in {c.bucket for c in ov.concepts}
    finally:
        col.close()


def test_flashcard_answer_reschedules_and_is_undoable():
    # Drives the engine's mobile flashcard path (get_flashcards + answer_flashcard),
    # then proves undo works and the collection stays intact (Speedrun §7a).
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, front=f"q{i}")
        cards = col._backend.get_flashcards(
            focus_subject="Biochemistry",
            limit=5,
            weak_subtopics=[],
            review_limit=0,
            include_review=False,
        )
        assert len(cards) >= 1

        before = col.db.scalar("select count() from revlog")
        col._backend.answer_flashcard(card_id=cards[0].card_id, confidence=8)
        assert col.db.scalar("select count() from revlog") == before + 1

        # Undo goes through the real scheduler/undo queue (not a bespoke path).
        assert col.undo_status().undo != ""
        col.undo()
        assert col.db.scalar("select count() from revlog") == before

        # The engine path must never corrupt the collection.
        _, ok = col.fix_integrity()
        assert ok
    finally:
        col.close()


def test_record_question_outcome_unlocks_performance():
    # The memory -> performance bridge: an objective question outcome updates the
    # Reasoning Elo and unlocks the (previously abstaining) performance score.
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, front=f"q{i}")
        assert col._backend.concept_overview().performance.has_value is False

        outcome = col._backend.record_question_outcome(
            question_id=1,
            correct=True,
            chosen_misconception="",
            bucket=_BUCKET,
            difficulty=3,
            target_elo=1500.0,
            buckets=[_BUCKET],
            skill="S3",
            k_options=4,
        )
        assert outcome.updated_axis == "reasoning"
        assert outcome.questions_answered >= 1
        assert outcome.total_elo > 0

        perf = col._backend.concept_overview().performance
        assert perf.has_value is True
        assert perf.high >= perf.low
    finally:
        col.close()


def test_test_attempts_round_trip():
    col = getEmptyCol()
    try:
        attempt = confidence_pb2.TestAttempt(
            total=2,
            correct=1,
            outcomes=[
                confidence_pb2.TestQuestionOutcome(
                    question_id=1, bucket=_BUCKET, difficulty=2, correct=True, skill="S3"
                ),
                confidence_pb2.TestQuestionOutcome(
                    question_id=2, bucket=_BUCKET, difficulty=3, correct=False, skill="S3"
                ),
            ],
        )
        col._backend.record_test_attempt(attempt)
        attempts = col._backend.list_test_attempts()
        assert len(attempts) == 1
        assert attempts[0].total == 2
        assert attempts[0].correct == 1
        assert attempts[0].id  # backend assigns a stable id
    finally:
        col.close()


def test_reset_meercat_state_clears_progress_but_keeps_cards():
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, front=f"q{i}")
        col._backend.record_question_outcome(
            question_id=1,
            correct=True,
            chosen_misconception="",
            bucket=_BUCKET,
            difficulty=3,
            target_elo=1500.0,
            buckets=[_BUCKET],
            skill="S3",
            k_options=4,
        )
        assert col._backend.concept_overview().performance.has_value is True

        col._backend.reset_meercat_state()
        ov = col._backend.concept_overview()
        assert ov.performance.has_value is False  # progress wiped
        assert ov.total_cards == 3  # flashcards kept
    finally:
        col.close()


def test_ai_off_serves_only_curated_items_but_still_scores():
    # AI-off build: the shared engine must drop AI-generated items yet still
    # return content (so the app "runs with AI off and still gives a score").
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, tag="MileDown::Physics::Kinematics", front=f"k{i}")
        cards = col._backend.get_flashcards(
            focus_subject="Physics", limit=3, weak_subtopics=[],
            review_limit=0, include_review=False,
        )
        for c in cards:
            col._backend.answer_flashcard(card_id=c.card_id, confidence=6)

        col.set_config("meercatAiEnabled", False)
        off = col._backend.generate_proficiency_test(
            max_questions=15, focus_subject="", focus_ratio=0.0
        )
        assert all(q.source != "ai_solver" for q in off.questions)
        assert len(off.questions) >= 1  # curated/CARS content remains
    finally:
        col.close()


def test_generate_proficiency_test_gates_unstudied_concepts():
    col = getEmptyCol()
    try:
        for i in range(3):
            _add_tagged_card(col, front=f"q{i}")
        # New (unstudied) flashcard-backed concepts stay locked (the seen-gate).
        # Only CARS — which has no flashcards and is exempt — can appear until
        # the student actually studies the Biochemistry cards.
        test = col._backend.generate_proficiency_test(
            max_questions=5, focus_subject="", focus_ratio=0.0
        )
        assert all(q.subject == "CARS" for q in test.questions)
    finally:
        col.close()
