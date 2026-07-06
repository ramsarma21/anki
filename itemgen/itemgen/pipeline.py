"""Phase-1 acid-base vertical slice (SPEC §20) — proves the full RAG × Skills
generation → gauntlet loop on one concept, with a REAL accuracy readout.

Backward design: the acid-base solver (§7) owns the key + coded distractors
("right by construction"); gpt-5.5-pro only writes prose around the fixed
numbers, grounded in retrieved corpus (§4). Verification: (1) solver re-derive,
(2) cover-the-options (every distractor = a named error), (3) cross-family
BLIND-SOLVE with opus-4.8 (given stem+options, no key) must independently reach
the solver's key. Blind-solve agreement = the accuracy metric for computable items.
"""

from __future__ import annotations

import hashlib
import json
import random

from . import config, index, llm
from .solvers import acidbase

GEN_MODEL = "gpt-5.5-pro"   # reasoning model for authoring (§17)

_SCENARIOS = [
    ("acetic acid / acetate", 0.10, 0.10), ("acetic acid / acetate", 0.20, 0.10),
    ("ammonium / ammonia", 0.10, 0.10), ("ammonium / ammonia", 0.10, 0.20),
    ("carbonic acid / bicarbonate", 0.10, 0.10), ("carbonic acid / bicarbonate", 0.20, 0.10),
    ("dihydrogen phosphate / hydrogen phosphate", 0.15, 0.10), ("lactic acid / lactate", 0.10, 0.05),
    ("benzoic acid / benzoate", 0.10, 0.20), ("formic acid / formate", 0.10, 0.10),
    ("hydrofluoric acid / fluoride", 0.10, 0.10), ("dihydrogen phosphate / hydrogen phosphate", 0.10, 0.20),
]

# Concentration grid swept across every buffer in the solver's PKA table to
# scale the computable track beyond the original 12 hand-picked scenarios.
_CONC_GRID = [
    (0.10, 0.10), (0.20, 0.10), (0.10, 0.20), (0.05, 0.20),
    (0.20, 0.05), (0.30, 0.10), (0.10, 0.30), (0.15, 0.05),
]


def _grid_scenarios() -> list[tuple[str, float, float]]:
    """Every (buffer, [acid], [base]) combo that the solver accepts (in the H-H
    buffer region) AND that yields >=3 distinct coded distractors."""
    out: list[tuple[str, float, float]] = []
    for name, pKa in acidbase.PKA.items():
        for ca, cb in _CONC_GRID:
            res = acidbase.solve_buffer(pKa, ca, cb)
            if not res.ok:
                continue
            if len(acidbase.coded_distractors(pKa, ca, cb, res.value)) < 3:
                continue
            out.append((name, ca, cb))
    return out


GEN_SYS = (
    "You are an expert MCAT chemistry item writer. You are given a fully-solved buffer "
    "scenario (the answer is already computed by an authority solver). Write ONE realistic, "
    "self-contained MCAT-style question STEM that asks for the pH of the described buffer. "
    "Use the grounding for phrasing/context. Do NOT list options, do NOT reveal or hint the "
    "answer, do NOT show the calculation. Return STRICT JSON: {\"stem\": \"...\"}."
)

BLIND_SYS = (
    "You are taking the MCAT. Solve this chemistry multiple-choice question and pick the single "
    "best option. Return STRICT JSON: {\"answer\": \"A|B|C|D\", \"reasoning\": \"one line\"}."
)


def _label_options(key: float, distractors: list[dict], seed_text: str):
    opts = [{"tag": "KEY", "val": key}] + [{"tag": d["error"], "val": d["value"]} for d in distractors]
    order = list(range(len(opts)))
    random.Random(int(hashlib.md5(seed_text.encode()).hexdigest(), 16)).shuffle(order)
    letters = "ABCD"
    labeled = [{"label": letters[i], "text": f"pH = {opts[order[i]]['val']:.2f}",
                "tag": opts[order[i]]["tag"]} for i in range(len(order))]
    key_label = next(o["label"] for o in labeled if o["tag"] == "KEY")
    return labeled, key_label


def generate_item(name: str, ca: float, cb: float, grounding: str) -> dict | None:
    pKa = acidbase.PKA[name]
    res = acidbase.solve_buffer(pKa, ca, cb)
    if not res.ok:
        return None
    dis = acidbase.coded_distractors(pKa, ca, cb, res.value)
    if len(dis) < 3:
        return None
    user = (f"Buffer: {name}. pKa = {pKa}. [acid] = {ca} M, [conjugate base] = {cb} M. "
            f"Solver answer (do not reveal): pH = {res.value}. Grounding:\n{grounding[:1200]}")
    out = llm.openai_text_json(GEN_SYS, user, model=GEN_MODEL)
    stem = (out or {}).get("stem")
    if not stem or len(stem) < 40:
        return None
    options, key_label = _label_options(res.value, dis, name + str(ca) + str(cb))
    return {"name": name, "pKa": pKa, "conc_acid": ca, "conc_base": cb, "key_pH": res.value,
            "stem": stem, "options": options, "key_label": key_label,
            "method_agreement": res.method_agreement}


def blind_solve(stem: str, options: list[dict]) -> dict:
    body = stem + "\n\n" + "\n".join(f"{o['label']}. {o['text']}" for o in options)
    client = llm.anthropic_client()
    model = llm.resolve_anthropic_vision_model()
    resp = client.messages.create(model=model, max_tokens=300,
                                   messages=[{"role": "user", "content": BLIND_SYS + "\n\n" + body}])
    return llm._loads_lenient(resp.content[0].text or "{}")


def verify(item: dict) -> dict:
    # 1. solver re-derive (regression guard)
    re = acidbase.solve_buffer(item["pKa"], item["conc_acid"], item["conc_base"])
    solver_ok = re.ok and abs(re.value - item["key_pH"]) < 1e-6
    # 2. cover-the-options: every non-key option is a named coded error (true by construction)
    cover_ok = all(o["tag"] != "" for o in item["options"])
    # 2b. distinct options (Haladyna): no two options identical → catches duplicate-correct-value
    texts = [o["text"].strip() for o in item["options"]]
    distinct_ok = len(set(texts)) == len(texts)
    # 3. cross-family blind-solve (opus): must independently reach the solver key
    bs = blind_solve(item["stem"], item["options"])
    blind_ok = str(bs.get("answer", "")).strip().upper()[:1] == item["key_label"]
    return {"solver_ok": solver_ok, "cover_ok": cover_ok, "distinct_ok": distinct_ok, "blind_ok": blind_ok,
            "blind_answer": bs.get("answer"), "passed": solver_ok and cover_ok and distinct_ok and blind_ok}


def run(n: int = 12) -> dict:
    docs = index.retrieve(
        "buffer pH Henderson-Hasselbalch weak acid conjugate base ratio pKa", k=6)
    grounding = "\n".join(f"- {d['text'][:220]}" for d in docs[:4])
    scenarios = _grid_scenarios()[:n]
    items, results = [], []
    passed = blind_agree = killed = 0
    for name, ca, cb in scenarios:
        it = generate_item(name, ca, cb, grounding)
        if it is None:
            killed += 1
            results.append({"scenario": name, "status": "gen_failed"})
            continue
        v = verify(it)
        blind_agree += int(v["blind_ok"])
        passed += int(v["passed"])
        items.append({**it, "verify": v})
        results.append({"scenario": f"{name} {ca}/{cb}", "key_pH": it["key_pH"],
                        "blind_answer": v["blind_answer"], "key_label": it["key_label"],
                        "passed": v["passed"]})
        print(f"  [{'PASS' if v['passed'] else 'KILL'}] {name} {ca}/{cb} "
              f"key=pH{it['key_pH']}({it['key_label']}) blind={v['blind_answer']}", flush=True)

    out = config.DATA / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / "phase1_acidbase_items.json").write_text(json.dumps(items, ensure_ascii=False, indent=2))
    gen = len(items)
    rep = {"scenarios": len(scenarios), "generated": gen, "gen_failed": killed,
           "blind_solve_agreement": f"{blind_agree}/{gen}" if gen else "0/0",
           "passed_all_checks": f"{passed}/{gen}" if gen else "0/0",
           "accuracy_note": "blind-solve agreement = opus independently reaching the solver key from the LLM-written stem"}
    (out / "phase1_acidbase_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print("\n" + json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
