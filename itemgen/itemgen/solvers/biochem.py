"""Biochemistry & genetics solvers (SPEC §7) — the computable islands in the
Bio/Biochem block (enzyme kinetics, isoelectric point, population & Mendelian
genetics). Everything else in Bio/Biochem is conceptual and NOT auto-generated.
"""

from __future__ import annotations

import math
import random

from .base import sc, solver

SEC = "Bio/Biochem"


@solver("michaelis_menten", SEC, "Biochemistry::Enzymes::Kinetics")
def mm(rng: random.Random):
    Vmax = rng.choice([50, 100, 200]); Km = rng.choice([1, 2, 5, 10])
    S = rng.choice([v for v in [1, 2, 5, 10, 20, 30] if v != Km])
    v = Vmax * S / (Km + S)
    stem = (f"An enzyme has Vmax = {Vmax} \u00b5mol/min and Km = {Km} mM. What is the initial reaction "
            f"velocity at a substrate concentration of {S} mM?")
    dis = [{"error": "forgot +[S] in denominator (Vmax[S]/Km)", "value": Vmax * S / Km},
           {"error": "ignored [S] (used Vmax)", "value": Vmax},
           {"error": "swapped Km and [S]", "value": Vmax * Km / (Km + S)},
           {"error": "used Vmax/2", "value": Vmax / 2}]
    return sc("michaelis_menten", SEC, "Biochemistry::Enzymes::Kinetics", stem, v, "\u00b5mol/min", dis)


@solver("competitive_km", SEC, "Biochemistry::Enzymes::Inhibition")
def comp_km(rng: random.Random):
    Km = rng.choice([2, 4, 5, 10]); I, Ki = rng.choice([(5, 10), (10, 5), (10, 20), (20, 10), (5, 20), (20, 5), (5, 15), (15, 5)])
    Km_app = Km * (1 + I / Ki)
    stem = (f"A competitive inhibitor is present at [I] = {I} \u00b5M with Ki = {Ki} \u00b5M. If the enzyme's "
            f"true Km is {Km} mM, what is the apparent Km? (Km,app = Km(1 + [I]/Ki))")
    dis = [{"error": "forgot the +1 (Km\u00b7[I]/Ki)", "value": Km * (I / Ki)},
           {"error": "used Ki/[I]", "value": Km * (1 + Ki / I)},
           {"error": "no change (competitive doesn't shift Km) \u2014 true Km", "value": Km},
           {"error": "subtracted the ratio", "value": Km * (1 - I / Ki)}]
    return sc("competitive_km", SEC, "Biochemistry::Enzymes::Inhibition", stem, Km_app, "mM", dis)


@solver("hardy_weinberg_carriers", SEC, "Biology::Genetics::Population_Genetics")
def hw(rng: random.Random):
    q2 = rng.choice([0.01, 0.04, 0.09, 0.16])   # q²=0.25 ⇒ q=carriers and p²=q² (collapses)
    q = math.sqrt(q2); p = 1 - q
    carriers = 2 * p * q
    stem = (f"In a population at Hardy\u2013Weinberg equilibrium, {q2:g} of individuals show the recessive "
            f"phenotype. What fraction of the population are heterozygous carriers?")
    dis = [{"error": "reported affected freq (q\u00b2)", "value": q2},
           {"error": "reported allele freq (q)", "value": q},
           {"error": "reported homozygous dominant (p\u00b2)", "value": p * p},
           {"error": "reported all unaffected (1\u2212q\u00b2)", "value": 1 - q2}]
    return sc("hardy_weinberg_carriers", SEC, "Biology::Genetics::Population_Genetics", stem, carriers, "", dis)


@solver("mendelian_recessive", SEC, "Biology::Genetics::Mendelian")
def mendel(rng: random.Random):
    n = rng.choice([2, 3])
    cross = "\u00d7".join(["".join(f"{chr(ord('A')+i)}{chr(ord('a')+i)}" for i in range(n))] * 2)
    frac = (1 / 4) ** n
    stem = (f"Two organisms heterozygous at {n} independently-assorting gene pair(s) are crossed "
            f"({cross}). What fraction of offspring are homozygous recessive at ALL {n} loci?")
    dis = [{"error": "used (1/2)^n", "value": (1 / 2) ** n},
           {"error": "used dominant fraction (3/4)^n", "value": (3 / 4) ** n},
           {"error": "used 1/(4n)", "value": 1 / (4 * n)},
           {"error": "used 1/4 regardless of n", "value": 1 / 4}]
    return sc("mendelian_recessive", SEC, "Biology::Genetics::Mendelian", stem, frac, "", dis)


@solver("isoelectric_point", SEC, "Biochemistry::Amino_Acids::Titration")
def pI(rng: random.Random):
    pKa1 = rng.choice([2.0, 2.1, 2.3, 2.4]); pKa2 = rng.choice([9.0, 9.4, 9.6, 9.7])
    val = (pKa1 + pKa2) / 2
    stem = (f"A neutral amino acid (no ionizable side chain) has pKa values of {pKa1} (\u03b1-COOH) and "
            f"{pKa2} (\u03b1-NH\u2083\u207a). What is its isoelectric point (pI)?")
    dis = [{"error": "summed the pKa values", "value": pKa1 + pKa2},
           {"error": "took the difference", "value": pKa2 - pKa1},
           {"error": "reported the lower pKa", "value": pKa1},
           {"error": "reported the higher pKa", "value": pKa2}]
    return sc("isoelectric_point", SEC, "Biochemistry::Amino_Acids::Titration", stem, val, "", dis)
