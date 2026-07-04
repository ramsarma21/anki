"""Phase-2 conceptual vertical slice (SPEC §15) — the HARD track: no solver, so
correctness = **quoted-span entailment** against retrieved authoritative text +
**uniqueness** (no distractor is also supported) + **cross-family blind-solve**.

Contrast with the computable slice (pipeline.py): there the solver owns the key.
Here the LLM proposes a key + a verbatim support quote, and verification must
prove (a) the quote is really in the corpus, (b) it entails the key, (c) no
distractor is entailed by the corpus, (d) opus independently reaches the key.
"""

from __future__ import annotations

import json
from functools import lru_cache

from rapidfuzz import fuzz

from . import config, index, llm

GEN_MODEL = "gpt-5.5-pro"

CONCEPTS = [
    ("operant conditioning and reinforcement schedules", "Psych/Soc"),
    ("classical conditioning: acquisition and extinction", "Psych/Soc"),
    ("competitive vs noncompetitive enzyme inhibition", "Bio/Biochem"),
    ("the fluid mosaic model of the cell membrane", "Bio/Biochem"),
    ("sociological theories of deviance", "Psych/Soc"),
    ("glycolysis: net ATP yield and regulation", "Bio/Biochem"),
]

GEN_SYS = (
    "You are an expert MCAT item writer for the {section} section. Using ONLY the grounding "
    "below, write ONE multiple-choice question testing the concept. The correct answer MUST be "
    "directly supported by a specific sentence in the grounding. The 3 distractors must be "
    "plausible but NOT a defensible answer to THIS question (common student misconceptions). "
    "The stem must be SELF-CONTAINED: do NOT mention 'the grounding', 'the passage', or 'the "
    "text' — write it as a standalone exam question. Return STRICT JSON: "
    "{\"stem\":\"...\",\"options\":[{\"label\":\"A\",\"text\":\"...\"},...4],"
    "\"key_label\":\"A|B|C|D\",\"key_support\":\"a VERBATIM sentence from the grounding that "
    "supports the key\"}."
)

BLIND_SYS = ("You are taking the MCAT. Choose the single best option. Return STRICT JSON: "
             "{\"answer\":\"A|B|C|D\"}.")

# §9.7 adversarial uniqueness: evidence-required second-answer critic (NOT "is it true").
UNIQ_SYS = (
    "You are a strict MCAT item reviewer. Given a question, its options, and the intended "
    "correct answer, decide whether ANY OTHER option is ALSO a defensible correct answer to "
    "THIS specific question (not merely a true statement in general). Argue the strongest case "
    "for a second answer before concluding. Return STRICT JSON: "
    "{\"second_defensible\":\"none\"|\"A\"|\"B\"|\"C\"|\"D\",\"why\":\"...\"}."
)


@lru_cache(maxsize=1)
def _nli():
    from transformers import pipeline
    return pipeline("text-classification",
                    model="MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli", top_k=None)


def entails(premise: str, hypothesis: str) -> bool:
    r = _nli()({"text": premise[:1500], "text_pair": hypothesis[:400]})
    top = max(r, key=lambda d: d["score"]) if isinstance(r, list) else r
    return str(top["label"]).lower() == "entailment"


def blind_solve(item: dict) -> str:
    body = item["stem"] + "\n\n" + "\n".join(f"{o['label']}. {o['text']}" for o in item["options"])
    resp = llm.anthropic_client().messages.create(
        model=llm.resolve_anthropic_vision_model(), max_tokens=200,
        messages=[{"role": "user", "content": BLIND_SYS + "\n\n" + body}])
    return str(llm._loads_lenient(resp.content[0].text or "{}").get("answer", "")).strip().upper()[:1]


def _grounding(concept: str):
    return index.retrieve(concept, k=8)


def generate(concept: str, section: str, chunks: list[dict]) -> dict | None:
    grounding = "\n".join(f"- {c['text'][:300]}" for c in chunks[:6])
    out = llm.openai_text_json(GEN_SYS.replace("{section}", section),
                               f"Concept: {concept}\n\nGrounding:\n{grounding}", model=GEN_MODEL)
    if not out or "options" not in out or "key_label" not in out:
        return None
    opts = out["options"]
    if len(opts) != 4 or not out.get("key_support") or not out.get("stem"):
        return None
    return {"concept": concept, "section": section, **out}


def uniqueness_check(item: dict) -> dict:
    """§9.7 adversarial: does a second option defensibly answer THIS stem? (opus)."""
    body = (item["stem"] + "\n\n"
            + "\n".join(f"{o['label']}. {o['text']}" for o in item["options"])
            + f"\n\nIntended correct answer: {item['key_label']}.")
    resp = llm.anthropic_client().messages.create(
        model=llm.resolve_anthropic_vision_model(), max_tokens=400,
        messages=[{"role": "user", "content": UNIQ_SYS + "\n\n" + body}])
    out = llm._loads_lenient(resp.content[0].text or "{}")
    second = str(out.get("second_defensible", "none")).strip().upper()
    return {"second": second, "unique": second in ("NONE", "", "N/A")}


def verify(item: dict, chunks: list[dict]) -> dict:
    ktext = next((o["text"] for o in item["options"] if o["label"] == item["key_label"]), None)
    if ktext is None:
        return {"passed": False, "reason": "key_label not in options"}
    support = item["key_support"]
    # 1. support quote must really be in the retrieved corpus (no fabrication)
    grounded = max((fuzz.partial_ratio(support.lower(), c["text"].lower()) for c in chunks), default=0) >= 80
    # 2. the KEY is entailed by its support quote (valid use of NLI)
    key_ent = entails(support, ktext)
    # 3. cross-family blind-solve: opus independently reaches the key
    blind = blind_solve(item)
    blind_ok = blind == item["key_label"]
    # 4. uniqueness (§9.7): adversarial second-answer critic, evidence-required (NOT NLI-vs-corpus)
    uq = uniqueness_check(item)
    passed = grounded and key_ent and blind_ok and uq["unique"]
    return {"grounded": grounded, "key_entailed": key_ent, "blind_answer": blind, "blind_ok": blind_ok,
            "second_defensible": uq["second"], "unique": uq["unique"], "passed": passed}


def run(n: int = 6) -> dict:
    items, results = [], []
    passed = blind_agree = killed = 0
    for concept, section in CONCEPTS[:n]:
        chunks = _grounding(concept)
        it = generate(concept, section, chunks)
        if it is None:
            killed += 1
            results.append({"concept": concept, "status": "gen_failed"})
            continue
        v = verify(it, chunks)
        blind_agree += int(v.get("blind_ok", False))
        passed += int(v["passed"])
        items.append({**it, "verify": v})
        reason = "PASS" if v["passed"] else "KILL(" + ",".join(
            x for x in [
                "" if v.get("grounded") else "ungrounded",
                "" if v.get("key_entailed") else "key!entailed",
                "" if v.get("blind_ok") else "blind!=key",
                "" if v.get("unique") else f"2nd={v.get('second_defensible')}",
            ] if x) + ")"
        print(f"  [{reason}] {section}: {concept[:44]} key={it['key_label']} blind={v.get('blind_answer')}", flush=True)

    out = config.DATA / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / "phase2_conceptual_items.json").write_text(json.dumps(items, ensure_ascii=False, indent=2))
    gen = len(items)
    rep = {"concepts": min(n, len(CONCEPTS)), "generated": gen, "gen_failed": killed,
           "blind_solve_agreement": f"{blind_agree}/{gen}" if gen else "0/0",
           "passed_all_checks": f"{passed}/{gen}" if gen else "0/0",
           "note": "conceptual = entailment + uniqueness + blind-solve (no solver); harder track"}
    (out / "phase2_conceptual_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print("\n" + json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
