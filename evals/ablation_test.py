# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Study-feature ablation (Speedrun §8) — interleaving.

Study feature (learning science): INTERLEAVING. A session mixes the focus
subject's weakest subtopics with spaced review drawn from OTHER subjects, instead
of blocking on one subject.

Hypothesis (one sentence, stated up front): interleaving makes a study session
span multiple subjects at the same study time, which the literature links to
better discrimination/transfer on mixed-topic questions. If it made no
difference to what a session contains, the feature would be doing nothing.

We compare three builds on the SAME deck and the SAME session size (equal study
time), exactly as the brief requires:
  1. FULL      — our app, interleaving ON  (engine `include_review=True`)
  2. ABLATED   — our app, interleaving OFF (engine `include_review=False`)
  3. PLAIN     — unmodified Anki's scheduler queue (no topic awareness)

Measured mechanism (real, not simulated): the subject DIVERSITY of the session
(distinct subjects, Shannon entropy, and the fraction drawn from outside the
focus subject). This proves the feature does what it claims. NOTE: the learning
OUTCOME (does interleaving raise transfer accuracy?) needs a study with real
learners over time (a §9 step), which we do not fabricate.

    PYTHONPATH=out/pylib out/pyenv/bin/python evals/ablation_test.py
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "out/pylib"), str(REPO / "pylib")]
REPORTS = Path(__file__).resolve().parent / "reports"

from anki.collection import Collection  # noqa: E402  (import before anki.cards)
from anki.cards import FSRSMemoryState  # noqa: E402
from anki.consts import CARD_TYPE_REV, QUEUE_TYPE_REV  # noqa: E402

FOCUS = "Biochemistry"
OTHER_SUBJECTS = ["Biology", "General_Chemistry", "Organic_Chemistry", "Physics", "Psychology"]
SESSION = 20


def _build(path: Path) -> None:
    col = Collection(str(path))
    nt = col.models.by_name("Basic")
    deck = col.decks.id("MCAT")
    # Focus subject: NEW cards (what the daily plan drills first).
    for i in range(40):
        n = col.new_note(nt)
        n.fields[0] = f"BIO Q{i}"; n.fields[1] = f"A{i}"
        n.tags = [f"MileDown::{FOCUS}::Enzymes"]
        col.add_note(n, deck)
    # Other subjects: DUE review cards, so interleaving can pull them in as
    # spaced review (the cross-subject mix).
    day = col.sched.today
    for subj in OTHER_SUBJECTS:
        for i in range(20):
            n = col.new_note(nt)
            n.fields[0] = f"{subj} Q{i}"; n.fields[1] = f"A{i}"
            n.tags = [f"MileDown::{subj}::Topic"]
            col.add_note(n, deck)
            c = n.cards()[0]
            c.memory_state = FSRSMemoryState(stability=8.0, difficulty=5.0)
            c.decay = 0.5
            c.type = CARD_TYPE_REV; c.queue = QUEUE_TYPE_REV; c.due = day; c.ivl = 8
            c.reps = 1; c.last_review_time = col.sched.day_cutoff - 86400
            col.update_card(c)
    col.close()


def _subject_of(col: Collection, cid: int) -> str:
    tags = col.db.scalar(
        "select n.tags from cards c join notes n on n.id=c.nid where c.id=?", cid
    ) or ""
    for t in tags.split():
        parts = t.split("::")
        if len(parts) >= 2 and parts[0] == "MileDown":
            return parts[1]
    return "?"


def _entropy(subjects: list[str]) -> float:
    if not subjects:
        return 0.0
    counts = Counter(subjects)
    total = len(subjects)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def _summ(col: Collection, cids: list[int]) -> dict:
    subs = [_subject_of(col, c) for c in cids]
    counts = Counter(subs)
    nonfocus = sum(1 for s in subs if s != FOCUS)
    return {
        "session_size": len(cids),
        "distinct_subjects": len(counts),
        "entropy_bits": round(_entropy(subs), 3),
        "nonfocus_fraction": round(nonfocus / len(cids), 3) if cids else 0.0,
        "by_subject": dict(counts),
    }


def run() -> dict:
    REPORTS.mkdir(parents=True, exist_ok=True)
    print("=" * 72)
    print("Study-feature ablation (§8) — interleaving on/off/plain")
    print("=" * 72)
    path = Path(tempfile.mkstemp(suffix=".anki2")[1])
    _build(path)
    col = Collection(str(path))
    try:
        # 1. FULL — interleaving ON
        full = [c.card_id for c in col._backend.get_flashcards(
            focus_subject=FOCUS, limit=SESSION // 2, weak_subtopics=[],
            review_limit=SESSION // 2, include_review=True)]
        # 2. ABLATED — interleaving OFF
        ablated = [c.card_id for c in col._backend.get_flashcards(
            focus_subject=FOCUS, limit=SESSION, weak_subtopics=[],
            review_limit=0, include_review=False)]
        # 3. PLAIN — unmodified Anki scheduler queue (topic-agnostic order).
        # Select the deck so the scheduler builds its queue over these cards.
        col.decks.set_current(col.decks.id("MCAT"))
        col.reset()
        q = col.sched.get_queued_cards(fetch_limit=SESSION)
        plain = [c.card.id for c in q.cards]

        arms = {
            "full_interleaving_on": _summ(col, full),
            "ablated_interleaving_off": _summ(col, ablated),
            "plain_anki": _summ(col, plain),
        }
    finally:
        col.close()
    path.unlink(missing_ok=True)

    for name, s in arms.items():
        print(f"  {name:26s} subjects={s['distinct_subjects']} "
              f"entropy={s['entropy_bits']:.2f} nonfocus={s['nonfocus_fraction']:.2f} {s['by_subject']}")

    full_s = arms["full_interleaving_on"]
    abl_s = arms["ablated_interleaving_off"]
    # The feature demonstrably interleaves when ON and blocks when OFF.
    passed = (
        full_s["entropy_bits"] > abl_s["entropy_bits"]
        and full_s["nonfocus_fraction"] > 0.0
        and abl_s["nonfocus_fraction"] == 0.0
    )
    report = {
        "hypothesis": "Interleaving makes a session span multiple subjects at equal study time.",
        "session_size": SESSION,
        "arms": arms,
        "mechanism_confirmed": passed,
        "note": "Outcome (transfer accuracy) requires a real-learner study; not fabricated.",
    }
    (REPORTS / "ablation_report.json").write_text(json.dumps(report, indent=2))
    print()
    print(f"RESULT: {'PASS — interleaving on/off changes the session as designed' if passed else 'FAIL'}")
    print(f"Report: {REPORTS / 'ablation_report.json'}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["mechanism_confirmed"] else 1)
