"""Solver framework (SPEC §7) for the COMPUTABLE track.

Each solver is a deterministic oracle: given sampled parameters it owns the KEY
("right by construction") and emits misconception-CODED distractors (each wrong
option is a named error, not a plausible-sounding string). A registry lets the
compute pipeline iterate every solver uniformly and produce templated,
AIG-style item models (SPEC redesign: strong-theory templates, not free-form
LLM invention). Correctness is then checked externally by a solver-blind
cross-family solve.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Scenario:
    solver: str
    section: str                 # "Chem/Phys" | "Bio/Biochem"
    concept: str                 # MileDown-style hierarchical tag
    stem: str                    # fully-rendered, self-contained question
    key: float                   # correct numeric answer
    unit: str                    # unit appended to every option
    distractors: list[dict]      # [{"error": <name>, "value": <float>}]
    sig: int = 3                 # significant figures for option formatting
    intermediates: dict = field(default_factory=dict)


@dataclass
class Solver:
    name: str
    section: str
    concept: str
    build: Callable[[random.Random], Scenario]   # one scenario per call


REGISTRY: list[Solver] = []

# Structural difficulty band (1..5) per solver, derived from the item model's
# cognitive complexity (AIG "radicals": steps, derived intermediates, unit
# conversions, logs), NOT from a model's guess. This is a provisional prior that
# online IRT/Elo overwrites with the learned b once responses accrue.
#   2 = single plug-in | 3 = multi-step / derived intermediate | 4 = log,
#   unit-conversion, or multi-concept manipulation
SOLVER_BAND: dict[str, int] = {
    # Physics
    "kinematics_vf": 2, "newton_second": 2, "kinetic_energy": 2,
    "hydrostatic_pressure": 2, "buoyant_force": 2, "ohms_law": 2,
    "wave_speed": 2, "calorimetry": 2,
    "kinematics_disp": 3, "incline_accel": 3, "work_done": 3,
    "momentum_inelastic": 3, "continuity": 3, "resistors_parallel": 3,
    "coulomb": 4, "thin_lens": 4, "snell": 4, "photon_energy": 4,
    # General chemistry
    "dilution": 2, "ph_strong_acid": 2, "first_order_halflife": 2,
    "stoichiometry_ratio": 2,
    "acid_base_buffer": 3, "ideal_gas_n": 3, "partial_pressure": 3,
    "gibbs_hts": 3, "freezing_point": 3,
    "ksp_mx2": 4, "gibbs_from_k": 4, "nernst": 4, "osmotic_pressure": 4,
    # Biochem / genetics
    "isoelectric_point": 2,
    "michaelis_menten": 3, "hardy_weinberg_carriers": 3, "mendelian_recessive": 3,
    "competitive_km": 4,
}


def solver(name: str, section: str, concept: str):
    """Register a scenario-builder. The builder takes an rng and returns a Scenario."""
    def deco(fn: Callable[[random.Random], Scenario]) -> Callable[[random.Random], Scenario]:
        REGISTRY.append(Solver(name=name, section=section, concept=concept, build=fn))
        return fn
    return deco


def fmt(value: float, unit: str, sig: int = 3) -> str:
    """Format a numeric answer to `sig` significant figures, with unit; uses
    scientific notation for very large/small magnitudes (MCAT convention)."""
    if value is None or not math.isfinite(value):
        return "undefined"
    v = value
    if v == 0:
        body = "0"
    elif abs(v) >= 1e4 or abs(v) < 1e-2:
        body = f"{v:.{max(sig - 1, 1)}e}".replace("e+0", "e+").replace("e-0", "e-")
    else:
        # round to sig figs
        digits = sig - int(math.floor(math.log10(abs(v)))) - 1
        body = f"{round(v, max(digits, 0)):.{max(digits, 0)}f}"
    return f"{body} {unit}".strip()


def coded(key: float, cands: list[dict], n: int = 3, sig: int = 3) -> list[dict]:
    """Dedupe candidate distractors on their DISPLAYED (sig-fig) string — the
    same representation the student sees — so each surviving option is visibly
    distinct from the key and from every other option (this is exactly what the
    downstream `distinct_ok` gate checks). Magnitude-agnostic, so it works for
    pH (~1) and photon energies (~1e-19) alike."""
    out: list[dict] = []
    seen = {fmt(key, "", sig)}
    for d in cands:
        v = d.get("value")
        if v is None or not isinstance(v, (int, float)) or not math.isfinite(v):
            continue
        s = fmt(v, "", sig)
        if s not in seen and s != "undefined":
            seen.add(s)
            out.append(d)
        if len(out) == n:
            break
    return out


def sc(builder, section, concept, stem, key, unit, distractors, sig=3, **inter) -> Scenario:
    """Convenience Scenario constructor used by the domain modules."""
    return Scenario(solver=builder, section=section, concept=concept, stem=stem,
                    key=float(key), unit=unit, distractors=coded(float(key), distractors, sig=sig),
                    sig=sig, intermediates=inter)


def load_all() -> None:
    """Import the domain modules so their @solver decorators populate REGISTRY."""
    from . import physics, genchem, biochem  # noqa: F401
