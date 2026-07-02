# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from anki.confidence import (
    EASE_TO_CONFIDENCE,
    NEUTRAL_CONFIDENCE,
    confidence_to_ease,
    ease_to_confidence,
)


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
