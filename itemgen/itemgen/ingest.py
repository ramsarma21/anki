"""Assemble the vision-extracted pages into structured, verified exemplars.

The source PDF has two halves: a *question section* (one item per page, whose
question numbers restart every test, `correct_answer=null`) and an *answer-key
section* (~210 pages) where each page is a self-contained record: restated
stem, options, correct answer, per-option explanations, the source's own
skill-demand label, AAMC content/skill codes, and the passage inline.

Because the answer pages are complete on their own, we treat them as the
PRIMARY records and never rely on the question section's colliding numbers.
The question section is used only to (a) recover a missing stem/options via
option-signature match and (b) attach a verbatim provenance number.

AAMC codes are parsed into: skill (SIRS1..4 -> S1..S4; CARS CMP/RWT/RBT ->
CARS1..3), section (from discipline codes), content categories (CC*),
foundational concepts (FC*), and disciplines.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter

from . import config

# --- code maps ---------------------------------------------------------------

# SIRS = Scientific Inquiry & Reasoning Skills (science sections).
# S1 is recall/knowledge (routes to Knowledge-Elo); S2..S4 are reasoning.
SIRS_MAP = {"SIRS1": "S1", "SIRS2": "S2", "SIRS3": "S3", "SIRS4": "S4"}

# CARS skills: Comprehension, Reasoning Within the Text, Reasoning Beyond it.
# All reasoning (route to Reasoning-Elo).
CARS_SKILL_MAP = {"CMP": "CARS1", "RWT": "CARS2", "RBT": "CARS3"}

# Discipline code -> MeerCAT section.
DISCIPLINE_SECTION = {
    "PSY": "Psych/Soc", "SOC": "Psych/Soc",
    "BIO": "Bio/Biochem", "BCH": "Bio/Biochem",
    "GCH": "Chem/Phys", "OCH": "Chem/Phys", "PHY": "Chem/Phys",
    "CHM": "Chem/Phys", "CHEM": "Chem/Phys",
    # CARS content categories (humanities + social sciences).
    "HUM": "CARS", "SSC": "CARS", "LIT": "CARS", "HIS": "CARS", "PHI": "CARS",
    "GOV": "CARS", "EDU": "CARS", "THE": "CARS", "AHS": "CARS", "RGN": "CARS",
    "ETH": "CARS", "ECO": "CARS", "CUL": "CARS", "ART": "CARS", "MUS": "CARS",
    "POL": "CARS", "ANT": "CARS", "GEO": "CARS", "LAW": "CARS",
}

# The source's own 4-level skill-demand label -> an informational band on the
# 1000-3000 reasoning scale. NOT used as a difficulty anchor (per design: the
# 230 are generator exemplars, not calibration anchors); kept for reference.
SKILL_DEMAND_BAND = {"Easy": 1500, "Moderate": 1850, "Difficult": 2200, "Expert": 2550}


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def _load_raw() -> list[dict]:
    out = []
    for p in sorted(config.RAW_DIR.glob("page_*.json")):
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            pass
    return out


def _load_multi() -> dict[int, dict]:
    """Pages re-extracted as ordered 1-2 item lists (data/exemplars/raw_multi/)."""
    out: dict[int, dict] = {}
    mdir = config.RAW_DIR.parent / "raw_multi"
    for p in sorted(mdir.glob("page_*.json")):
        try:
            d = json.loads(p.read_text())
            if d.get("items"):
                out[int(d["_page"])] = d
        except Exception:
            pass
    return out


def _answer_records() -> list[dict]:
    """Answer records in page order. Multi-question pages expand into one record
    per item (shared passage attached); all other answer pages pass through."""
    raw = {d["_page"]: d for d in _load_raw() if isinstance(d.get("_page"), int)}
    multi = _load_multi()
    recs: list[dict] = []
    for pg in sorted(raw):
        if pg in multi:
            m = multi[pg]
            for it in m["items"]:
                recs.append(
                    {
                        **it,
                        "_page": pg,
                        "passage_title": m.get("passage_title"),
                        "passage_questions_range": m.get("passage_questions_range"),
                        "passage_text": m.get("passage_text"),
                        "figures": it.get("figures") or m.get("figures"),
                    }
                )
        elif _is_answer_page(raw[pg]):
            recs.append(raw[pg])
    return recs


def _is_question_page(d: dict) -> bool:
    return bool(d.get("question_number")) and bool(d.get("options")) and not d.get("correct_answer")


def _is_answer_page(d: dict) -> bool:
    return bool(d.get("correct_answer")) and bool(d.get("option_explanations") or d.get("solution"))


def _opt_sig(d: dict) -> tuple:
    return tuple(sorted(_norm(o.get("text")) for o in (d.get("options") or []) if o.get("text")))


def _parse_codes(codes: list[str] | None):
    """-> (skill, skill_code, section, content_categories, foundational, disciplines, other)."""
    codes = codes or []
    skill = skill_code = section = None
    ccs, fcs, disciplines, other = [], [], [], []
    for c in codes:
        cu = c.upper().replace(" ", "")
        cu = cu.replace("SKILL:", "")  # e.g. "SKILL:RBT" -> "RBT"
        if cu in SIRS_MAP:
            skill, skill_code = SIRS_MAP[cu], cu
        elif cu in CARS_SKILL_MAP:
            skill, skill_code = CARS_SKILL_MAP[cu], cu
        elif cu.startswith("CC"):
            ccs.append(cu)
        elif cu.startswith("FC"):
            fcs.append(cu)
        elif cu in DISCIPLINE_SECTION:
            disciplines.append(cu)
            if section is None:
                section = DISCIPLINE_SECTION[cu]
        else:
            other.append(cu)
    return skill, skill_code, section, ccs, fcs, disciplines, other


def _passage_obj(d: dict | None):
    if not d or not d.get("passage_text"):
        return None
    return {
        "range": d.get("passage_questions_range"),
        "title": d.get("passage_title"),
        "text": d.get("passage_text"),
        "figures": d.get("figures"),
    }


def assemble() -> list[dict]:
    pages = _load_raw()
    q_pages = [d for d in pages if _is_question_page(d)]
    ans_pages = _answer_records()

    # Index question-section pages by their option signature (for stem recovery
    # + verbatim provenance). First occurrence wins.
    qindex: dict[tuple, dict] = {}
    for d in q_pages:
        sig = _opt_sig(d)
        if sig and sig not in qindex:
            qindex[sig] = d

    exemplars: list[dict] = []
    seen: set[str] = set()
    dropped: list[int] = []

    for idx, d in enumerate(ans_pages):
        opts = d.get("options") or []
        stem = d.get("stem")
        sig = _opt_sig(d)
        qp = qindex.get(sig)

        # Recover a missing stem/options from the matching question page.
        if not stem and qp:
            stem = qp.get("stem")
        if not opts and qp:
            opts = qp.get("options") or []
            sig = _opt_sig({"options": opts})
            qp = qindex.get(sig, qp)

        if not opts:  # degenerate (continuation of a prior explanation) -> drop
            dropped.append(d.get("_page"))
            continue

        dkey = _norm(stem) or f"__page{d.get('_page')}"
        if dkey in seen:  # dedup identical restatements
            continue
        seen.add(dkey)

        skill, skill_code, section, ccs, fcs, disciplines, other = _parse_codes(
            d.get("content_skills")
        )
        passage = _passage_obj(d) or _passage_obj(qp)
        diff = d.get("difficulty")

        exemplars.append(
            {
                "id": f"e{len(exemplars) + 1:03d}",
                "source_question_number": (qp or {}).get("question_number"),
                "stem": stem,
                "options": opts,
                "correct_answer": d.get("correct_answer"),
                "option_explanations": d.get("option_explanations"),
                "solution": d.get("solution"),
                "skill_demand_label": diff,  # source's own Easy/Moderate/Difficult/Expert
                "skill_demand_band": SKILL_DEMAND_BAND.get(diff),  # informational, not an anchor
                "skill": skill,
                "skill_code": skill_code,
                "section": section,
                "content_categories": ccs,
                "foundational_concepts": fcs,
                "disciplines": disciplines,
                "other_codes": other,
                "content_skills_raw": d.get("content_skills"),
                "passage": passage,
                "figures": d.get("figures"),
                "n_options": len(opts),
                "a_page": d.get("_page"),
                "q_page": (qp or {}).get("_page"),
            }
        )

    config.OUT_DIR.mkdir(parents=True, exist_ok=True)
    (config.OUT_DIR / "exemplars.json").write_text(
        json.dumps(exemplars, ensure_ascii=False, indent=2)
    )
    report = _report(exemplars, dropped, pages, q_pages, ans_pages)
    (config.OUT_DIR / "INGEST_REPORT.md").write_text(report)
    print(report)
    return exemplars


def _report(ex, dropped, pages, q_pages, ans_pages) -> str:
    total = len(ex)

    def frac(pred):
        return f"{sum(1 for e in ex if pred(e))}/{total}"

    def dist(key):
        c = Counter(e.get(key) for e in ex)
        return ", ".join(f"{k or '(none)'}: {v}" for k, v in c.most_common())

    def dist_flat(key):
        c = Counter(x for e in ex for x in (e.get(key) or []))
        return ", ".join(f"{k}: {v}" for k, v in c.most_common())

    key_ok = sum(1 for e in ex if (e["correct_answer"] or "").upper() in {"A", "B", "C", "D", "E"})
    lines = [
        "# 230-item ingestion report (answer-key-primary assembly)",
        "",
        f"- pages extracted: {len(pages)} (errors: {sum(1 for d in pages if d.get('_error'))})",
        f"- question-section pages: {len(q_pages)}; answer records (after multi-page expansion): {len(ans_pages)}",
        f"- **exemplars assembled: {total}** (dropped continuation pages: {dropped})",
        "",
        "## Field coverage",
        f"- valid A-E key: {key_ok}/{total}",
        f"- per-option explanations: {frac(lambda e: e['option_explanations'])}",
        f"- stem present: {frac(lambda e: e['stem'])}",
        f"- >=3 options: {frac(lambda e: e['n_options'] >= 3)}",
        f"- skill-demand label: {frac(lambda e: e['skill_demand_label'])}",
        f"- SIRS/CARS skill: {frac(lambda e: e['skill'])}",
        f"- section resolved: {frac(lambda e: e['section'])}",
        f"- content categories (CC*): {frac(lambda e: e['content_categories'])}",
        f"- foundational concepts (FC*): {frac(lambda e: e['foundational_concepts'])}",
        f"- passage-based: {frac(lambda e: e['passage'])}",
        f"- has figure(s): {frac(lambda e: e['figures'])}",
        f"- verbatim question-page provenance: {frac(lambda e: e['q_page'])}",
        "",
        "## Distributions",
        f"- skill-demand label: {dist('skill_demand_label')}",
        f"- skill (SIRS/CARS): {dist('skill')}",
        f"- section: {dist('section')}",
        f"- n_options: {dist('n_options')}",
        f"- disciplines: {dist_flat('disciplines')}",
        "",
        "## Spot-check (first 3 exemplars)",
        "",
    ]
    for e in ex[:3]:
        lines.append(
            f"### {e['id']} [{e.get('skill_demand_label')}, skill={e.get('skill')}, "
            f"section={e.get('section')}, codes={e.get('content_skills_raw')}]"
        )
        lines.append(f"- stem: {e['stem']}")
        for o in e.get("options") or []:
            mark = " (KEY)" if o.get("label") == e.get("correct_answer") else ""
            lines.append(f"  - {o.get('label')}. {o.get('text')}{mark}")
        expl = e.get("option_explanations") or {}
        if expl:
            lines.append(f"  - explanation[{e.get('correct_answer')}]: {expl.get(e.get('correct_answer'), '')}")
        if e.get("passage"):
            lines.append(f"  - passage: {e['passage'].get('title')} ({(e['passage'].get('text') or '')[:100]}...)")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    if sys.argv[1:2] == ["assemble"] or not sys.argv[1:]:
        assemble()
    else:
        print("usage: python -m itemgen.ingest assemble")


if __name__ == "__main__":
    main()
