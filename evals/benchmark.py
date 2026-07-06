# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""One-command speed benchmark (Speedrun §7h / §10).

Loads a shared 50,000-card deck and prints p50 / p95 / worst-case for each core
action, against the brief's targets. Run it with the built engine:

    just bench                 # 50k cards (uses the real Rust backend)
    just bench 5000            # smaller/faster run
    # or directly:
    PYTHONPATH=out/pylib out/pyenv/bin/python evals/benchmark.py --cards 50000

The fixture is built once and cached (keyed by card count), so re-runs are fast.
Cards carry hierarchical MileDown-style tags across many concepts so the
dashboard aggregation does real work; a subset carries FSRS memory state + a
revlog so the memory path is exercised.
"""

from __future__ import annotations

import argparse
import gc
import os
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

from anki.collection import Collection  # noqa: E402  (import before anki.cards)
from anki.cards import FSRSMemoryState
from anki.consts import CARD_TYPE_REV, QUEUE_TYPE_REV

REPORTS = Path(__file__).resolve().parent / "reports"

SUBJECTS = [
    "Biochemistry", "Biology", "General_Chemistry", "Organic_Chemistry",
    "Physics", "Psychology", "Sociology", "Biostatistics",
]
TOPICS = ["T{}".format(i) for i in range(1, 9)]
SUBCONCEPTS = ["S{}".format(i) for i in range(1, 5)]

# Targets from the brief (ms), for the p95 column.
TARGETS_MS = {
    "button_ack": 50,
    "next_card": 100,
    "dashboard_first_load": 1000,
    "dashboard_refresh": 500,
}


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _rss_mb() -> float:
    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux reports kilobytes.
    return kb / (1024 * 1024) if sys.platform == "darwin" else kb / 1024


def _build_fixture(path: Path, n_cards: int) -> None:
    print(f"Building {n_cards:,}-card fixture (one-time; cached at {path.name}) ...", flush=True)
    if path.exists():
        path.unlink()
    col = Collection(str(path))
    t0 = time.perf_counter()
    nt = col.models.by_name("Basic")
    deck_id = col.decks.id("MCAT")
    with_memory_every = 12  # ~8% of cards get FSRS memory state + a revlog row
    cids_with_mem = []
    counter = 0
    for i in range(n_cards):
        subj = SUBJECTS[i % len(SUBJECTS)]
        topic = TOPICS[(i // len(SUBJECTS)) % len(TOPICS)]
        sub = SUBCONCEPTS[(i // (len(SUBJECTS) * len(TOPICS))) % len(SUBCONCEPTS)]
        note = col.new_note(nt)
        note.fields[0] = f"Q{i}"
        note.fields[1] = f"A{i}"
        note.tags = [f"MileDown::{subj}::{topic}::{sub}"]
        col.add_note(note, deck_id)
        if i % with_memory_every == 0:
            cids_with_mem.append(note.cards()[0].id)
        if i and i % 10000 == 0:
            print(f"  {i:,} cards ...", flush=True)
    # Give a subset synthetic FSRS memory state + a revlog row (fast path: no
    # per-card FSRS fitting) so the memory aggregation has real work to do.
    day_cutoff = int(col.sched.day_cutoff)
    for j, cid in enumerate(cids_with_mem):
        card = col.get_card(cid)
        card.memory_state = FSRSMemoryState(stability=5.0 + (j % 40), difficulty=5.0)
        card.decay = 0.5
        card.type = CARD_TYPE_REV
        card.queue = QUEUE_TYPE_REV
        card.due = col.sched.today
        card.ivl = 5
        card.reps = 1
        card.last_review_time = day_cutoff - 86400
        col.update_card(card)
        col.db.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (day_cutoff - 86400) * 1000 + j, cid, 0, 3, 5, 0, 2500, 0, 1,
        )
    col.close()  # close persists automatically
    print(f"  built in {time.perf_counter()-t0:.1f}s ({len(cids_with_mem):,} with memory state)")


def _measure(label: str, fn, iters: int) -> dict:
    samples = []
    for _ in range(iters):
        t = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t) * 1000.0)
    return {
        "p50": round(_pct(samples, 0.50), 2),
        "p95": round(_pct(samples, 0.95), 2),
        "worst": round(max(samples), 2),
        "n": iters,
    }


def run(n_cards: int, iters: int) -> dict:
    REPORTS.mkdir(parents=True, exist_ok=True)
    fixture = REPORTS / f".bench_fixture_{n_cards}.anki2"
    if not fixture.exists():
        _build_fixture(fixture, n_cards)

    # Work on a copy so the cached fixture stays pristine across runs.
    work = Path(tempfile.mkstemp(suffix=".anki2")[1])
    shutil.copy(fixture, work)

    print(f"\nBenchmarking on {n_cards:,} cards ({iters} iters each) ...\n")
    results: dict[str, dict] = {}

    # Cold start: time to open the collection.
    gc.collect()
    t = time.perf_counter()
    col = Collection(str(work))
    cold_ms = (time.perf_counter() - t) * 1000.0
    results["cold_start"] = {"ms": round(cold_ms, 2)}

    # Dashboard first load (cold aggregation) vs refresh (warm).
    t = time.perf_counter()
    col._backend.concept_overview()
    results["dashboard_first_load"] = {"p50": None, "p95": round((time.perf_counter() - t) * 1000, 2), "worst": None, "n": 1}
    results["dashboard_refresh"] = _measure("dashboard_refresh", lambda: col._backend.concept_overview(), iters)

    # Next card: fetch + render one flashcard.
    def next_card():
        col._backend.get_flashcards(
            focus_subject="Biochemistry", limit=1, weak_subtopics=[], review_limit=0, include_review=False
        )
    results["next_card"] = _measure("next_card", next_card, iters)

    # Button ack: answer a due flashcard (applies FSRS scheduling + revlog).
    cards = list(
        col._backend.get_flashcards(
            focus_subject="Biochemistry", limit=iters + 5, weak_subtopics=[], review_limit=0, include_review=False
        )
    )
    if cards:
        idx = {"i": 0}

        def button_ack():
            c = cards[idx["i"] % len(cards)]
            idx["i"] += 1
            col._backend.answer_flashcard(card_id=c.card_id, confidence=8)
        results["button_ack"] = _measure("button_ack", button_ack, min(iters, len(cards)))
    else:
        results["button_ack"] = {"note": "no due cards to answer"}

    # Generate a practice test (adaptive selection over the bank).
    results["generate_test"] = _measure(
        "generate_test",
        lambda: col._backend.generate_proficiency_test(max_questions=10, focus_subject="", focus_ratio=0.0),
        max(3, iters // 5),
    )

    results["memory_rss_mb"] = round(_rss_mb(), 1)
    col.close()
    work.unlink(missing_ok=True)

    # --- report ---
    print(f"{'action':24s} {'p50':>8} {'p95':>8} {'worst':>8}   target(p95)")
    print("-" * 70)
    for key in ("button_ack", "next_card", "dashboard_first_load", "dashboard_refresh", "generate_test"):
        r = results.get(key, {})
        p50 = f"{r.get('p50')}" if r.get("p50") is not None else "-"
        p95 = f"{r.get('p95')}" if r.get("p95") is not None else "-"
        worst = f"{r.get('worst')}" if r.get("worst") is not None else "-"
        tgt = TARGETS_MS.get(key)
        flag = ""
        if tgt and r.get("p95") is not None:
            flag = "  OK" if r["p95"] <= tgt else "  OVER"
        tstr = f"<= {tgt} ms{flag}" if tgt else ""
        print(f"{key:24s} {p50:>8} {p95:>8} {worst:>8}   {tstr}")
    print("-" * 70)
    print(f"cold_start: {results['cold_start']['ms']} ms    peak RSS: {results['memory_rss_mb']} MB    cards: {n_cards:,}")

    report = {"n_cards": n_cards, "iters": iters, "targets_ms": TARGETS_MS, "results": results}
    (REPORTS / "benchmark_report.json").write_text(__import__("json").dumps(report, indent=2))
    print(f"\nReport: {REPORTS / 'benchmark_report.json'}")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cards", type=int, default=50000)
    ap.add_argument("--iters", type=int, default=30)
    args = ap.parse_args()
    run(args.cards, args.iters)


if __name__ == "__main__":
    main()
