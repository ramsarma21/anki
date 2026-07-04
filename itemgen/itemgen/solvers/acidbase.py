"""Acid-base authority solver (SPEC §7.1) — deterministic ground truth for buffer
/ weak-acid pH items, with a domain-guard (§7.2) and coded misconception
distractors (§8.3). "Right by construction": the solver owns the key + the wrong
options; the LLM only writes prose around these fixed numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Conjugate acid/base pKa at 25 °C (common MCAT buffers).
PKA = {
    "acetic acid / acetate": 4.76,
    "formic acid / formate": 3.75,
    "lactic acid / lactate": 3.86,
    "benzoic acid / benzoate": 4.20,
    "ammonium / ammonia": 9.25,
    "carbonic acid / bicarbonate": 6.35,
    "dihydrogen phosphate / hydrogen phosphate": 7.20,
    "hydrofluoric acid / fluoride": 3.17,
}

# Henderson-Hasselbalch validity: buffer region where the ratio is within ~1:10..10:1.
_RATIO_LO, _RATIO_HI = 0.1, 10.0


@dataclass
class Result:
    ok: bool
    value: float | None = None            # pH
    method_agreement: float | None = None  # |H-H − exact| (should be ~0 in buffer region)
    intermediates: dict = field(default_factory=dict)
    reason: str = ""


def henderson_hasselbalch(pKa: float, conc_acid: float, conc_base: float) -> float:
    return pKa + math.log10(conc_base / conc_acid)


def _exact_buffer_pH(pKa: float, conc_acid: float, conc_base: float) -> float:
    """Exact buffer pH via the proton-condition quadratic (charge/mass balance),
    which converges to H-H in the buffer region and diverges outside it — the
    cross-check that makes the domain-guard meaningful."""
    Ka = 10 ** (-pKa)
    # [H+]^2 + (Ka + Cb)[H+] − Ka·Ca = 0  (standard buffer approximation w/ water autoionization ignored)
    a, b, c = 1.0, Ka + conc_base, -Ka * conc_acid
    h = (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)
    return -math.log10(h)


def solve_buffer(pKa: float, conc_acid: float, conc_base: float) -> Result:
    if conc_acid <= 0 or conc_base <= 0:
        return Result(False, reason="non-positive concentration")
    ratio = conc_base / conc_acid
    hh = henderson_hasselbalch(pKa, conc_acid, conc_base)
    exact = _exact_buffer_pH(pKa, conc_acid, conc_base)
    agree = abs(hh - exact)
    # domain-guard (§7.2)
    if not (0.0 < hh < 14.0):
        return Result(False, hh, agree, reason=f"pH {hh:.2f} outside [0,14]")
    if not (_RATIO_LO <= ratio <= _RATIO_HI):
        return Result(False, hh, agree, reason=f"ratio {ratio:.2f} outside H-H buffer region")
    if agree > 0.15:
        return Result(False, hh, agree, reason=f"H-H vs exact disagree by {agree:.2f} (out of buffer regime)")
    return Result(True, round(hh, 2), round(agree, 3),
                  {"pKa": pKa, "conc_acid": conc_acid, "conc_base": conc_base, "ratio": round(ratio, 3)})


def coded_distractors(pKa: float, conc_acid: float, conc_base: float, key: float) -> list[dict]:
    """Named misconception errors → distinct wrong pH values (each articulable)."""
    r = conc_base / conc_acid
    cand = [
        {"error": "invert_ratio (log[HA]/[A-])", "origin": "procedural_error",
         "value": round(pKa + math.log10(1 / r), 2)},
        {"error": "use_pKb (14−pKa)", "origin": "terminology_confusion",
         "value": round((14 - pKa) + math.log10(r), 2)},
        {"error": "forget_log (pKa + ratio)", "origin": "procedural_error",
         "value": round(pKa + r, 2)},
        {"error": "assumes_neutral (equal buffer ⇒ pH 7)", "origin": "overgeneralization",
         "value": 7.00},
        {"error": "strong_acid_approx ([H+]=[HA])", "origin": "surface_feature_reasoning",
         "value": round(-math.log10(conc_acid), 2)},
        {"error": "ignore_ratio (pH=pKa)", "origin": "overgeneralization",
         "value": round(pKa, 2)},
    ]
    out, seen = [], {key}
    for d in cand:
        v = d["value"]
        if 0.0 < v < 14.0 and all(abs(v - s) > 0.05 for s in seen):
            seen.add(v)
            out.append(d)
        if len(out) == 3:
            break
    return out


if __name__ == "__main__":
    # self-test on a known buffer: equal acetate → pH = pKa = 4.76
    r = solve_buffer(4.76, 0.1, 0.1)
    print("equal acetate:", r)
    r2 = solve_buffer(9.25, 0.2, 0.1)  # ammonia buffer, ratio 0.5
    print("ammonia 2:1:", r2, "| distractors:", coded_distractors(9.25, 0.2, 0.1, r2.value))
