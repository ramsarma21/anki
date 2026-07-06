# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Run the whole Speedrun eval/proof suite and print a pass/fail summary.

Each script is a self-contained, re-runnable check that maps to a specific brief
requirement (see evals/README.md). This runner just executes them and reports the
result table, so a grader can reproduce every number with one command:

    just evals
    # or: PYTHONPATH=out/pylib out/pyenv/bin/python evals/run_all.py

The 50k speed benchmark is intentionally excluded (it builds a large fixture);
run it with `just bench`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

# (label, script, needs_engine) — needs_engine scripts import the built `anki`.
CHECKS = [
    ("Leakage (§7e)", "leakage_check.py", False),
    ("Paraphrase / perf!=memory (§7d)", "paraphrase_test.py", False),
    ("Memory calibration (§9.1)", "memory_calibration.py", False),
    ("Performance eval (§9.2)", "performance_eval.py", False),
    ("AI card check (§7f)", "ai_card_check.py", False),
    ("AI vs keyword/vector", "baseline_comparison.py", False),
    ("Crash recovery (§7g)", "crash_test.py", True),
    ("Offline sync + conflict (§7b)", "sync_test.py", True),
    ("Interleaving ablation (§8)", "ablation_test.py", True),
]


def main() -> None:
    env = dict(os.environ)
    # evals/ (for `common`), plus the built engine for the engine-backed checks.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(HERE), str(REPO / "out/pylib"), str(REPO / "pylib"),
         env.get("PYTHONPATH", "")]
    )
    py = str(REPO / "out/pyenv/bin/python")
    if not Path(py).exists():
        py = sys.executable

    print("=" * 72)
    print("MeerCAT eval/proof suite")
    print("=" * 72)
    results = []
    for label, script, _needs in CHECKS:
        t = time.perf_counter()
        proc = subprocess.run([py, str(HERE / script)], env=env, cwd=str(REPO),
                              capture_output=True, text=True)
        dt = time.perf_counter() - t
        ok = proc.returncode == 0
        results.append((label, ok, dt))
        # Surface the script's own RESULT line for context.
        last = ""
        for line in reversed(proc.stdout.splitlines()):
            if line.strip().startswith("RESULT"):
                last = line.strip()
                break
        print(f"  [{'PASS' if ok else 'FAIL'}] {label:34s} {dt:5.1f}s   {last}")
        if not ok and proc.stderr.strip():
            print("        " + proc.stderr.strip().splitlines()[-1])

    print("-" * 72)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"{passed}/{len(results)} checks passed")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
