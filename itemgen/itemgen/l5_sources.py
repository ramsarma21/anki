"""Beyond-MCAT "L5" sourcing: scrape + normalize OPEN, LABELED, hard-science MCQ
banks into the overprepare band (SPEC §16). CARS is excluded (no analog).

Indian competitive exams are narrow after concept-filtering, so we add larger
open banks that carry the labels we need (subject/topic + verified answer, often
+ explanation/CoT). This module is BOTH the feasibility probe and the real
loader: `probe()` loads a slice of each source, verifies the schema parses, and
writes a normalized sample; `load_source()` is the production normalizer.

Normalized record: { source, source_id, subject, section, question,
  options:[{label,text}], answer:"A..J", solution|None, has_image,
  topic?, src_difficulty? }
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass
from typing import Callable, Iterator

from . import config

_LETTERS = list("ABCDEFGHIJ")  # MMLU-Pro has up to 10 options


@dataclass
class Source:
    hf_id: str
    split: str
    adapter: str
    has_solution: bool
    text_based: bool
    tier: str            # "L5" (user-facing overprepare) | "grounding" (agent training only)
    stream: bool = False  # stream big/image datasets instead of full download
    note: str = ""
    config_name: str | None = None


SOURCES: list[Source] = [
    # ---- primary L5 (large, labeled, open) ----
    Source("TIGER-Lab/MMLU-Pro", "test", "mmlu_pro", has_solution=True, text_based=True,
           tier="L5", stream=True, note="MIT; 12k, 10-opt, category=Biology/Chemistry/Physics/Psychology/Health; cot_content"),
    Source("openlifescienceai/medmcqa", "train", "medmcqa", has_solution=True, text_based=True,
           tier="L5", stream=True, note="194k AIIMS/NEET-PG; subject_name+topic_name+exp; harder-than-MCAT bio/med"),
    Source("GBaker/MedQA-USMLE-4-options", "train", "medqa", has_solution=False, text_based=True,
           tier="L5", stream=True, note="11.4k USMLE 4-option; clinical bio/biochem"),
    # ---- Indian competitive exams ----
    Source("sweatSmile/neet-biology-qa", "train", "neet_bio", has_solution=False, text_based=True,
           tier="L5", note="793 NEET Biology MCQs, clean"),
    Source("catchshubham/neet-dataset", "train", "catchshubham", has_solution=True, text_based=True,
           tier="L5", note="5.6k NEET PYQ; metadata subject/chapter/answer/difficulty + worked solution; OPTIONS NOISY"),
    Source("Nalandadata/NalandaJEENEETBench", "train_sample", "nalanda", has_solution=True, text_based=True,
           tier="L5", note="GATED (needs HF_TOKEN + accepted terms); 500+785 with solutions"),
    Source("Reja1/jee-neet-benchmark", "test", "image_meta", has_solution=False, text_based=False,
           tier="L5", stream=True, note="860 real-paper IMAGES + metadata; vision-OCR path"),
    # GPQA — grad-level (Physics/Chem/Bio); overprepare items + human-accuracy anchors (§11.3). Gated (token).
    Source("Idavidrein/gpqa", "train", "gpqa", has_solution=True, text_based=True,
           tier="L5", config_name="gpqa_main",
           note="448 grad-science Q + Explanation + Expert/Non-Expert accuracy anchors"),
    # ---- grounding only (easier; agent expertise, not user-facing L5) ----
    Source("allenai/ai2_arc", "test", "arc", has_solution=False, text_based=True,
           tier="grounding", config_name="ARC-Challenge", note="grade-school science; agent grounding"),
    Source("allenai/openbookqa", "test", "openbookqa", has_solution=False, text_based=True,
           tier="grounding", config_name="main", note="elementary science + facts; agent grounding"),
]

# source subject/category -> MeerCAT section (for routing; CARS never sourced here)
SECTION_OF = {
    "biology": "Bio/Biochem", "botany": "Bio/Biochem", "zoology": "Bio/Biochem",
    "biochemistry": "Bio/Biochem", "microbiology": "Bio/Biochem", "physiology": "Bio/Biochem",
    "pathology": "Bio/Biochem", "pharmacology": "Bio/Biochem", "anatomy": "Bio/Biochem",
    "health": "Bio/Biochem", "medicine": "Bio/Biochem",
    "chemistry": "Chem/Phys", "physics": "Chem/Phys",
    "psychology": "Psych/Soc", "sociology": "Psych/Soc",
}


def _section(subject: str | None) -> str | None:
    return SECTION_OF.get((subject or "").strip().lower())


def _opts(texts: list) -> list[dict]:
    return [{"label": _LETTERS[i], "text": t} for i, t in enumerate(texts) if t is not None]


def _norm_answer(a, options: list[dict]) -> str | None:
    if a is None:
        return None
    a = str(a).strip()
    labels = [o["label"] for o in options]
    if a.upper() in labels:
        return a.upper()
    if a.isdigit() and 0 <= int(a) < len(options):   # 0-based index (medmcqa cop)
        return options[int(a)]["label"]
    if a.isdigit() and 1 <= int(a) <= len(options):  # 1-based
        return options[int(a) - 1]["label"]
    for o in options:
        if o["text"] and a.lower() == str(o["text"]).strip().lower():
            return o["label"]
    return None


# --- adapters ---------------------------------------------------------------

def _a_mmlu_pro(r: dict) -> dict:
    opts = _opts(list(r.get("options") or []))
    return {"subject": r.get("category"), "section": _section(r.get("category")),
            "question": r.get("question"), "options": opts,
            "answer": _norm_answer(r.get("answer"), opts), "solution": r.get("cot_content"),
            "has_image": False, "topic": r.get("src")}


def _a_medmcqa(r: dict) -> dict:
    if (r.get("choice_type") or "single") != "single":
        return {"_skip": True}
    opts = _opts([r.get("opa"), r.get("opb"), r.get("opc"), r.get("opd")])
    return {"subject": r.get("subject_name"), "section": _section(r.get("subject_name")),
            "question": r.get("question"), "options": opts,
            "answer": _norm_answer(r.get("cop"), opts), "solution": r.get("exp"),
            "has_image": False, "topic": r.get("topic_name")}


def _a_medqa(r: dict) -> dict:
    o = r.get("options") or {}
    opts = [{"label": k, "text": o[k]} for k in _LETTERS if k in o]
    return {"subject": "Medicine", "section": "Bio/Biochem",
            "question": r.get("question"), "options": opts,
            "answer": _norm_answer(r.get("answer_idx") or r.get("answer"), opts),
            "solution": None, "has_image": False, "topic": r.get("meta_info")}


def _a_neet_bio(r: dict) -> dict:
    opts = _opts(list(r.get("choices") or []))
    return {"subject": "Biology", "section": "Bio/Biochem", "question": r.get("question"),
            "options": opts, "answer": _norm_answer(r.get("answer"), opts),
            "solution": None, "has_image": False}


_HEADER_RE = re.compile(r"^\s*\[[^\]]*\]\s*", re.S)
_OPT_RE = re.compile(r"\(\s*([A-D])\s*\)\s*(.*?)(?=\(\s*[A-D]\s*\)|$)", re.S)


def _parse_mcq_content(content: str) -> tuple[str, list[dict]]:
    body = _HEADER_RE.sub("", content or "")
    m = re.search(r"\(\s*A\s*\)", body)
    cut = m.start() if m else len(body)
    stem = body[:cut].strip()
    opts = [{"label": lbl, "text": re.sub(r"\s+", " ", t).strip().strip("$").strip()}
            for lbl, t in _OPT_RE.findall(body[cut:])]
    return stem, opts


def _a_catchshubham(r: dict) -> dict:
    meta = r.get("metadata") or {}
    user = sol = ""
    for m in r.get("messages") or []:
        if m.get("role") == "user":
            user = m.get("content") or ""
        elif m.get("role") == "assistant":
            sol = m.get("content") or ""
    stem, opts = _parse_mcq_content(user)
    ans = _norm_answer(meta.get("correct_answer"), opts) or (meta.get("correct_answer") or "").upper()[:1] or None
    return {"subject": meta.get("subject"), "section": _section(meta.get("subject")),
            "question": stem, "options": opts, "answer": ans, "solution": sol or None,
            "has_image": False, "topic": str(meta.get("chapter")), "src_difficulty": meta.get("difficulty")}


def _a_nalanda(r: dict) -> dict:
    opts = _opts([r.get("option_a"), r.get("option_b"), r.get("option_c"), r.get("option_d")])
    return {"subject": r.get("subject"), "section": _section(r.get("subject")),
            "question": r.get("question"), "options": opts,
            "answer": _norm_answer(r.get("correct_answer"), opts), "solution": r.get("solution"),
            "has_image": False}


def _a_image_meta(r: dict) -> dict:
    ca = r.get("correct_answer")
    try:
        ca = json.loads(ca)[0] if ca else None
    except Exception:
        pass
    return {"subject": r.get("subject"), "section": _section(r.get("subject")),
            "question": None, "options": [], "answer": ca, "has_image": True,
            "solution": None, "file_name": r.get("file_name"), "question_type": r.get("question_type")}


def _a_arc(r: dict) -> dict:
    ch = r.get("choices") or {}
    opts = [{"label": lab, "text": txt} for lab, txt in zip(ch.get("label", []), ch.get("text", []))]
    return {"subject": "Science", "section": None, "question": r.get("question"),
            "options": opts, "answer": _norm_answer(r.get("answerKey"), opts),
            "solution": None, "has_image": False}


def _a_openbookqa(r: dict) -> dict:
    ch = r.get("choices") or {}
    opts = [{"label": lab, "text": txt} for lab, txt in zip(ch.get("label", []), ch.get("text", []))]
    return {"subject": "Science", "section": None, "question": r.get("question_stem"),
            "options": opts, "answer": _norm_answer(r.get("answerKey"), opts),
            "solution": r.get("fact1"), "has_image": False}


def _a_gpqa(r: dict) -> dict:
    dom = (r.get("High-level domain") or "").strip()
    correct = (r.get("Correct Answer") or "").strip()
    texts = [correct] + [(r.get(f"Incorrect Answer {i}") or "").strip() for i in (1, 2, 3)]
    texts = [t for t in texts if t]
    order = list(range(len(texts)))
    random.Random(int(hashlib.md5((r.get("Question") or "").encode()).hexdigest(), 16)).shuffle(order)
    opts = [{"label": _LETTERS[i], "text": texts[order[i]]} for i in range(len(order))]
    ans = next((o["label"] for o in opts if o["text"] == correct), None)
    return {"subject": dom, "section": _section(dom), "question": r.get("Question"),
            "options": opts, "answer": ans, "solution": r.get("Explanation"),
            "has_image": False, "topic": r.get("Subdomain"),
            "expert_accuracy": r.get("Expert Validator Accuracy"),
            "nonexpert_accuracy": r.get("Non-Expert Validator Accuracy"),
            "writer_difficulty": r.get("Writer's Difficulty Estimate")}


ADAPTERS: dict[str, Callable[[dict], dict]] = {
    "mmlu_pro": _a_mmlu_pro, "medmcqa": _a_medmcqa, "medqa": _a_medqa,
    "neet_bio": _a_neet_bio, "catchshubham": _a_catchshubham, "nalanda": _a_nalanda,
    "image_meta": _a_image_meta, "arc": _a_arc, "openbookqa": _a_openbookqa, "gpqa": _a_gpqa,
}


def build_gpqa_anchors() -> dict:
    """Extract per-item human-accuracy anchors from GPQA (§11.3 calibration)."""
    src = next(s for s in SOURCES if s.adapter == "gpqa")
    rows = list(load_source(src))
    anchors = [{"section": r.get("section"), "subject": r.get("subject"), "topic": r.get("topic"),
                "expert_accuracy": r.get("expert_accuracy"),
                "nonexpert_accuracy": r.get("nonexpert_accuracy"),
                "writer_difficulty": r.get("writer_difficulty")}
               for r in rows if r.get("expert_accuracy") is not None]
    out = config.DATA / "l5"
    out.mkdir(parents=True, exist_ok=True)
    (out / "gpqa_anchors.json").write_text(json.dumps(anchors, ensure_ascii=False, indent=2))
    from collections import Counter
    rep = {"anchors": len(anchors), "by_section": dict(Counter(a["section"] for a in anchors))}
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


def load_source(src: Source, limit: int | None = None) -> Iterator[dict]:
    import itertools

    from datasets import load_dataset

    adapt = ADAPTERS[src.adapter]
    if src.stream or not src.text_based:
        ds = load_dataset(src.hf_id, name=src.config_name, split=src.split, streaming=True)
        rows = enumerate(itertools.islice(ds, limit) if limit else ds)
    else:
        ds = load_dataset(src.hf_id, name=src.config_name, split=src.split)
        if limit:
            ds = ds.select(range(min(limit, len(ds))))
        rows = enumerate(ds)
    for i, r in rows:
        rec = adapt(r)
        if rec.get("_skip"):
            continue
        rec["source"] = src.hf_id
        rec["source_id"] = f"{src.hf_id.split('/')[-1]}:{src.split}:{i}"
        rec["tier"] = src.tier
        yield rec


def mine(limit_per_source: int = 1500) -> dict:
    """Mine MCAT-mapped L5 text sources into concept-keyed reasoning traces +
    distractor (misconception) candidates (SPEC §8.5 source #2). Stores to
    data/l5/ and reports per-concept supply."""
    from collections import Counter

    traces, distractors = [], []
    for src in SOURCES:
        if src.tier != "L5" or not src.text_based:
            continue
        try:
            recs = list(load_source(src, limit=limit_per_source))
        except Exception:
            continue
        for r in recs:
            sec = r.get("section")
            if not sec:  # keep only rows that map to an MCAT section
                continue
            concept = " | ".join(x for x in [sec, r.get("subject"), (r.get("topic") or None)] if x)
            key = r.get("answer")
            if r.get("solution"):
                traces.append({"source": r["source"], "concept": concept, "section": sec,
                               "subject": r.get("subject"), "topic": r.get("topic"),
                               "stem": r.get("question"), "key": key, "solution": r.get("solution")})
            for o in r.get("options") or []:
                if o.get("label") != key and o.get("text"):
                    distractors.append({"source": r["source"], "concept": concept, "section": sec,
                                        "subject": r.get("subject"), "topic": r.get("topic"),
                                        "stem": r.get("question"), "distractor": o["text"], "key": key})

    out = config.DATA / "l5"
    out.mkdir(parents=True, exist_ok=True)
    (out / "mined_traces.json").write_text(json.dumps(traces, ensure_ascii=False, indent=2))
    (out / "mined_distractors.json").write_text(json.dumps(distractors, ensure_ascii=False, indent=2))
    concepts = Counter(d["concept"] for d in distractors)
    rep = {
        "reasoning_traces": len(traces),
        "distractor_candidates": len(distractors),
        "distinct_concepts": len(concepts),
        "by_section_distractors": dict(Counter(d["section"] for d in distractors)),
        "by_section_traces": dict(Counter(t["section"] for t in traces)),
        "top_concepts": concepts.most_common(8),
    }
    (out / "mined_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


def build_concept_map(threshold: float = 0.80) -> dict:
    """Map mined L5 (subject|topic) strings -> the 182 MileDown leaf concepts by
    bge cosine (SPEC §16.3 gate, CANDIDATE step). STRICT threshold 0.80: L5 is
    past-MCAT/supplementary, so precision >> volume — only tight matches route to
    a concept (spot-check: 0.70-0.75 mis-maps e.g. Photosynthesis->Chromosomes;
    0.80+ is clean, e.g. Waves->Waves). Off-scope topics drop. This gates only L5
    BANK routing; the index + misconception mining keep the broader Tier-A set, so
    strictness here doesn't reduce grounding. LLM blueprint gate (§6.2) confirms."""
    from sentence_transformers import SentenceTransformer, util

    concepts = json.loads((config.ROOT / "reference" / "miledown" / "concepts.json").read_text())
    c_texts = [f"{c['subject']} {c['topic']}: {', '.join(c.get('sample_terms', [])[:6])}" for c in concepts]

    l5_topics: dict[str, dict] = {}
    for fn in ("mined_distractors.json", "mined_traces.json"):
        p = config.DATA / "l5" / fn
        if not p.exists():
            continue
        for d in json.loads(p.read_text()):
            key = f"{d.get('subject')} | {d.get('topic') or ''}".strip()
            l5_topics.setdefault(key, {"subject": d.get("subject"), "topic": d.get("topic"),
                                       "section": d.get("section"), "n": 0})["n"] += 1

    st = SentenceTransformer("BAAI/bge-large-en-v1.5")
    c_emb = st.encode(c_texts, normalize_embeddings=True, show_progress_bar=False)
    keys = list(l5_topics)
    t_emb = st.encode(keys, normalize_embeddings=True, show_progress_bar=False)
    sims = util.cos_sim(t_emb, c_emb)

    mapping, unmapped = {}, []
    for i, key in enumerate(keys):
        j = int(sims[i].argmax())
        score = float(sims[i][j])
        if score >= threshold:
            mapping[key] = {**l5_topics[key], "concept": concepts[j]["concept"],
                            "mapped_subject": concepts[j]["subject"], "cosine": round(score, 3)}
        else:
            unmapped.append({"l5_topic": key, **l5_topics[key], "best": concepts[j]["concept"], "cosine": round(score, 3)})

    out = config.DATA / "l5"
    (out / "concept_map.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2))
    (out / "concept_map_unmapped.json").write_text(json.dumps(unmapped, ensure_ascii=False, indent=2))
    mapped_items = sum(m["n"] for m in mapping.values())
    total_items = sum(t["n"] for t in l5_topics.values())
    rep = {"l5_topic_strings": len(keys), "mapped": len(mapping), "unmapped": len(unmapped),
           "items_mapped": mapped_items, "items_total": total_items,
           "item_coverage": round(mapped_items / max(1, total_items), 3), "threshold": threshold}
    (out / "concept_map_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


def probe(limit: int = 6) -> None:
    from collections import Counter

    out_dir = config.DATA / "l5"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {}
    for src in SOURCES:
        entry: dict = {"hf_id": src.hf_id, "split": src.split, "tier": src.tier, "note": src.note}
        try:
            recs = list(load_source(src, limit=limit))
            entry.update(ok=True, n=len(recs),
                         answers=sum(1 for r in recs if r.get("answer")),
                         with_opts=sum(1 for r in recs if r.get("options")),
                         sections=dict(Counter(r.get("section") for r in recs)),
                         sample=recs[:1])
            print(f"OK  [{src.tier:9}] {src.hf_id} -> {len(recs)} recs; "
                  f"answers {entry['answers']}/{len(recs)}; sections {entry['sections']}")
        except Exception as e:  # noqa: BLE001
            entry.update(ok=False, error=f"{type(e).__name__}: {e}")
            print(f"ERR [{src.tier:9}] {src.hf_id} -> {entry['error'][:90]}")
        report[f"{src.hf_id}:{src.split}"] = entry
    (out_dir / "probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print(f"\nwrote {out_dir/'probe.json'}")


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["mine"]:
        mine()
    elif sys.argv[1:2] == ["map"]:
        build_concept_map()
    elif sys.argv[1:2] == ["gpqa"]:
        build_gpqa_anchors()
    else:
        probe()
