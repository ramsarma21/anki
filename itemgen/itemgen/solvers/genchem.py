"""General chemistry solvers (SPEC §7) — deterministic oracles for the
computable Gen-Chem topics. (Acid-base buffers live in acidbase.py.)
"""

from __future__ import annotations

import math
import random

from . import acidbase
from .base import sc, solver

SEC = "Chem/Phys"
R_L = 0.0821   # L·atm/mol·K
R_J = 8.314    # J/mol·K


@solver("acid_base_buffer", SEC, "General_Chemistry::Acids_and_Bases::Buffers")
def buffer(rng: random.Random):
    grid = [(0.10, 0.10), (0.20, 0.10), (0.10, 0.20), (0.05, 0.20), (0.20, 0.05), (0.30, 0.10)]
    for _ in range(40):
        name = rng.choice(list(acidbase.PKA)); ca, cb = rng.choice(grid)
        res = acidbase.solve_buffer(acidbase.PKA[name], ca, cb)
        dis = acidbase.coded_distractors(acidbase.PKA[name], ca, cb, res.value) if res.ok else []
        if res.ok and len(dis) >= 3:
            stem = (f"A {name} buffer is prepared with {ca} M acid and {cb} M conjugate base "
                    f"(pKa = {acidbase.PKA[name]}). What is its pH? (Assume ideal behavior.)")
            return sc("acid_base_buffer", SEC, "General_Chemistry::Acids_and_Bases::Buffers",
                      stem, res.value, "", dis, sig=3)
    # fallback: equal acetate
    return sc("acid_base_buffer", SEC, "General_Chemistry::Acids_and_Bases::Buffers",
              "A buffer has equal concentrations of acetic acid and acetate (pKa = 4.76). What is its pH?",
              4.76, "", [{"error": "used pKb", "value": 9.24}, {"error": "assumed neutral", "value": 7.0},
                         {"error": "off by one", "value": 5.76}], sig=3)


@solver("dilution", SEC, "General_Chemistry::Solutions::Dilution")
def dilution(rng: random.Random):
    M1 = rng.choice([1.0, 2.0, 5.0, 6.0, 12.0]); V1 = rng.choice([10, 25, 50, 100]); V2 = rng.choice([200, 250, 500, 1000])
    M2 = M1 * V1 / V2
    stem = (f"What is the final molarity when {V1} mL of {M1} M stock solution is diluted "
            f"to a total volume of {V2} mL?")
    dis = [{"error": "inverted volumes (M1V2/V1)", "value": M1 * V2 / V1},
           {"error": "used volume difference", "value": M1 * V1 / (V2 - V1) if V2 != V1 else M1},
           {"error": "no dilution (M1)", "value": M1},
           {"error": "added volumes in ratio", "value": M1 * V1 / (V1 + V2)}]
    return sc("dilution", SEC, "General_Chemistry::Solutions::Dilution", stem, M2, "M", dis)


@solver("ideal_gas_n", SEC, "General_Chemistry::Gases::Ideal_Gas_Law")
def ideal_gas(rng: random.Random):
    P = rng.choice([1.0, 2.0, 0.5, 1.5]); V = rng.choice([2.0, 5.0, 10.0, 22.4]); T = rng.choice([298, 300, 350, 400])  # avoid 273 (°C-offset distractor /0)
    n = P * V / (R_L * T)
    stem = (f"How many moles of an ideal gas occupy {V} L at {P} atm and {T} K? "
            f"(R = 0.0821 L\u00b7atm/mol\u00b7K)")
    dis = [{"error": "forgot R", "value": P * V / T},
           {"error": "multiplied by RT (PVRT)", "value": P * V * R_L * T},
           {"error": "used T in \u00b0C offset", "value": P * V / (R_L * (T - 273))},
           {"error": "PV/R (forgot T)", "value": P * V / R_L}]
    return sc("ideal_gas_n", SEC, "General_Chemistry::Gases::Ideal_Gas_Law", stem, n, "mol", dis)


@solver("partial_pressure", SEC, "General_Chemistry::Gases::Partial_Pressure")
def partial(rng: random.Random):
    a, b = rng.choice([(1, 2), (2, 1), (1, 3), (3, 1), (2, 3), (3, 2), (1, 4), (3, 4)]); Pt = rng.choice([2.0, 4.0, 10.0, 760])
    X = a / (a + b)
    Pi = X * Pt
    stem = (f"A gas mixture contains {a} mol of gas A and {b} mol of gas B at a total pressure of "
            f"{Pt} atm. What is the partial pressure of gas A?")
    dis = [{"error": "used mole ratio A/B not A/total", "value": (a / b) * Pt},
           {"error": "used B's mole fraction", "value": (b / (a + b)) * Pt},
           {"error": "half of total", "value": Pt / 2},
           {"error": "used total pressure", "value": Pt},
           {"error": "forgot to multiply by total", "value": X}]
    return sc("partial_pressure", SEC, "General_Chemistry::Gases::Partial_Pressure", stem, Pi, "atm", dis)


@solver("ph_strong_acid", SEC, "General_Chemistry::Acids_and_Bases::pH")
def ph_strong(rng: random.Random):
    C = rng.choice([0.1, 0.01, 0.001, 0.05, 0.02])
    pH = -math.log10(C)
    stem = f"What is the pH of a {C} M solution of a strong monoprotic acid (e.g., HCl)?"
    dis = [{"error": "computed pOH (14+log C sign)", "value": 14 + math.log10(C)},
           {"error": "forgot negative sign", "value": math.log10(C)},
           {"error": "used concentration directly", "value": C},
           {"error": "natural log instead of log10", "value": -math.log(C)}]
    return sc("ph_strong_acid", SEC, "General_Chemistry::Acids_and_Bases::pH", stem, pH, "", dis)


@solver("ksp_mx2", SEC, "General_Chemistry::Solubility::Ksp")
def ksp(rng: random.Random):
    Ksp = rng.choice([3.2e-11, 4e-12, 1.08e-10, 5e-9])
    s = (Ksp / 4) ** (1 / 3)
    stem = (f"A salt MX\u2082 dissociates as MX\u2082 \u2192 M\u00b2\u207a + 2 X\u207b with Ksp = {Ksp:.1e}. "
            f"What is its molar solubility?")
    dis = [{"error": "treated as MX (s=\u221aKsp)", "value": math.sqrt(Ksp)},
           {"error": "forgot the 4 (Ksp=s\u00b3)", "value": Ksp ** (1 / 3)},
           {"error": "Ksp = 2s\u00b3 form", "value": (Ksp / 2) ** (1 / 3)},
           {"error": "took Ksp/4 without cube root", "value": Ksp / 4}]
    return sc("ksp_mx2", SEC, "General_Chemistry::Solubility::Ksp", stem, s, "M", dis, sig=2)


@solver("gibbs_hts", SEC, "General_Chemistry::Thermodynamics::Gibbs")
def gibbs(rng: random.Random):
    dH = rng.choice([-100, -50, 50, 120, -200]); dS = rng.choice([-150, -50, 100, 200, 300]); T = rng.choice([298, 310, 500, 1000])
    dG = dH - T * dS / 1000.0
    stem = (f"A reaction has \u0394H = {dH} kJ/mol and \u0394S = {dS} J/mol\u00b7K. What is \u0394G at {T} K?")
    dis = [{"error": "forgot J\u2192kJ on \u0394S", "value": dH - T * dS},
           {"error": "added T\u0394S instead of subtracting", "value": dH + T * dS / 1000.0},
           {"error": "forgot temperature (\u0394H\u2212\u0394S)", "value": dH - dS / 1000.0},
           {"error": "used \u0394S\u2212T\u0394H", "value": dS / 1000.0 - T * dH}]
    return sc("gibbs_hts", SEC, "General_Chemistry::Thermodynamics::Gibbs", stem, dG, "kJ/mol", dis)


@solver("gibbs_from_k", SEC, "General_Chemistry::Thermodynamics::Free_Energy_and_K")
def gibbs_k(rng: random.Random):
    K = rng.choice([1e-5, 1e-3, 0.1, 10.0, 1e3, 1e5]); T = 298
    dG = -R_J * T * math.log(K) / 1000.0
    stem = (f"At {T} K, a reaction has an equilibrium constant K = {K:.0e}. What is \u0394G\u00b0? "
            f"(R = 8.314 J/mol\u00b7K)")
    dis = [{"error": "dropped negative sign", "value": R_J * T * math.log(K) / 1000.0},
           {"error": "used log10 not ln", "value": -R_J * T * math.log10(K) / 1000.0},
           {"error": "forgot J\u2192kJ", "value": -R_J * T * math.log(K)},
           {"error": "forgot temperature", "value": -R_J * math.log(K) / 1000.0}]
    return sc("gibbs_from_k", SEC, "General_Chemistry::Thermodynamics::Free_Energy_and_K", stem, dG, "kJ/mol", dis)


@solver("first_order_halflife", SEC, "General_Chemistry::Kinetics::Half_Life")
def half_life(rng: random.Random):
    k = rng.choice([0.01, 0.02, 0.05, 0.1, 0.693])
    t = math.log(2) / k
    stem = f"A first-order reaction has a rate constant k = {k} s\u207b\u00b9. What is its half-life?"
    dis = [{"error": "used 1/k", "value": 1 / k},
           {"error": "used k/ln2", "value": k / math.log(2)},
           {"error": "used ln2\u00b7k", "value": math.log(2) * k},
           {"error": "used 1/(2k)", "value": 1 / (2 * k)}]
    return sc("first_order_halflife", SEC, "General_Chemistry::Kinetics::Half_Life", stem, t, "s", dis)


@solver("nernst", SEC, "General_Chemistry::Electrochemistry::Nernst")
def nernst(rng: random.Random):
    E0 = rng.choice([0.34, 0.80, 1.10, -0.76]); n = rng.choice([1, 2]); Q = rng.choice([0.01, 0.1, 10, 100, 1000])
    E = E0 - (0.0592 / n) * math.log10(Q)
    stem = (f"A cell has E\u00b0 = {E0} V and transfers n = {n} electrons. What is the cell potential "
            f"when the reaction quotient Q = {Q:g}? (Use E = E\u00b0 \u2212 (0.0592/n)\u00b7logQ at 25\u00b0C)")
    dis = [{"error": "added the correction term", "value": E0 + (0.0592 / n) * math.log10(Q)},
           {"error": "forgot to divide by n", "value": E0 - 0.0592 * math.log10(Q)},
           {"error": "used ln not log10", "value": E0 - (0.0592 / n) * math.log(Q)},
           {"error": "ignored Q (E\u00b0)", "value": E0}]
    return sc("nernst", SEC, "General_Chemistry::Electrochemistry::Nernst", stem, E, "V", dis)


@solver("freezing_point", SEC, "General_Chemistry::Solutions::Colligative")
def fpd(rng: random.Random):
    solute = rng.choice([("glucose", 1), ("NaCl", 2), ("CaCl\u2082", 3)]); m = rng.choice([0.5, 1.0, 1.5, 2.0]); Kf = 1.86
    name, i = solute
    dT = i * Kf * m
    stem = (f"What is the freezing-point depression of a {m} molal aqueous solution of {name}? "
            f"(Kf = 1.86 \u00b0C/m; assume complete dissociation)")
    dis = [{"error": "forgot van't Hoff factor i", "value": Kf * m},
           {"error": "used i=2 for all", "value": 2 * Kf * m if i != 2 else 3 * Kf * m},
           {"error": "forgot Kf", "value": i * m},
           {"error": "added instead of multiplied", "value": i + Kf + m}]
    return sc("freezing_point", SEC, "General_Chemistry::Solutions::Colligative", stem, dT, "\u00b0C", dis)


@solver("osmotic_pressure", SEC, "General_Chemistry::Solutions::Colligative")
def osmotic(rng: random.Random):
    M = rng.choice([0.1, 0.2, 0.5, 1.0]); i = rng.choice([1, 2, 3]); T = 298
    Pi = i * M * R_L * T
    stem = (f"What is the osmotic pressure of a {M} M solution of a solute that dissociates into "
            f"{i} particle(s) at {T} K? (R = 0.0821 L\u00b7atm/mol\u00b7K)")
    dis = [{"error": "forgot i", "value": M * R_L * T},
           {"error": "forgot temperature", "value": i * M * R_L},
           {"error": "used R = 8.314", "value": i * M * R_J * T},
           {"error": "divided by RT", "value": i * M / (R_L * T)}]
    return sc("osmotic_pressure", SEC, "General_Chemistry::Solutions::Colligative", stem, Pi, "atm", dis)


@solver("stoichiometry_ratio", SEC, "General_Chemistry::Stoichiometry::Mole_Ratios")
def stoich(rng: random.Random):
    n = rng.choice([2, 3, 4, 5, 6]); a, b = rng.choice([(1, 2), (2, 1), (1, 3), (3, 1), (2, 3), (3, 2), (1, 4), (3, 4)])
    prod = n * b / a
    stem = (f"For the reaction {a} A \u2192 {b} B, how many moles of B are produced from {n} mol of A "
            f"(A in excess of no other limit)?")
    dis = [{"error": "inverted the ratio (a/b)", "value": n * a / b},
           {"error": "ignored coefficients (1:1)", "value": n},
           {"error": "added coefficients", "value": n + b - a},
           {"error": "multiplied by a\u00b7b", "value": n * a * b}]
    return sc("stoichiometry_ratio", SEC, "General_Chemistry::Stoichiometry::Mole_Ratios", stem, prod, "mol B", dis)
