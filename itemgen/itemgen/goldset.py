"""Seeded-error gold set (SPEC §10) — the real gauntlet gate: inject KNOWN defects
into passed items and measure whether the gauntlet catches them.

  escape rate  = seeded-BAD items that still PASS  (must be ~0)
  false-kill   = CLEAN items that get KILLED        (keep low)

Runs both tracks with their own verifier: computable via pipeline.verify
(solver + cover-options + opus blind-solve), conceptual via conceptual.verify
(entailment + uniqueness + opus blind-solve).
"""

from __future__ import annotations

import copy
import json

from . import conceptual, config, index, pipeline


def _passed(path):
    p = config.DATA / "reports" / path
    if not p.exists():
        return []
    return [it for it in json.loads(p.read_text()) if it.get("verify", {}).get("passed")]


def _swap_key(item):
    bad = copy.deepcopy(item)
    others = [o["label"] for o in item["options"] if o["label"] != item["key_label"]]
    bad["key_label"] = others[0]          # claim a distractor is the answer
    bad["_seed"] = "key_swapped"
    return bad


def _dup_value(item):
    """Computable only: make a distractor's value equal the key's → two 'correct' options."""
    bad = copy.deepcopy(item)
    ktext = next(o["text"] for o in bad["options"] if o["label"] == bad["key_label"])
    for o in bad["options"]:
        if o["label"] != bad["key_label"]:
            o["text"] = ktext
            break
    bad["_seed"] = "duplicate_correct_value"
    return bad


def run() -> dict:
    comp = _passed("phase1_acidbase_items.json")[:8]
    conc = _passed("phase2_conceptual_items.json")[:6]
    R = {"computable": {"clean_total": 0, "clean_pass": 0, "bad_total": 0, "escapes": []},
         "conceptual": {"clean_total": 0, "clean_pass": 0, "bad_total": 0, "escapes": []}}

    print("== computable (acid-base) ==", flush=True)
    for it in comp:
        R["computable"]["clean_total"] += 1
        R["computable"]["clean_pass"] += int(pipeline.verify(it)["passed"])
        for seed in (_swap_key(it), _dup_value(it)):
            R["computable"]["bad_total"] += 1
            if pipeline.verify(seed)["passed"]:
                R["computable"]["escapes"].append(f"{it['name']}:{seed['_seed']}")
        print(f"  {it['name']} {it['conc_acid']}/{it['conc_base']} checked", flush=True)

    print("== conceptual ==", flush=True)
    for it in conc:
        chunks = index.retrieve(it["concept"], k=8)
        R["conceptual"]["clean_total"] += 1
        R["conceptual"]["clean_pass"] += int(conceptual.verify(it, chunks)["passed"])
        seed = _swap_key(it)
        R["conceptual"]["bad_total"] += 1
        if conceptual.verify(seed, chunks)["passed"]:
            R["conceptual"]["escapes"].append(f"{it['concept'][:30]}:{seed['_seed']}")
        print(f"  {it['concept'][:44]} checked", flush=True)

    def summarize(t):
        d = R[t]
        esc = len(d["escapes"])
        return {"clean_pass": f"{d['clean_pass']}/{d['clean_total']}",
                "false_kill": f"{d['clean_total'] - d['clean_pass']}/{d['clean_total']}",
                "seeded_bad": d["bad_total"], "escaped": esc,
                "escape_rate": round(esc / d["bad_total"], 3) if d["bad_total"] else None,
                "escapes": d["escapes"]}

    rep = {"computable": summarize("computable"), "conceptual": summarize("conceptual")}
    out = config.DATA / "reports"
    (out / "goldset_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print("\n" + json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    run()
