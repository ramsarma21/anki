"""Baseline first-test bank — the pre-proficiency test taken before any Elo
exists. Hardcodes the expert-verified 229 **Easy** items (first of the 4
skill-demand levels), each mapped to a MileDown concept, with the seen-gate:
- single-concept item unlocks once its concept has been seen in flashcards;
- multi-concept item unlocks only once ALL its constituent concepts are seen
  (user directive).
Also reports how many of the 182 MileDown concepts have NO Easy 229 question.
"""

from __future__ import annotations

import json

from . import config

THRESHOLD = 0.50       # min cosine to assign a 229 item to a concept
MULTI_THRESHOLD = 0.68  # 2nd concept this strong (+ different topic) ⇒ multi-concept


def _item_text(e: dict) -> str:
    key = e.get("correct_answer")
    kt = next((o["text"] for o in (e.get("options") or []) if o.get("label") == key), "")
    return f"{e.get('stem', '')} {kt}".strip()


def run() -> dict:
    from sentence_transformers import SentenceTransformer, util

    exemplars = json.loads((config.OUT_DIR / "exemplars.json").read_text())
    easy = [e for e in exemplars if e.get("skill_demand_label") == "Easy" and e.get("stem") and e.get("options")]
    concepts = json.loads((config.ROOT / "reference" / "miledown" / "concepts.json").read_text())

    st = SentenceTransformer("BAAI/bge-large-en-v1.5")
    c_emb = st.encode([f"{c['subject']} {c['topic']}: {', '.join(c.get('sample_terms', [])[:6])}"
                       for c in concepts], normalize_embeddings=True, show_progress_bar=False)
    i_emb = st.encode([_item_text(e) for e in easy], normalize_embeddings=True, show_progress_bar=False)
    sims = util.cos_sim(i_emb, c_emb)

    bank, covered, unmapped, multi = [], set(), [], 0
    for i, e in enumerate(easy):
        top = sorted(range(len(concepts)), key=lambda j: -float(sims[i][j]))[:2]
        best = float(sims[i][top[0]])
        if best < THRESHOLD:
            unmapped.append({"id": e["id"], "stem": (e.get("stem") or "")[:70], "best": round(best, 3)})
            continue
        unlock = [concepts[top[0]]["concept"]]
        second = float(sims[i][top[1]])
        is_multi = second >= MULTI_THRESHOLD and concepts[top[1]]["topic"] != concepts[top[0]]["topic"]
        if is_multi:
            unlock.append(concepts[top[1]]["concept"])
            multi += 1
        covered.update(unlock)
        bank.append({
            "id": e["id"], "section": e.get("section"), "skill_demand_label": "Easy",
            "stem": e.get("stem"), "options": e.get("options"), "correct_answer": e.get("correct_answer"),
            "option_explanations": e.get("option_explanations"),
            "concept_primary": concepts[top[0]]["concept"], "unlock_concepts": unlock,
            "multi_concept": is_multi, "cosine": round(best, 3),
        })

    out = config.OUT_DIR
    (out / "baseline_test_bank.json").write_text(json.dumps(bank, ensure_ascii=False, indent=2))
    total = len(concepts)
    gap = total - len(covered)
    rep = {
        "easy_229_items": len(easy),
        "mapped_into_baseline": len(bank),
        "unmapped_low_confidence": len(unmapped),
        "multi_concept_items": multi,
        "miledown_concepts_total": total,
        "concepts_covered_by_a_baseline_question": len(covered),
        "concepts_NOT_represented": gap,
        "coverage_pct": round(len(covered) / total, 3),
        "note": "uncovered concepts get no baseline question — their initial Elo is memory-only "
                "until AI-generated items arrive; multi-concept items gated on ALL concepts seen.",
    }
    (out / "baseline_report.json").write_text(json.dumps(
        {**rep, "unmapped_sample": unmapped[:8]}, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
