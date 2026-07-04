"""Distill the 229 exemplars into reusable LEARNING assets.

Every signal in an exemplar is learnable, so we extract and store each one
rather than leaving it in exemplars.json:

  questions (stems)   -> style/blueprint few-shots        (stems.json)
  correct answers     -> gold keys + endorsing rationale   (traces.json)
  explanations        -> reasoning traces (why-right) AND
                         misconception bank (why-wrong)     (traces.json, misconceptions.json)
  skill-demand labels -> per (concept x skill) demand prior (concept_index.json)
  topics/codes        -> AAMC blueprint grid + coverage     (concept_index.json)
  figures + passage   -> figure knowledge WITH its context  (figures.json)

Everything is a deterministic transform of exemplars.json (no LLM, no cost);
the LLM-based KG-triple/worked-step extraction (SPEC §4.6.2/§4.6.4) consumes
these assets at build time.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from . import config

# Research-grounded taxonomy of WHERE misconceptions come from. Every distractor
# the generator authors must be tagged with one origin + a source (SPEC §8.5),
# so distractors encode real student errors, not invented wrong answers.
#   p_prim_misapplication      — diSessa knowledge-in-pieces (e.g. "closer is stronger")
#   ontological_miscategorization — Chi (treating a process/field as a substance)
#   overgeneralization         — a valid rule applied outside its domain
#   prior_knowledge_interference — earlier/native model interferes
#   surface_feature_reasoning  — keying on surface cues, not deep structure
#   terminology_confusion      — conflating similar terms/units
#   procedural_error           — a common calculation/step slip
#   factual_confusion          — a specific swapped/adjacent fact
MISCONCEPTION_ORIGINS = [
    "p_prim_misapplication",
    "ontological_miscategorization",
    "overgeneralization",
    "prior_knowledge_interference",
    "surface_feature_reasoning",
    "terminology_confusion",
    "procedural_error",
    "factual_confusion",
]

# Minimum distinct misconceptions we want per concept before the generator
# authors items there (else mine more; §8.5). 3 functional distractors is the
# research floor (Rodriguez 2005 meta-analysis; Haladyna 2002 g.18).
MISC_FLOOR = 3


def _load() -> list[dict]:
    return json.loads((config.OUT_DIR / "exemplars.json").read_text())


def _concepts(e: dict) -> list[str]:
    """Finest available AAMC concept tags for an item (CC > FC > discipline > section)."""
    return (
        e.get("content_categories")
        or e.get("foundational_concepts")
        or e.get("disciplines")
        or ([e["section"]] if e.get("section") else [])
    )


def _figs(e: dict) -> list[dict]:
    """Item + passage figures, de-duplicated by (caption, description)."""
    out, seen = [], set()
    src = list(e.get("figures") or [])
    src += list((e.get("passage") or {}).get("figures") or [])
    for f in src:
        k = (f.get("caption"), f.get("description"))
        if k not in seen and (f.get("caption") or f.get("description")):
            seen.add(k)
            out.append(f)
    return out


def build() -> dict:
    ex = _load()
    traces, misconceptions, stems, figures = [], [], [], []
    by_cc: dict[str, list] = defaultdict(list)
    by_fc: dict[str, list] = defaultdict(list)
    by_skill: dict[str, list] = defaultdict(list)
    by_section_skilldemand: dict[str, Counter] = defaultdict(Counter)

    for e in ex:
        eid = e["id"]
        concepts = _concepts(e)
        key = e.get("correct_answer")
        expl = e.get("option_explanations") or {}
        opt_text = {o.get("label"): o.get("text") for o in (e.get("options") or [])}
        passage = e.get("passage") or {}

        # 1. reasoning trace (question + key + why-right + full per-option reasoning)
        traces.append(
            {
                "id": eid,
                "section": e.get("section"),
                "skill": e.get("skill"),
                "skill_demand_label": e.get("skill_demand_label"),
                "concepts": concepts,
                "stem": e.get("stem"),
                "key": key,
                "key_text": opt_text.get(key),
                "key_reasoning": expl.get(key),
                "per_option_reasoning": expl,
                "solution": e.get("solution"),
                "passage_title": passage.get("title"),
                "has_passage": bool(passage.get("text")),
            }
        )

        # 2. misconception bank (each distractor + the expert's why-wrong)
        for lbl, text in opt_text.items():
            if lbl != key and expl.get(lbl):
                misconceptions.append(
                    {
                        "item_id": eid,
                        "section": e.get("section"),
                        "skill": e.get("skill"),
                        "concepts": concepts,
                        "stem": e.get("stem"),
                        "distractor": text,
                        "why_wrong": expl.get(lbl),
                        "key": key,
                        "key_text": opt_text.get(key),
                    }
                )

        # 3. stem style/blueprint few-shot
        stems.append(
            {
                "id": eid,
                "section": e.get("section"),
                "skill": e.get("skill"),
                "skill_demand_label": e.get("skill_demand_label"),
                "concepts": concepts,
                "stem": e.get("stem"),
                "passage_dependent": bool(passage.get("text")),
            }
        )

        # 4. figure knowledge WITH passage context
        for j, f in enumerate(_figs(e), 1):
            figures.append(
                {
                    "fig_id": f"{eid}-f{j}",
                    "item_id": eid,
                    "section": e.get("section"),
                    "skill": e.get("skill"),
                    "skill_demand_label": e.get("skill_demand_label"),
                    "concepts": concepts,
                    "caption": f.get("caption"),
                    "description": f.get("description"),
                    "passage_title": passage.get("title"),
                    "passage_context": (passage.get("text") or "")[:400] or None,
                    "referenced_by_stem": e.get("stem"),
                    "a_page": e.get("a_page"),
                }
            )

        # 5. blueprint indices + skill-demand prior
        for cc in e.get("content_categories") or []:
            by_cc[cc].append(eid)
        for fc in e.get("foundational_concepts") or []:
            by_fc[fc].append(eid)
        if e.get("skill"):
            by_skill[e["skill"]].append(eid)
        if e.get("section") and e.get("skill_demand_label"):
            by_section_skilldemand[e["section"]][e["skill_demand_label"]] += 1

    concept_index = {
        "by_content_category": {k: {"n": len(v), "items": v} for k, v in sorted(by_cc.items())},
        "by_foundational_concept": {k: {"n": len(v), "items": v} for k, v in sorted(by_fc.items())},
        "by_skill": {k: {"n": len(v), "items": v} for k, v in sorted(by_skill.items())},
        "skill_demand_by_section": {k: dict(v) for k, v in by_section_skilldemand.items()},
    }

    # Misconception SUPPLY per concept (distinct why-wrong texts) vs the floor.
    misc_by_concept: dict[str, set] = defaultdict(set)
    for m in misconceptions:
        for c in m["concepts"] or []:
            if m.get("why_wrong"):
                misc_by_concept[c].add(m["why_wrong"][:120])
    supply = {c: len(s) for c, s in sorted(misc_by_concept.items())}
    below = {c: n for c, n in supply.items() if n < MISC_FLOOR}
    misc_supply = {
        "floor": MISC_FLOOR,
        "concepts_with_misconceptions": len(supply),
        "concepts_below_floor": len(below),
        "mean_per_concept": round(sum(supply.values()) / max(1, len(supply)), 1),
        "per_concept": supply,
        "below_floor": below,
        "origin_taxonomy": MISCONCEPTION_ORIGINS,
        "note": "229-only supply; §8.5 augments per concept from scraped explanations "
                "(MedMCQA exp / MMLU-Pro CoT / catchshubham), concept-inventory catalogs "
                "(FCI/FMCE/BCI/CINS/GCA), and simulated open-response mining (Gierl 2019 LDA).",
    }

    out = config.OUT_DIR
    (out / "misconception_supply.json").write_text(json.dumps(misc_supply, ensure_ascii=False, indent=2))
    (out / "traces.json").write_text(json.dumps(traces, ensure_ascii=False, indent=2))
    (out / "misconceptions.json").write_text(json.dumps(misconceptions, ensure_ascii=False, indent=2))
    (out / "stems.json").write_text(json.dumps(stems, ensure_ascii=False, indent=2))
    (out / "figures.json").write_text(json.dumps(figures, ensure_ascii=False, indent=2))
    (out / "concept_index.json").write_text(json.dumps(concept_index, ensure_ascii=False, indent=2))

    assets = {
        "exemplars": len(ex),
        "reasoning_traces": len(traces),
        "misconceptions (distractor+why-wrong)": len(misconceptions),
        "stem few-shots": len(stems),
        "figures (with passage context)": len(figures),
        "content_categories covered": len(by_cc),
        "foundational_concepts covered": len(by_fc),
        "skills covered": dict(sorted((k, len(v)) for k, v in by_skill.items())),
    }
    report = ["# 229 knowledge-distillation report", ""]
    for k, v in assets.items():
        report.append(f"- {k}: {v}")
    report += ["", "## misconception supply (per content category, floor="
               f"{MISC_FLOOR})", ""]
    report.append(f"- concepts with >=1 misconception: {misc_supply['concepts_with_misconceptions']}")
    report.append(f"- concepts BELOW floor (need augmenting via §8.5): {misc_supply['concepts_below_floor']}")
    report.append(f"- mean distinct misconceptions/concept (229-only): {misc_supply['mean_per_concept']}")
    report += ["", "## skill-demand by section", ""]
    for sec, c in concept_index["skill_demand_by_section"].items():
        report.append(f"- {sec}: {c}")
    report += ["", "## top content categories (by item count)", ""]
    for cc, d in sorted(by_cc.items(), key=lambda kv: -len(kv[1]))[:12]:
        report.append(f"- {cc}: {d and len(d)}")
    (out / "KNOWLEDGE_REPORT.md").write_text("\n".join(report))
    print("\n".join(report))
    return assets


if __name__ == "__main__":
    build()
