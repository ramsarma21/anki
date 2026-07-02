# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Confidence-scale conversions for the False Confidence Fix (Step 1 MVP).

Anki's reviewer records a qualitative 1-4 ease (Again/Hard/Good/Easy). The
behavioral-confidence layer works on a numeric 1-10 scale. These helpers convert
between the two:

  * ease -> confidence: map each button to its bucket midpoint so a self-report
    (or historical rating) becomes a number -- Again 1.25, Hard 3.75, Good 6.25,
    Easy 8.75;
  * confidence -> ease (FSRS grade): quantize a 1-10 rating back to the nearest
    button, so a 1-10 self-report can still drive normal FSRS scheduling.

Scheduling itself is unchanged; this is only the qualitative<->numeric boundary.
"""

from __future__ import annotations

# Again / Hard / Good / Easy -> 1-10 bucket midpoints.
EASE_TO_CONFIDENCE: dict[int, float] = {1: 1.25, 2: 3.75, 3: 6.25, 4: 8.75}

# Neutral fallback on the 1-10 scale.
NEUTRAL_CONFIDENCE = 5.5


def ease_to_confidence(ease: int) -> float:
    """Convert a 1-4 ease button to its 1-10 confidence midpoint."""
    return EASE_TO_CONFIDENCE.get(ease, NEUTRAL_CONFIDENCE)


def confidence_to_ease(confidence: float) -> int:
    """Quantize a 1-10 confidence rating to the nearest FSRS grade (1-4).

    Used when a 1-10 self-report drives scheduling: FSRS still receives one of
    its four grades -- the button whose midpoint is closest to the rating.
    """
    clamped = min(10.0, max(1.0, confidence))
    return min(
        EASE_TO_CONFIDENCE,
        key=lambda ease: abs(EASE_TO_CONFIDENCE[ease] - clamped),
    )
