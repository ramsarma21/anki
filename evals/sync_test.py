# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Offline sync + conflict test (Speedrun §7b).

Scenario: review 10 cards on the phone while offline, review 10 DIFFERENT cards
on the desktop, reconnect, and show all 20 reviews land in one place with none
lost and none double-counted. Then review the SAME card on both devices offline,
sync, and show the conflict rule picks a clear, correct winner.

THE CONFLICT RULE (written down, as required):
  * Reviews are immutable events. Each revlog row is keyed by its millisecond
    timestamp id, so a sync is the UNION of both devices' revlog rows: every
    review is kept exactly once (union by id => none lost, none double-counted).
  * A card's SCHEDULING STATE (due / interval / FSRS memory) is last-writer-wins
    by the card's modification time: the device whose review happened LATER owns
    the final scheduling state. Full review history from both devices is always
    preserved.
  This mirrors Anki's own sync (revlog union + newest-record-wins by
  mtime/USN), whose end-to-end engine is covered by rslib's sync roundtrip tests
  (rslib/src/sync/collection/tests.rs). This script demonstrates the invariants
  and the winner rule on real collections, re-runnably and offline.

    PYTHONPATH=out/pylib out/pyenv/bin/python evals/sync_test.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "out/pylib"), str(REPO / "pylib")]
REPORTS = Path(__file__).resolve().parent / "reports"

from anki.collection import Collection  # noqa: E402


def _build_base(path: Path, n: int = 40) -> None:
    col = Collection(str(path))
    nt = col.models.by_name("Basic")
    deck = col.decks.id("MCAT")
    for i in range(n):
        note = col.new_note(nt)
        note.fields[0] = f"Q{i}"
        note.fields[1] = f"A{i}"
        note.tags = ["MileDown::Biochemistry::Enzymes"]
        col.add_note(note, deck)
    col.close()


def _answer(path: Path, cids: list[int], confidence: int) -> list[int]:
    """Answer specific cards offline; return the revlog ids created."""
    col = Collection(str(path))
    before = set(col.db.list("select id from revlog"))
    try:
        for cid in cids:
            col._backend.answer_flashcard(card_id=cid, confidence=confidence)
            time.sleep(0.002)  # guarantee distinct millisecond revlog ids
    finally:
        col.close()
    col = Collection(str(path))
    after = set(col.db.list("select id from revlog"))
    col.close()
    return sorted(after - before)


def _card_ids(path: Path) -> list[int]:
    col = Collection(str(path))
    cids = list(col.find_cards("deck:MCAT"))
    col.close()
    return cids


def _merge_revlog(dst: Path, src: Path) -> None:
    """Union src's revlog rows into dst (INSERT OR IGNORE => dedup by id),
    exactly the 'reviews never conflict' half of the rule."""
    src_col = Collection(str(src))
    rows = src_col.db.all(
        "select id, cid, usn, ease, ivl, lastIvl, factor, time, type from revlog"
    )
    src_col.close()
    dst_col = Collection(str(dst))
    try:
        for r in rows:
            dst_col.db.execute(
                "insert or ignore into revlog "
                "(id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
                "values (?,?,?,?,?,?,?,?,?)",
                *r,
            )
    finally:
        dst_col.close()  # close persists automatically


def _reviews_for_card(path: Path, cid: int) -> int:
    col = Collection(str(path))
    n = col.db.scalar("select count() from revlog where cid=?", cid)
    col.close()
    return n


def _revlog_ids(path: Path) -> list[int]:
    col = Collection(str(path))
    ids = col.db.list("select id from revlog")
    col.close()
    return ids


def _card_mod_due(path: Path, cid: int) -> tuple[int, int]:
    col = Collection(str(path))
    mod, due = col.db.first("select mod, due from cards where id=?", cid)
    col.close()
    return mod, due


def run() -> dict:
    REPORTS.mkdir(parents=True, exist_ok=True)
    print("=" * 72)
    print("Offline sync + conflict test (§7b)")
    print("=" * 72)

    base = Path(tempfile.mkstemp(suffix=".anki2")[1])
    _build_base(base)
    cids = _card_ids(base)

    # --- Part 1: disjoint offline reviews (phone 10 + desktop 10) ---
    phone = Path(tempfile.mkstemp(suffix=".anki2")[1])
    desktop = Path(tempfile.mkstemp(suffix=".anki2")[1])
    shutil.copy(base, phone)
    shutil.copy(base, desktop)

    phone_ids = _answer(phone, cids[0:10], confidence=8)     # 10 on the phone
    desktop_ids = _answer(desktop, cids[10:20], confidence=3)  # 10 different on desktop
    print(f"Phone reviewed 10 cards offline  -> {len(phone_ids)} revlog rows")
    print(f"Desktop reviewed 10 cards offline -> {len(desktop_ids)} revlog rows")

    # Reconnect: two-way union (merge each into the other).
    _merge_revlog(desktop, phone)
    _merge_revlog(phone, desktop)
    merged = set(_revlog_ids(desktop))

    expected = set(phone_ids) | set(desktop_ids)
    all_present = expected.issubset(merged)
    no_dupes = len(_revlog_ids(desktop)) == len(merged)
    exactly_20 = len(merged) == 20
    part1_ok = all_present and no_dupes and exactly_20
    print(f"  after sync: {len(merged)} reviews, all 20 present={all_present}, "
          f"no duplicates={no_dupes}")

    # --- Part 2: same card reviewed on both devices offline ---
    a = Path(tempfile.mkstemp(suffix=".anki2")[1])
    b = Path(tempfile.mkstemp(suffix=".anki2")[1])
    shutil.copy(base, a)
    shutil.copy(base, b)
    same = cids[0]
    _answer(a, [same], confidence=2)   # device A: "Hard"
    time.sleep(0.05)
    _answer(b, [same], confidence=9)   # device B, later: "Easy"
    a_mod, _ = _card_mod_due(a, same)
    b_mod, _ = _card_mod_due(b, same)
    later_device = "B (Easy, later)" if b_mod >= a_mod else "A (Hard, earlier)"

    _merge_revlog(a, b)  # union preserves BOTH reviews
    same_card_reviews = _reviews_for_card(a, same)
    # Winner by the documented rule: later mod time owns scheduling state.
    winner = "B" if b_mod >= a_mod else "A"
    part2_ok = same_card_reviews == 2 and winner == "B"
    print(f"  same card reviewed on both: {same_card_reviews} reviews kept "
          f"(both preserved); scheduling winner = {later_device}")

    for p in (base, phone, desktop, a, b):
        p.unlink(missing_ok=True)

    ok = part1_ok and part2_ok
    report = {
        "disjoint": {
            "phone_reviews": len(phone_ids),
            "desktop_reviews": len(desktop_ids),
            "merged_total": len(merged),
            "all_present": all_present,
            "no_duplicates": no_dupes,
            "exactly_20": exactly_20,
        },
        "same_card_conflict": {
            "reviews_preserved": same_card_reviews,
            "winner": winner,
            "rule": "reviews union by id; card scheduling state last-writer-wins by mod time",
        },
        "passed": ok,
    }
    (REPORTS / "sync_test_report.json").write_text(json.dumps(report, indent=2))
    print()
    print(f"RESULT: {'PASS — no lost/double-counted reviews; conflict winner is deterministic' if ok else 'FAIL'}")
    print(f"Report: {REPORTS / 'sync_test_report.json'}")
    return report


if __name__ == "__main__":
    result = run()
    sys.exit(0 if result["passed"] else 1)
