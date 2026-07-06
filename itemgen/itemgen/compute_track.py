"""Unified computable-track pipeline (SPEC §7/§20) over the solver registry.

Strong-theory AIG: each item is a templated item model whose KEY is owned by a
deterministic solver and whose distractors are coded misconceptions. Correctness
is checked by structural gates (cover-the-options, distinct options, single key)
plus a cross-family SOLVER-BLIND solve (Opus reaches the key from stem+options
with no key shown). Because the key is solver-derived truth (not LLM-derived),
blind-solve disagreement is a genuine, low-correlation correctness signal — and
it also surfaces any buggy solver as a low agreement rate for that solver.
"""

from __future__ import annotations

import copy
import json
import random
from collections import defaultdict

from . import config, llm
from .solvers import base
from .solvers.base import fmt

BLIND_SYS = ("You are taking the MCAT. Solve the problem and pick the single best option. "
             "Think step by step internally, then return STRICT JSON: {\"answer\":\"A|B|C|D\"}.")


def build_item(scn: base.Scenario, rng: random.Random) -> dict:
    opts = ([{"tag": "KEY", "value": scn.key}]
            + [{"tag": d["error"], "value": d["value"]} for d in scn.distractors])
    rng.shuffle(opts)
    letters = "ABCD"
    options = [{"label": letters[i], "text": fmt(o["value"], scn.unit, scn.sig), "tag": o["tag"]}
               for i, o in enumerate(opts[:4])]
    key_label = next((o["label"] for o in options if o["tag"] == "KEY"), "")
    return {"solver": scn.solver, "section": scn.section, "concept": scn.concept,
            "stem": scn.stem, "options": options, "key_label": key_label,
            "key": scn.key, "unit": scn.unit}


def blind_solve(item: dict) -> str:
    body = item["stem"] + "\n\n" + "\n".join(f"{o['label']}. {o['text']}" for o in item["options"])
    resp = llm.anthropic_client().messages.create(
        model=llm.resolve_anthropic_vision_model(), max_tokens=400,
        messages=[{"role": "user", "content": BLIND_SYS + "\n\n" + body}])
    return str(llm._loads_lenient(resp.content[0].text or "{}").get("answer", "")).strip().upper()[:1]


def verify(item: dict, blind: bool = True) -> dict:
    cover_ok = all(o["tag"] != "" for o in item["options"])
    texts = [o["text"] for o in item["options"]]
    distinct_ok = len(set(texts)) == len(texts) and len(texts) == 4
    key_ok = sum(1 for o in item["options"] if o["tag"] == "KEY") == 1 and item["key_label"] != ""
    struct = cover_ok and distinct_ok and key_ok
    if not blind:
        return {"cover_ok": cover_ok, "distinct_ok": distinct_ok, "key_ok": key_ok,
                "blind_ok": None, "passed": struct}
    bl = blind_solve(item)
    blind_ok = bl == item["key_label"]
    return {"cover_ok": cover_ok, "distinct_ok": distinct_ok, "key_ok": key_ok,
            "blind_answer": bl, "blind_ok": blind_ok, "passed": struct and blind_ok}


def _seed_key_swap(item: dict) -> dict:
    bad = copy.deepcopy(item)
    others = [o["label"] for o in bad["options"] if o["label"] != bad["key_label"]]
    bad["key_label"] = others[0]           # claim a distractor is the key
    bad["_seed"] = "key_swap"
    return bad


def _seed_dup_value(item: dict) -> dict:
    bad = copy.deepcopy(item)
    ktext = next(o["text"] for o in bad["options"] if o["label"] == bad["key_label"])
    for o in bad["options"]:
        if o["label"] != bad["key_label"]:
            o["text"] = ktext              # a distractor now equals the key
            break
    bad["_seed"] = "dup_value"
    return bad


def run(per_solver: int = 4, blind: bool = True, gold_per_solver: int = 1) -> dict:
    base.load_all()
    rng = random.Random(7)
    items: list[dict] = []
    by_solver: dict[str, dict] = defaultdict(lambda: {"n": 0, "blind": 0, "pass": 0})
    by_section: dict[str, dict] = defaultdict(lambda: {"n": 0, "blind": 0, "pass": 0})

    for slv in base.REGISTRY:
        for _ in range(per_solver):
            it = build_item(slv.build(rng), rng)
            v = verify(it, blind=blind)
            it["verify"] = v
            items.append(it)
            for agg in (by_solver[slv.name], by_section[slv.section]):
                agg["n"] += 1
                agg["blind"] += int(bool(v.get("blind_ok")))
                agg["pass"] += int(v["passed"])
            tag = "PASS" if v["passed"] else "KILL"
            print(f"  [{tag}] {slv.name:22s} key={it['key_label']} blind={v.get('blind_answer')}", flush=True)

    # gold set: inject known defects into PASSED items, expect the gauntlet to catch them
    gold = {"seeded_bad": 0, "escaped": 0, "escapes": []}
    if blind:
        print("== gold set (seeded errors) ==", flush=True)
        passed_by_solver: dict[str, list] = defaultdict(list)
        for it in items:
            if it["verify"]["passed"]:
                passed_by_solver[it["solver"]].append(it)
        for name, its in passed_by_solver.items():
            for it in its[:gold_per_solver]:
                for seed in (_seed_key_swap(it), _seed_dup_value(it)):
                    gold["seeded_bad"] += 1
                    if verify(seed, blind=True)["passed"]:
                        gold["escaped"] += 1
                        gold["escapes"].append(f"{name}:{seed['_seed']}")

    def rate(agg):
        n = agg["n"] or 1
        return {"n": agg["n"], "blind_agreement": round(agg["blind"] / n, 3),
                "pass_rate": round(agg["pass"] / n, 3)}

    N = len(items)
    tot_blind = sum(s["blind"] for s in by_solver.values())
    tot_pass = sum(s["pass"] for s in by_solver.values())
    report = {
        "overall": {"items": N, "solvers": len(base.REGISTRY),
                    "blind_agreement": f"{tot_blind}/{N}",
                    "passed_all_checks": f"{tot_pass}/{N}",
                    "pass_rate": round(tot_pass / (N or 1), 3)},
        "by_section": {k: rate(v) for k, v in sorted(by_section.items())},
        "by_solver": {k: rate(v) for k, v in sorted(by_solver.items())},
        "goldset": {**gold,
                    "escape_rate": round(gold["escaped"] / gold["seeded_bad"], 3) if gold["seeded_bad"] else None},
    }
    out = config.DATA / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / "compute_track_items.json").write_text(json.dumps(items, ensure_ascii=False, indent=2))
    (out / "compute_track_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print("\n" + json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    run()
