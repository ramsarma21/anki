"""Route AI-generated items to their destinations (SPEC redesign, tiers):

  - PASSING computable items (solver-owned key + 0-escape gauntlet) -> the app
    bank (rslib/.../mcat_questions.json), marked source="ai_solver" so the app
    badges them "AI-generated" and treats their difficulty as provisional.
  - Everything the machine cannot certify (computable items the blind-solver
    disagreed with, and ALL conceptual items) -> a REVIEW QUEUE json, marked
    needs_human_review, stored OUTSIDE the app bank.

Re-running is idempotent: prior source="ai_solver" items are dropped and
re-added, so the curated 293 are never touched.
"""

from __future__ import annotations

import json

from . import config
from .solvers import base as solver_base

BANK = config.ROOT.parent / "rslib" / "src" / "confidence" / "mcat_questions.json"
REPORTS = config.DATA / "reports"
REVIEW = REPORTS / "review_queue.json"
# Provisional structural band (from the item model); online IRT/Elo refines it.
DIFF_FALLBACK = 2


def _subject_topic(concept: str) -> tuple[str, str]:
    parts = [p for p in concept.split("::") if p]
    subject = parts[0] if parts else ""
    topic = parts[1] if len(parts) > 1 else subject
    return subject, topic


def _to_seed(item: dict, new_id: int) -> dict:
    subject, topic = _subject_topic(item.get("concept", ""))
    opts = item["options"]
    correct_index = next((i for i, o in enumerate(opts) if o.get("tag") == "KEY"), 0)
    choices = [{"text": o["text"], "misconception": "" if o.get("tag") == "KEY" else o.get("tag", "")}
               for o in opts]
    band = solver_base.SOLVER_BAND.get(item.get("solver", ""), DIFF_FALLBACK)
    return {"id": new_id, "subject": subject, "topic": topic, "subconcept": "",
            "difficulty": band, "stem": item["stem"], "choices": choices,
            "correct_index": correct_index, "skill": "S2", "source": "ai_solver"}


def _load(path):
    return json.loads(path.read_text()) if path.exists() else []


def run() -> dict:
    bank = json.loads(BANK.read_text())
    curated = [it for it in bank if it.get("source") != "ai_solver"]   # idempotent refresh
    base_id = max((it.get("id", 0) for it in curated), default=0)

    comp = _load(REPORTS / "compute_track_items.json")
    passed = [it for it in comp if it.get("verify", {}).get("passed")]
    failed = [it for it in comp if not it.get("verify", {}).get("passed")]
    conceptual = _load(REPORTS / "phase2_conceptual_items.json")

    added = [_to_seed(it, base_id + i + 1) for i, it in enumerate(passed)]
    new_bank = curated + added
    BANK.write_text(json.dumps(new_bank, ensure_ascii=False, indent=2))

    review = []
    for it in failed:
        review.append({
            "status": "needs_human_review", "source": "ai_solver_computable",
            "reason": "blind-solver disagreed with the solver key — verify the key (often a very strong distractor)",
            "concept": it.get("concept"), "stem": it.get("stem"), "options": it.get("options"),
            "verify": it.get("verify"),
        })
    for it in conceptual:
        review.append({
            "status": "needs_human_review", "source": "ai_conceptual",
            "reason": "conceptual item: correctness/uniqueness not machine-guaranteed (no deterministic solver)",
            "concept": it.get("concept"), "stem": it.get("stem"), "options": it.get("options"),
            "key_label": it.get("key_label"), "verify": it.get("verify"),
        })
    REVIEW.write_text(json.dumps(review, ensure_ascii=False, indent=2))

    from collections import Counter
    rep = {
        "curated_kept": len(curated),
        "ai_computable_added_to_bank": len(added),
        "bank_total": len(new_bank),
        "review_queue_total": len(review),
        "review_breakdown": {"failed_computable": len(failed), "conceptual": len(conceptual)},
        "ai_by_subject": dict(Counter(s["subject"] for s in added)),
        "bank_path": str(BANK),
        "review_queue_path": str(REVIEW),
    }
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
