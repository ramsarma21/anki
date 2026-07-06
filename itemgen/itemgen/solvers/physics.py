"""Physics solvers (SPEC §7) — deterministic oracles for the computable Chem/Phys
block. Each builder samples clean parameters, owns the key by closed-form
formula, and codes distractors as named physics misconceptions.
"""

from __future__ import annotations

import math
import random

from .base import sc, solver

G = 9.8  # m/s^2
K_E = 8.99e9  # N·m^2/C^2
SEC = "Chem/Phys"


@solver("kinematics_vf", SEC, "Physics::Kinematics::Linear_Motion")
def kin_vf(rng: random.Random):
    v0 = rng.choice([0, 2, 4, 5, 8, 10]); a = rng.choice([1, 2, 3, 4, 5]); t = rng.choice([2, 3, 4, 5, 6])
    vf = v0 + a * t
    stem = (f"An object moving at {v0} m/s undergoes a constant acceleration of "
            f"{a} m/s\u00b2 for {t} s. What is its final velocity?")
    dis = [{"error": "forgot initial velocity (v=at)", "value": a * t},
           {"error": "subtracted (v0\u2212at)", "value": v0 - a * t},
           {"error": "used t\u00b2 (v0+at\u00b2)", "value": v0 + a * t * t},
           {"error": "averaged v0 and at", "value": (v0 + a * t) / 2}]
    return sc("kinematics_vf", SEC, "Physics::Kinematics::Linear_Motion", stem, vf, "m/s", dis)


@solver("kinematics_disp", SEC, "Physics::Kinematics::Linear_Motion")
def kin_disp(rng: random.Random):
    v0 = rng.choice([0, 3, 5, 10]); a = rng.choice([2, 3, 4, 9.8]); t = rng.choice([2, 3, 4, 5])
    x = v0 * t + 0.5 * a * t * t
    stem = (f"Starting at {v0} m/s, an object accelerates uniformly at {a} m/s\u00b2 for "
            f"{t} s. How far does it travel?")
    dis = [{"error": "dropped the \u00bd (v0t+at\u00b2)", "value": v0 * t + a * t * t},
           {"error": "forgot v0 term (\u00bdat\u00b2)", "value": 0.5 * a * t * t},
           {"error": "used t not t\u00b2 (v0t+\u00bdat)", "value": v0 * t + 0.5 * a * t},
           {"error": "vt only (v0t)", "value": v0 * t}]
    return sc("kinematics_disp", SEC, "Physics::Kinematics::Linear_Motion", stem, x, "m", dis)


@solver("newton_second", SEC, "Physics::Forces::Newtons_Laws")
def newton2(rng: random.Random):
    m = rng.choice([2, 3, 4, 5, 10]); a = rng.choice([x for x in [1.5, 2, 3, 4, 6] if x != m])  # m==a collapses a/m,m/a
    F = m * a
    stem = f"A net force accelerates a {m} kg object at {a} m/s\u00b2. What is the magnitude of the net force?"
    dis = [{"error": "divided (a/m)", "value": a / m},
           {"error": "added (m+a)", "value": m + a},
           {"error": "used weight instead (mg)", "value": m * G},
           {"error": "divided (m/a)", "value": m / a}]
    return sc("newton_second", SEC, "Physics::Forces::Newtons_Laws", stem, F, "N", dis)


@solver("incline_accel", SEC, "Physics::Forces::Inclined_Plane")
def incline(rng: random.Random):
    deg = rng.choice([10, 20, 30, 37, 53, 60])   # avoid 45° (sin=cos collapses a distractor)
    a = G * math.sin(math.radians(deg))
    stem = (f"A block slides down a frictionless incline angled at {deg}\u00b0 above the horizontal. "
            f"What is the magnitude of its acceleration? (g = 9.8 m/s\u00b2)")
    dis = [{"error": "used cos instead of sin", "value": G * math.cos(math.radians(deg))},
           {"error": "used tan", "value": G * math.tan(math.radians(deg))},
           {"error": "used g directly", "value": G},
           {"error": "used g\u00b7\u03b8 in radians", "value": G * math.radians(deg)}]
    return sc("incline_accel", SEC, "Physics::Forces::Inclined_Plane", stem, a, "m/s\u00b2", dis)


@solver("kinetic_energy", SEC, "Physics::Energy::Kinetic_Energy")
def ke(rng: random.Random):
    m = rng.choice([1, 2, 3, 4, 5, 10]); v = rng.choice([3, 4, 5, 6, 10])   # v=2 makes momentum mv == key
    E = 0.5 * m * v * v
    stem = f"What is the kinetic energy of a {m} kg object moving at {v} m/s?"
    dis = [{"error": "dropped the \u00bd (mv\u00b2)", "value": m * v * v},
           {"error": "used v not v\u00b2 (\u00bdmv)", "value": 0.5 * m * v},
           {"error": "momentum instead (mv)", "value": m * v},
           {"error": "used 2 not \u00bd (2mv\u00b2)", "value": 2 * m * v * v}]
    return sc("kinetic_energy", SEC, "Physics::Energy::Kinetic_Energy", stem, E, "J", dis)


@solver("work_done", SEC, "Physics::Energy::Work")
def work(rng: random.Random):
    F = rng.choice([10, 20, 25, 50, 100]); d = rng.choice([2, 3, 4, 5, 10]); deg = rng.choice([0, 30, 37, 60])
    W = F * d * math.cos(math.radians(deg))
    ang = "" if deg == 0 else f", directed {deg}\u00b0 from the direction of motion"
    stem = f"A constant {F} N force{ang} moves an object {d} m. How much work does the force do on the object?"
    dis = [{"error": "forgot cos\u03b8 (Fd)", "value": F * d},
           {"error": "used sin\u03b8", "value": F * d * math.sin(math.radians(deg))},
           {"error": "F/d", "value": F / d},
           {"error": "F+d", "value": F + d}]
    return sc("work_done", SEC, "Physics::Energy::Work", stem, W, "J", dis)


@solver("momentum_inelastic", SEC, "Physics::Momentum::Collisions")
def inelastic(rng: random.Random):
    m1 = rng.choice([1, 2, 3, 4]); v1 = rng.choice([2, 4, 6, 10])
    m2 = rng.choice([x for x in [1, 2, 3, 6, 8] if x != m1])   # m1==m2 collapses the "averaged" distractor
    vf = (m1 * v1) / (m1 + m2)
    stem = (f"A {m1} kg cart moving at {v1} m/s collides with and sticks to a stationary "
            f"{m2} kg cart. What is their common velocity just after the collision?")
    dis = [{"error": "forgot to add m2 mass (m1v1/m1)", "value": v1},
           {"error": "divided by m2 only", "value": (m1 * v1) / m2},
           {"error": "averaged the velocities", "value": v1 / 2},
           {"error": "summed masses in numerator", "value": ((m1 + m2) * v1) / (m1 + m2 + m2)}]
    return sc("momentum_inelastic", SEC, "Physics::Momentum::Collisions", stem, vf, "m/s", dis)


@solver("hydrostatic_pressure", SEC, "Physics::Fluids::Pressure")
def pressure(rng: random.Random):
    rho = rng.choice([1000, 1030, 13600, 800]); h = rng.choice([2, 5, 10, 0.76])
    P = rho * G * h
    stem = (f"What is the gauge pressure at a depth of {h} m in a fluid of density "
            f"{rho} kg/m\u00b3? (g = 9.8 m/s\u00b2)")
    dis = [{"error": "forgot g (\u03c1h)", "value": rho * h},
           {"error": "used g=10 rounding", "value": rho * 10 * h},
           {"error": "divided by g", "value": rho * h / G},
           {"error": "\u03c1 + gh", "value": rho + G * h}]
    return sc("hydrostatic_pressure", SEC, "Physics::Fluids::Pressure", stem, P, "Pa", dis)


@solver("buoyant_force", SEC, "Physics::Fluids::Buoyancy")
def buoyancy(rng: random.Random):
    rho = rng.choice([1000, 1030]); V = rng.choice([0.001, 0.002, 0.005, 0.01, 0.02])
    Fb = rho * V * G
    stem = (f"An object of volume {V} m\u00b3 is fully submerged in a fluid of density "
            f"{rho} kg/m\u00b3. What is the buoyant force on it? (g = 9.8 m/s\u00b2)")
    dis = [{"error": "forgot g (\u03c1V)", "value": rho * V},
           {"error": "divided by V", "value": rho * G / V},
           {"error": "used g=10", "value": rho * V * 10},
           {"error": "\u03c1V/g", "value": rho * V / G}]
    return sc("buoyant_force", SEC, "Physics::Fluids::Buoyancy", stem, Fb, "N", dis)


@solver("continuity", SEC, "Physics::Fluids::Continuity")
def continuity(rng: random.Random):
    A1 = rng.choice([4, 6, 8, 10]); v1 = rng.choice([1, 2, 3]); A2 = rng.choice([1, 2, 3])
    v2 = A1 * v1 / A2
    stem = (f"Incompressible fluid flows at {v1} m/s through a pipe of cross-sectional area "
            f"{A1} cm\u00b2. What is its speed where the pipe narrows to {A2} cm\u00b2?")
    dis = [{"error": "inverted areas (A2v1/A1)", "value": A2 * v1 / A1},
           {"error": "ignored area change (v1)", "value": v1},
           {"error": "added areas", "value": (A1 + A2) * v1 / A2},
           {"error": "used A1\u00b7A2", "value": A1 * A2 * v1}]
    return sc("continuity", SEC, "Physics::Fluids::Continuity", stem, v2, "m/s", dis)


@solver("ohms_law", SEC, "Physics::Circuits::Ohms_Law")
def ohm(rng: random.Random):
    I = rng.choice([0.5, 2, 3, 0.25, 1.5]); R = rng.choice([10, 20, 50, 100, 220])   # avoid I=1 (R/I, I²R = key)
    V = I * R
    stem = f"A current of {I} A flows through a {R} \u03a9 resistor. What is the voltage across it?"
    dis = [{"error": "divided (I/R)", "value": I / R},
           {"error": "divided (R/I)", "value": R / I},
           {"error": "used I\u00b2R (power)", "value": I * I * R},
           {"error": "added (I+R)", "value": I + R}]
    return sc("ohms_law", SEC, "Physics::Circuits::Ohms_Law", stem, V, "V", dis)


@solver("resistors_parallel", SEC, "Physics::Circuits::Resistors")
def parallel(rng: random.Random):
    R1 = rng.choice([2, 3, 4, 6, 10]); R2 = rng.choice([x for x in [2, 3, 6, 12, 5] if x != R1])  # R1==R2 collapses distractors
    Req = 1 / (1 / R1 + 1 / R2)
    stem = f"What is the equivalent resistance of a {R1} \u03a9 and a {R2} \u03a9 resistor connected in parallel?"
    dis = [{"error": "added them (series)", "value": R1 + R2},
           {"error": "averaged", "value": (R1 + R2) / 2},
           {"error": "summed reciprocals, forgot to invert", "value": 1 / R1 + 1 / R2},
           {"error": "product only (no sum)", "value": R1 * R2}]
    return sc("resistors_parallel", SEC, "Physics::Circuits::Resistors", stem, Req, "\u03a9", dis)


@solver("coulomb", SEC, "Physics::Electrostatics::Coulombs_Law")
def coulomb(rng: random.Random):
    q1 = rng.choice([1e-6, 2e-6, 3e-6]); q2 = rng.choice([1e-6, 2e-6, 4e-6]); r = rng.choice([0.1, 0.2, 0.5, 0.3])  # avoid r=1 (r,r²,r³ collapse)
    F = K_E * q1 * q2 / (r * r)
    stem = (f"Two point charges of {q1:.0e} C and {q2:.0e} C are separated by {r} m. "
            f"What is the magnitude of the electrostatic force between them? (k = 8.99\u00d710\u2079 N\u00b7m\u00b2/C\u00b2)")
    dis = [{"error": "used r not r\u00b2", "value": K_E * q1 * q2 / r},
           {"error": "forgot k", "value": q1 * q2 / (r * r)},
           {"error": "used r\u00b3", "value": K_E * q1 * q2 / (r ** 3)},
           {"error": "added charges", "value": K_E * (q1 + q2) / (r * r)}]
    return sc("coulomb", SEC, "Physics::Electrostatics::Coulombs_Law", stem, F, "N", dis, sig=2)


@solver("wave_speed", SEC, "Physics::Waves::Wave_Properties")
def wave(rng: random.Random):
    f = rng.choice([100, 256, 440, 500, 1000]); lam = rng.choice([0.5, 0.75, 1.0, 2.0])
    v = f * lam
    stem = f"A wave has frequency {f} Hz and wavelength {lam} m. What is its speed?"
    dis = [{"error": "divided (f/\u03bb)", "value": f / lam},
           {"error": "divided (\u03bb/f)", "value": lam / f},
           {"error": "added (f+\u03bb)", "value": f + lam},
           {"error": "used period (\u03bb/ (1/f))? off by f", "value": f * f * lam}]
    return sc("wave_speed", SEC, "Physics::Waves::Wave_Properties", stem, v, "m/s", dis)


@solver("thin_lens", SEC, "Physics::Optics::Lenses")
def lens(rng: random.Random):
    f = rng.choice([10, 15, 20, 25]); do = rng.choice([30, 40, 50, 60])
    di = 1 / (1 / f - 1 / do)
    stem = (f"An object is placed {do} cm from a thin converging lens of focal length {f} cm. "
            f"What is the image distance?")
    dis = [{"error": "added reciprocals (1/f = 1/do + 1/di sign flip)", "value": 1 / (1 / f + 1 / do)},
           {"error": "used f\u2212do", "value": f - do if f != do else f},
           {"error": "used f+do", "value": f + do},
           {"error": "took f as answer", "value": f}]
    return sc("thin_lens", SEC, "Physics::Optics::Lenses", stem, di, "cm", dis)


@solver("snell", SEC, "Physics::Optics::Refraction")
def snell(rng: random.Random):
    n1 = 1.0; n2 = rng.choice([1.33, 1.5, 1.52, 2.42]); th1 = rng.choice([20, 30, 40, 45, 60])
    s2 = n1 * math.sin(math.radians(th1)) / n2
    th2 = math.degrees(math.asin(max(-1.0, min(1.0, s2))))
    stem = (f"Light travels from air (n = 1.00) into a medium of index {n2} at an angle of "
            f"incidence of {th1}\u00b0. What is the angle of refraction?")
    dis = [{"error": "inverted indices (n2/n1)", "value": math.degrees(math.asin(max(-1, min(1, n2 * math.sin(math.radians(th1)) / n1)))) if n2 * math.sin(math.radians(th1)) / n1 <= 1 else th1},
           {"error": "no bending (\u03b81)", "value": th1},
           {"error": "used cos", "value": math.degrees(math.acos(max(-1, min(1, n1 * math.cos(math.radians(th1)) / n2))))},
           {"error": "multiplied angle by n2", "value": th1 / n2}]
    return sc("snell", SEC, "Physics::Optics::Refraction", stem, th2, "\u00b0", dis)


@solver("calorimetry", SEC, "Physics::Thermodynamics::Calorimetry")
def calor(rng: random.Random):
    m = rng.choice([50, 100, 200, 250, 500]); c = rng.choice([4.18, 0.90, 0.45, 2.0]); dT = rng.choice([5, 10, 20, 25, 40])
    Q = m * c * dT
    stem = (f"How much heat is required to raise the temperature of {m} g of a substance "
            f"(specific heat {c} J/g\u00b7\u00b0C) by {dT} \u00b0C?")
    dis = [{"error": "forgot mass", "value": c * dT},
           {"error": "forgot \u0394T", "value": m * c},
           {"error": "divided by c", "value": m * dT / c},
           {"error": "m+c\u00b7\u0394T", "value": m + c * dT}]
    return sc("calorimetry", SEC, "Physics::Thermodynamics::Calorimetry", stem, Q, "J", dis)


@solver("photon_energy", SEC, "Physics::Modern::Photons")
def photon(rng: random.Random):
    h = 6.626e-34; c = 3e8
    lam_nm = rng.choice([400, 500, 550, 650, 700])
    E = h * c / (lam_nm * 1e-9)
    stem = (f"What is the energy of a photon with wavelength {lam_nm} nm? "
            f"(h = 6.626\u00d710\u207b\u00b3\u2074 J\u00b7s, c = 3.0\u00d710\u2078 m/s)")
    dis = [{"error": "used \u03bb in nm (no 10\u207b\u2079)", "value": h * c / lam_nm},
           {"error": "E = h\u03bb", "value": h * lam_nm * 1e-9},
           {"error": "forgot c", "value": h / (lam_nm * 1e-9)},
           {"error": "used c/\u03bb only (no h)", "value": c / (lam_nm * 1e-9)}]
    return sc("photon_energy", SEC, "Physics::Modern::Photons", stem, E, "J", dis, sig=2)
