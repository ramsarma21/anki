"""Export the tagged question_bank.json into the app's embedded bank
(rslib/src/confidence/mcat_questions.json) in the SeedQuestion schema.

Mapping (matches proficiency.rs::split_hierarchy / seed_matches_bucket):
  concept "MileDown::Subject::Topic::Leaf" -> subject/topic/subconcept
  level L1..L5 -> difficulty 1..5 (derives skill_demand via the band)
  options -> choices[{text, misconception}]  (per-option explanation on distractors)
  correct_answer -> correct_index
  skill -> from the source exemplar (S1 memory / else reasoning); gpqa => S2
  multi-concept -> concepts[] = ["tag:<concept>"] unlock keys (all-seen gate)
"""

from __future__ import annotations

import json

from . import config

LEVEL_DIFF = {"L1": 1, "L2": 2, "L3": 3, "L4": 4, "L5": 5}
BANK_PATH = config.ROOT.parent / "rslib" / "src" / "confidence" / "mcat_questions.json"


def _split(concept: str) -> tuple[str, str, str]:
    parts = [p for p in concept.replace("tag:", "").split("::") if p]
    if len(parts) >= 4:
        return parts[1], parts[2], parts[-1]      # Deck::Subject::Topic::..::Leaf
    if len(parts) == 3:
        return parts[1], parts[2], ""             # Deck::Subject::Topic (match on topic)
    if len(parts) == 2:
        return parts[1], parts[1], ""
    return "", "", ""


def run() -> dict:
    bank = json.loads((config.OUT_DIR / "question_bank.json").read_text())
    exemplars = {e["id"]: e for e in json.loads((config.OUT_DIR / "exemplars.json").read_text())}

    out = []
    for i, item in enumerate(bank, start=1):
        primary = (item.get("concepts") or [None])[0]
        if not primary:
            continue
        subject, topic, subconcept = _split(primary)
        if not subject:
            continue
        opts = item.get("options") or []
        key = item.get("correct_answer")
        expl = item.get("option_explanations") or {}
        try:
            correct_index = next(j for j, o in enumerate(opts) if o.get("label") == key)
        except StopIteration:
            continue
        choices = [{
            "text": o.get("text", ""),
            "misconception": "" if o.get("label") == key else (expl.get(o.get("label")) or ""),
        } for o in opts]

        # skill: from the source exemplar (seed229-e001 -> e001); gpqa => reasoning
        skill = "S2"
        src_id = item.get("id", "")
        if src_id.startswith("seed229-"):
            skill = exemplars.get(src_id[len("seed229-"):], {}).get("skill") or "S2"
            if skill.startswith("CARS"):
                skill = "S2"

        seed = {
            "id": i,
            "subject": subject,
            "topic": topic,
            "subconcept": subconcept,
            "difficulty": LEVEL_DIFF.get(item.get("level"), 2),
            "stem": item.get("stem", ""),
            "choices": choices,
            "correct_index": correct_index,
            "skill": skill,
        }
        if item.get("multi_concept"):
            seed["concepts"] = ["tag:" + c for c in item.get("unlock_concepts", [])]
        out.append(seed)

    BANK_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    from collections import Counter
    rep = {"written": len(out), "path": str(BANK_PATH),
           "by_difficulty": dict(sorted(Counter(s["difficulty"] for s in out).items())),
           "by_skill": dict(Counter(s["skill"] for s in out)),
           "multi_concept": sum(1 for s in out if s.get("concepts")),
           "distinct_topics": len({(s["subject"], s["topic"]) for s in out})}
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
