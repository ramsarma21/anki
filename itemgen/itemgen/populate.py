"""Populate the hardcoded question bank (SPEC §18 bank) — expert-tagged:
- ALL 229 first-party items across the 4 levels (Easy→L1 … Expert→L4), and
- a few hundred best L5 (GPQA) items,
each tagged to its MileDown subtopic(s) by the cross-family expert tagger, with
the multi-concept seen-gate (unlock only when ALL concepts seen). Items carry a
`level`, so runtime surfaces them only when the student's rung clears the tier.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from . import config, l5_sources, tagger

LEVEL_TIER = {"Easy": "L1", "Moderate": "L2", "Difficult": "L3", "Expert": "L4"}


def _text(stem, options, key) -> str:
    kt = next((o["text"] for o in (options or []) if o.get("label") == key), "")
    return f"{stem or ''} {kt}".strip()


def populate_229():
    ex = [e for e in json.loads((config.OUT_DIR / "exemplars.json").read_text())
          if e.get("stem") and e.get("options")]
    tags = tagger.tag_many([_text(e.get("stem"), e.get("options"), e.get("correct_answer")) for e in ex],
                           cross_family=True, workers=6)
    bank, untagged = [], []
    for e, t in zip(ex, tags):
        c = t.get("concepts") or []
        if not c:
            untagged.append(e["id"])
            continue
        bank.append({
            "id": f"seed229-{e['id']}", "source": "229_expert", "verified": True,
            "level": LEVEL_TIER.get(e.get("skill_demand_label"), "L?"),
            "skill_demand_label": e.get("skill_demand_label"), "section": e.get("section"),
            "concepts": c, "unlock_concepts": c, "multi_concept": len(c) > 1,
            "cross_family": t.get("cross_family", False),
            "stem": e.get("stem"), "options": e.get("options"),
            "correct_answer": e.get("correct_answer"), "option_explanations": e.get("option_explanations"),
        })
    return bank, untagged


def populate_l5(cap: int = 300):
    src = next(s for s in l5_sources.SOURCES if s.adapter == "gpqa")
    rows = [r for r in l5_sources.load_source(src) if r.get("answer") and len(r.get("options", [])) == 4]
    rows = rows[:cap + 40]  # tag a bit more than the cap; some won't map/agree
    tags = tagger.tag_many([_text(r["question"], r["options"], r["answer"]) for r in rows],
                           cross_family=True, workers=6)
    bank = []
    for r, t in zip(rows, tags):
        c = t.get("concepts") or []
        if not c or not t.get("cross_family"):   # L5 precision: require gpt+opus agreement
            continue
        bank.append({
            "id": f"gpqa-{len(bank)}", "source": "gpqa", "verified": True, "level": "L5",
            "section": r.get("section"), "concepts": c, "unlock_concepts": c,
            "multi_concept": len(c) > 1, "cross_family": True,
            "stem": r["question"], "options": r["options"], "correct_answer": r["answer"],
            "solution": r.get("solution"),
        })
        if len(bank) >= cap:
            break
    return bank


def run():
    b229, untagged = populate_229()
    bl5 = populate_l5()
    bank = b229 + bl5
    (config.OUT_DIR / "question_bank.json").write_text(json.dumps(bank, ensure_ascii=False, indent=2))

    total_concepts = len(json.loads((config.ROOT / "reference" / "miledown" / "concepts.json").read_text()))
    covered_by_level: dict[str, set] = defaultdict(set)
    for x in bank:
        for c in x["concepts"]:
            covered_by_level[x["level"]].add(c)
    all_cov = set().union(*covered_by_level.values()) if covered_by_level else set()
    rep = {
        "total_items": len(bank), "from_229": len(b229), "from_gpqa_L5": len(bl5),
        "untagged_229": len(untagged),
        "by_level": dict(Counter(x["level"] for x in bank)),
        "229_cross_family_agree": sum(1 for x in b229 if x["cross_family"]),
        "concepts_total": total_concepts,
        "concepts_covered_any_level": len(all_cov),
        "concepts_covered_by_level": {k: len(v) for k, v in sorted(covered_by_level.items())},
        "multi_concept_items": sum(1 for x in bank if x["multi_concept"]),
    }
    (config.OUT_DIR / "question_bank_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
