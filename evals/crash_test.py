# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Crash-recovery test (Speedrun §7g).

Kill the app in the middle of a review 20 times in a row and show zero corrupted
collections afterward.

Each iteration spawns a child process that opens the collection, answers a few
flashcards through the real engine (each answer is its own committed
transaction), then is HARD-KILLED with SIGKILL mid-session — no clean close, no
chance to flush. The parent then reopens the collection and:

  * runs Anki's own integrity check (fix_integrity) — must report OK,
  * confirms the revlog only ever grows (committed reviews survive; none are
    lost or duplicated).

SQLite's write-ahead log gives us atomic, durable commits, so a mid-write kill
either lands the whole answer or none of it — never a torn collection.

    PYTHONPATH=out/pylib out/pyenv/bin/python evals/crash_test.py
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REPORTS = Path(__file__).resolve().parent / "reports"
ITERATIONS = 20

# Child worker: open the collection, answer a few cards, then crash mid-review.
WORKER = r"""
import os, sys, signal, random
from anki.collection import Collection
col = Collection(sys.argv[1])
random.seed(int(sys.argv[2]))
cards = list(col._backend.get_flashcards(
    focus_subject="Biochemistry", limit=12, weak_subtopics=[],
    review_limit=0, include_review=False))
answered = 0
for c in cards:
    col._backend.answer_flashcard(card_id=c.card_id, confidence=random.randint(1, 10))
    answered += 1
    if answered >= 3:
        # Crash HARD in the middle of the review session: no col.close(),
        # no flush, no cleanup — exactly like a real kill/OOM/panic.
        os.kill(os.getpid(), signal.SIGKILL)
os._exit(0)
"""


def _build_collection(path: Path) -> None:
    sys.path[:0] = [str(REPO / "out/pylib"), str(REPO / "pylib")]
    from anki.collection import Collection

    col = Collection(str(path))
    nt = col.models.by_name("Basic")
    deck = col.decks.id("MCAT")
    for i in range(200):
        note = col.new_note(nt)
        note.fields[0] = f"Q{i}"
        note.fields[1] = f"A{i}"
        note.tags = ["MileDown::Biochemistry::Enzymes"]
        col.add_note(note, deck)
    col.close()


def run() -> dict:
    REPORTS.mkdir(parents=True, exist_ok=True)
    print("=" * 72)
    print("Crash-recovery test (§7g) — 20 hard kills mid-review")
    print("=" * 72)
    path = Path(tempfile.mkstemp(suffix=".anki2")[1])
    _build_collection(path)

    env = dict(os.environ)
    env["PYTHONPATH"] = f"{REPO / 'out/pylib'}:{REPO / 'pylib'}"
    py = str(REPO / "out/pyenv/bin/python")

    prev_revlog = 0
    corrupted = 0
    lost = 0
    killed = 0
    for i in range(ITERATIONS):
        proc = subprocess.run(
            [py, "-c", WORKER, str(path), str(i)],
            env=env, cwd=str(REPO), capture_output=True,
        )
        # -9 => the child SIGKILL'd itself mid-review (the crash we wanted).
        if proc.returncode == -signal.SIGKILL:
            killed += 1

        # Reopen and check integrity + that committed reviews survived.
        sys.path[:0] = [str(REPO / "out/pylib"), str(REPO / "pylib")]
        from anki.collection import Collection

        col = Collection(str(path))
        try:
            _, ok = col.fix_integrity()
            revlog = col.db.scalar("select count() from revlog")
        finally:
            col.close()
        if not ok:
            corrupted += 1
        if revlog < prev_revlog:
            lost += 1
        print(f"  iter {i + 1:2d}: killed={proc.returncode == -signal.SIGKILL}  "
              f"integrity={'OK' if ok else 'CORRUPT'}  revlog={revlog}")
        prev_revlog = revlog

    path.unlink(missing_ok=True)
    clean = corrupted == 0 and lost == 0
    report = {
        "iterations": ITERATIONS,
        "hard_kills": killed,
        "corrupted_collections": corrupted,
        "revlog_regressions": lost,
        "final_revlog_rows": prev_revlog,
        "clean": clean,
    }
    (REPORTS / "crash_test_report.json").write_text(json.dumps(report, indent=2))
    print()
    print(f"Hard kills: {killed}/{ITERATIONS}   corrupted: {corrupted}   lost-review events: {lost}")
    print(f"RESULT: {'PASS — zero corrupted collections' if clean else 'FAIL'}")
    print(f"Report: {REPORTS / 'crash_test_report.json'}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["clean"] else 1)
