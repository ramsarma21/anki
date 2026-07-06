"""Rebuild the CURATED portion of the app bank so ALL 229 exemplars are present
and correctly placed (SPEC redesign — curate, don't drop):

  - CARS (53) -> subject "CARS", one topic split into the 3 AAMC skills as
    subconcepts; the passage is folded into the stem so items are self-contained.
    (CARS Elo is fed only by these questions; the runtime treats CARS buckets as
    always-available, flashcard-free.)
  - Content items already tagged (from question_bank.json) -> their MileDown
    concept, EXCEPT any that are actually CARS (reclassified into CARS).
  - Content items the tagger dropped -> subject from the AAMC discipline code,
    topic/subconcept by reading the question (LLM), with a safe fallback.
  - GPQA L5 items -> kept as-is.

Writes the 366 curated items; run export_ai afterwards to append AI items.
"""

from __future__ import annotations

import json
from collections import Counter

from . import config, llm

OUT = config.OUT_DIR
BANK = config.ROOT.parent / "rslib" / "src" / "confidence" / "mcat_questions.json"

DISC_SUBJECT = {"OCH": "OChem", "PHY": "Physics", "GCH": "General_Chemistry",
                "BCH": "Biochemistry", "BIO": "Biology", "PSY": "Behavioral", "SOC": "Behavioral"}
CARS_SUB = {"CARS1": "Foundations of Comprehension", "CARS2": "Reasoning Within the Text",
            "CARS3": "Reasoning Beyond the Text"}
LABEL_DIFF = {"Easy": 2, "Moderate": 3, "Difficult": 4, "Expert": 5}


def _is_cars(e: dict) -> bool:
    return str(e.get("section")) == "CARS" or "CARS" in str(e.get("skill") or "")


def _passage_text(p) -> str:
    if isinstance(p, dict):
        return str(p.get("text") or "")
    return p if isinstance(p, str) else ""


def _split_concept(concept: str) -> tuple[str, str, str]:
    parts = [p for p in str(concept or "").replace("tag:", "").split("::") if p]
    if len(parts) >= 4:
        return parts[1], parts[2], parts[-1]
    if len(parts) == 3:
        return parts[1], parts[2], ""
    if len(parts) == 2:
        return parts[1], parts[1], ""
    return "", "", ""


def _choices(e: dict) -> tuple[list, int]:
    opts = e.get("options", []) or []
    key = e.get("correct_answer")
    expl = e.get("option_explanations") or {}
    ci = next((i for i, o in enumerate(opts) if o.get("label") == key), 0)
    ch = [{"text": o.get("text", ""),
           "misconception": "" if o.get("label") == key else (expl.get(o.get("label")) or "")}
          for o in opts]
    return ch, ci


def _llm_topic(e: dict, subject: str) -> tuple[str, str]:
    """Read the question and place it in a topic + subconcept within `subject`."""
    opts = " | ".join((o.get("text", "") or "")[:60] for o in e.get("options", []) or [])
    body = f"Subject: {subject}\nQuestion: {e.get('stem','')[:700]}\nOptions: {opts}"
    sysmsg = ("You classify an MCAT question into a concise TOPIC and SUBCONCEPT within the given "
              "subject, using standard MCAT terminology. Return STRICT JSON: "
              '{"topic":"...","subconcept":"..."}.')
    try:
        out = llm.openai_text_json(sysmsg, body, model="gpt-4.5") or {}
        topic = (out.get("topic") or "").strip() or subject
        return topic, (out.get("subconcept") or "").strip()
    except Exception:
        return subject, ""


def _llm_subject(e: dict) -> str:
    body = f"Question: {e.get('stem','')[:700]}"
    sysmsg = ("Which MCAT subject is this? Answer with exactly one of: OChem, Physics, "
              "General_Chemistry, Biochemistry, Biology, Behavioral. Return STRICT JSON: "
              '{"subject":"..."}.')
    try:
        out = llm.openai_text_json(sysmsg, body, model="gpt-4.5") or {}
        s = (out.get("subject") or "").strip()
        return s if s in set(DISC_SUBJECT.values()) else "Biology"
    except Exception:
        return "Biology"


def run() -> dict:
    ex = json.loads((OUT / "exemplars.json").read_text())
    qb = json.loads((OUT / "question_bank.json").read_text())
    ex_by_id = {e["id"]: e for e in ex}

    concept_by_exid: dict[str, str] = {}
    gpqa: list = []
    for q in qb:
        qid = str(q.get("id", ""))
        if qid.startswith("seed229-"):
            concept_by_exid[qid[len("seed229-"):]] = (q.get("concepts") or [None])[0]
        elif qid.startswith("gpqa"):
            gpqa.append(q)

    seeds: list = []
    nid = 0
    llm_tagged = 0

    for e in ex:
        nid += 1
        ch, ci = _choices(e)
        base = {"id": nid, "difficulty": LABEL_DIFF.get(e.get("skill_demand_label"), 3),
                "choices": ch, "correct_index": ci, "skill": e.get("skill") or "S2",
                "skill_demand": float(e.get("skill_demand_band") or 0)}
        if _is_cars(e):
            skill = e.get("skill") if e.get("skill") in CARS_SUB else "CARS1"
            stem = (_passage_text(e.get("passage")) + "\n\n" + e.get("stem", "")).strip()
            seeds.append({**base, "subject": "CARS", "topic": "Critical Analysis & Reasoning",
                          "subconcept": CARS_SUB[skill], "skill": skill, "stem": stem,
                          "source": "curated_cars"})
            continue
        concept = concept_by_exid.get(e["id"])
        if concept:
            subj, top, sub = _split_concept(concept)
        else:
            disc = (e.get("disciplines") or [None])[0]
            subj = DISC_SUBJECT.get(disc) or _llm_subject(e)
            top, sub = _llm_topic(e, subj)
            llm_tagged += 1
            print(f"  tagged {e['id']}: {subj}::{top}::{sub}", flush=True)
        seeds.append({**base, "subject": subj, "topic": top, "subconcept": sub,
                      "stem": e.get("stem", ""), "source": "curated"})

    for q in gpqa:
        nid += 1
        subj, top, sub = _split_concept((q.get("concepts") or [None])[0])
        if not subj:
            continue
        opts = q.get("options", []) or []
        key = q.get("correct_answer")
        expl = q.get("option_explanations") or {}
        ci = next((i for i, o in enumerate(opts) if o.get("label") == key), 0)
        ch = [{"text": o.get("text", ""),
               "misconception": "" if o.get("label") == key else (expl.get(o.get("label")) or "")}
              for o in opts]
        seeds.append({"id": nid, "subject": subj, "topic": top, "subconcept": sub, "difficulty": 5,
                      "stem": q.get("stem", ""), "choices": ch, "correct_index": ci,
                      "skill": "S2", "source": "curated"})

    BANK.write_text(json.dumps(seeds, ensure_ascii=False, indent=2))
    rep = {"curated_total": len(seeds),
           "cars": sum(1 for s in seeds if s.get("source") == "curated_cars"),
           "cars_by_subtopic": dict(Counter(s["subconcept"] for s in seeds if s.get("source") == "curated_cars")),
           "content_from_229": sum(1 for s in seeds if s.get("source") == "curated") - len(gpqa),
           "gpqa": len(gpqa), "llm_tagged_untagged": llm_tagged,
           "subjects": dict(Counter(s["subject"] for s in seeds))}
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
