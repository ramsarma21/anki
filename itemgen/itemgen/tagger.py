"""Expert concept tagger (SPEC §6.2/§13) — the ONTOLOGY BACKBONE.

The MileDown subtopics define the Elo buckets, which drive question population, so
tagging an item to the right subtopic must be precise. Two-stage:
  1. RECALL   — bge retrieves the top-k candidate subtopics for the item.
  2. PRECISION — an expert LLM, shown each candidate WITH its real knowledge
     elements, picks which the item GENUINELY tests (constrained to the candidates).
Cross-family (gpt-5.5 + opus-4.8) agreement = confidence; disagreement is flagged.
Validated against the 229's own AAMC section + cross-family agreement rate.
"""

from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache

from . import config, llm

TAG_SYS = (
    "You are an MCAT curriculum expert. Given a QUESTION and a numbered list of CANDIDATE "
    "subtopics (each with example facts drawn from that subtopic), identify which candidate "
    "subtopic(s) the question GENUINELY tests — the specific knowledge required to answer it. "
    "Usually exactly 1; return 2 ONLY if the question truly requires two distinct subtopics. "
    "Return STRICT JSON {\"concepts\": [candidate numbers], \"why\": \"...\"}. Return "
    "{\"concepts\": []} if none of the candidates genuinely fit."
)


@lru_cache(maxsize=1)
def _profiles() -> list[dict]:
    concepts = json.loads((config.ROOT / "reference" / "miledown" / "concepts.json").read_text())
    kes: dict[str, list] = defaultdict(list)
    p = config.ROOT / "reference" / "miledown" / "knowledge_elements.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            k = json.loads(line)
            kes[k["concept"]].append(k["statement"])
    profs = []
    for c in concepts:
        facts = kes.get(c["concept"]) or c.get("sample_terms", [])
        profs.append({"concept": c["concept"], "subject": c["subject"], "topic": c["topic"],
                      "facts": facts[:4]})
    return profs


@lru_cache(maxsize=1)
def _index():
    from sentence_transformers import SentenceTransformer
    st = SentenceTransformer("BAAI/bge-large-en-v1.5")
    profs = _profiles()
    emb = st.encode([f"{p['subject']} {p['topic']}: {' '.join(p['facts'])}" for p in profs],
                    normalize_embeddings=True, show_progress_bar=False)
    return st, emb


def _candidates_batch(texts: list[str], k: int = 8) -> list[list[int]]:
    """Batched, SINGLE-THREADED embedding (torch/ST encode is not thread-safe —
    concurrent encode segfaults). Do all embedding here, then thread only LLM calls."""
    from sentence_transformers import util
    st, emb = _index()
    q = st.encode(texts, normalize_embeddings=True, show_progress_bar=False, batch_size=64)
    sims = util.cos_sim(q, emb)
    n_concepts = sims.shape[1]
    return [sorted(range(n_concepts), key=lambda j: -float(sims[i][j]))[:k] for i in range(len(texts))]


def _prompt(item_text: str, cand: list[int]) -> str:
    profs = _profiles()
    lines = [f"{n}. {profs[j]['concept']} — facts: {'; '.join(profs[j]['facts'][:3])}"
             for n, j in enumerate(cand, 1)]
    return f"QUESTION:\n{item_text[:1200]}\n\nCANDIDATES:\n" + "\n".join(lines)


def _pick(out: dict, cand: list[int]) -> list[str]:
    profs = _profiles()
    nums = out.get("concepts", []) if isinstance(out, dict) else []
    picked = []
    for n in nums:
        if isinstance(n, int) and 1 <= n <= len(cand):
            picked.append(profs[cand[n - 1]]["concept"])
    return picked[:2]


def _tag_with_cand(item_text: str, cand: list[int], cross_family: bool) -> dict:
    """LLM-only (thread-safe): pick from precomputed candidates. No embedding here."""
    try:
        user = _prompt(item_text, cand)
        g = _pick(llm.openai_text_json(TAG_SYS, user, model="gpt-5.5"), cand)
        if not cross_family:
            return {"concepts": g, "gpt": g}
        o = _pick(llm.anthropic_json(TAG_SYS, user), cand)
        agreed = [c for c in g if c in o]
        return {"concepts": agreed or g, "gpt": g, "opus": o, "agreed": agreed,
                "cross_family": bool(agreed)}
    except Exception as e:  # noqa: BLE001
        return {"concepts": [], "error": str(e)[:120]}


def tag_one(item_text: str, cross_family: bool = True) -> dict:
    return _tag_with_cand(item_text, _candidates_batch([item_text])[0], cross_family)


def tag_many(texts: list[str], cross_family: bool = True, workers: int = 6) -> list[dict]:
    cands = _candidates_batch(texts)   # all embedding up front, single-threaded
    res: list[dict | None] = [None] * len(texts)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_tag_with_cand, texts[i], cands[i], cross_family): i for i in range(len(texts))}
        done = 0
        for f in as_completed(futs):
            res[futs[f]] = f.result()
            done += 1
            if done % 25 == 0:
                print(f"  tagged {done}/{len(texts)}", flush=True)
    return res  # type: ignore


def concept_subject(concept: str) -> str:
    parts = concept.split("::")
    return parts[1] if len(parts) > 1 else ""


if __name__ == "__main__":
    import sys
    for t in (sys.argv[1:] or ["A buffer resists pH change; compute the pH of a 0.2 M acetic acid / 0.1 M acetate solution."]):
        print(t[:60], "->", tag_one(t))
