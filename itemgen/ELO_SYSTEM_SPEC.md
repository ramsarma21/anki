# MeerCAT Elo System — Atom-Level Spec (runtime scoring, sync, ladder)

> Companion to `itemgen/SPEC.md` (the item-generation build manual). This file specifies the **runtime scoring system** that lives in `rslib/src/confidence/` + `proto/anki/confidence.proto` + the Qt UI. Everything here is grounded in cited research; nothing is invented. When it disagrees with `SPEC.md §3`, **this file wins** for the Elo system, and `SPEC.md §3` is reconciled to point here.

## Terminology
- **θ (theta)** = a student's ability rating on a concept. **b** = an item's `skill_demand` (same scale as θ). (Chess Elo calls b the "opponent rating"; IRT calls it item "difficulty b" — we call it `skill_demand`.)
- **M** = Memory (Knowledge) rating of a student on a concept (fed by flashcards + S1 recall questions; caps at 1000 from flashcards). **R** = Reasoning rating (fed by S2–S4/CARS questions; up to 3000). **P** = **TOTAL proficiency** shown on the front page and used for skill-level determination.
- **RD** = rating deviation (uncertainty, one standard deviation) per Glicko. **τ (trust)** = how much we let an outcome move things, derived from RD.

## §0. Two non-negotiable principles

### 0.1 Harmony: questions and Elo share ONE scale (1000–3000)
An item's `skill_demand b` and a student's rating `θ` are the **same units**. The probability a student answers an item correctly is the **shifted (guessing-aware) logistic** ([Pelánek 2016, §"multiple choice"](https://www.fi.muni.cz/~xpelanek/publications/CAE-elo.pdf); [3PL guessing c-param](https://assess.com/irt-item-pseudo-guessing-parameter/)):
```
P(correct | θ, b, k) = 1/k + (1 − 1/k) · 1/(1 + 10^((b − θ)/S)),   S = 400, k = #options (4 ⇒ guess floor 0.25)
```
Because selection and updating both use this one function on one scale, "skill level of questions" (bands over `b`) and "skill level of Elo" (student `θ`/ladder) **cannot desync by construction**. Anything that could break this (mis-calibrated `b`, bank recalibration, id churn) is handled explicitly in §8–§9.

### 0.2 Robustness: state = deterministic replay of the synced event log
The Elo state is a **pure function of two append-only, already-synced logs**:
1. **memory log** = the Anki **revlog** (card reviews) — already synced by Anki.
2. **reasoning log** = the **question-outcome log** (each answered question: item id, skill, `b` used, correct, timestamp) — stored in synced collection config.
The cached per-concept state (`meercatProf:{bucket}`) is an **optimization only**; it can always be recomputed by replaying the logs. Therefore: **sync conflicts are resolved by recompute**, updates are **idempotent** (cursor-guarded), and no device can corrupt another's state. (This mirrors the existing `fold_all_memory_streams` cursor design, generalized.)

---

## §1. Research foundations (cited) → how each is used

- **Classic Elo** [Elo 1978; [Wikipedia: Elo](https://en.wikipedia.org/wiki/Elo_rating_system); Glickman "chance.pdf"]: `θ' = θ + K·(S − E)`, `E = 1/(1+10^((b−θ)/400))`, S∈{0,1}. → our base update.
- **K-factor schedule** [USCF `K = 800/(Ne + m)`; Elo K=16 masters/32 weaker]: higher when few games (provisional), lower when established. → decaying K (§4.2).
- **Rating floor** [USCF absolute floor 100 + personal floors]: ratings can't fall below a floor. → `ELO_FLOOR=600` global + per-concept personal floor (§8.6) so a bad streak never strands a student.
- **Provisional ratings** [USCF: established after ~20–26 games]: early ratings move fast, then stabilize. → provisional phase via high initial K + high RD (§4.2, §4.5).
- **Glicko RD** [[Glickman, glicko.pdf](https://www.glicko.net/glicko/glicko.pdf); [Wikipedia: Glicko](https://en.wikipedia.org/wiki/Glicko_Rating_System)]: RD = uncertainty (1 SD); **decreases with answers, increases with inactivity** (`RD = min(√(RD²+c²·Δt), 350)`); an outcome moves θ **less** when own RD is low or the item's `b` is uncertain. → uncertainty + inactivity handling, trust weighting, and the memory-weight decay in P (§4.5, §5).
- **Glicko-2 volatility σ** [[glicko2.pdf](https://www.glicko.net/glicko/glicko2.pdf), default σ=0.06, τ∈[0.3,1.2]]: models erratic vs consistent performance. → optional volatility guard against wild swings (§8.9); default off (simplicity), documented.
- **Education Elo + uncertainty function** [Pelánek 2016]: answer = student-vs-item match; `U(n)=a/(1+b·n)` decaying K. → the K schedule's research basis.
- **Multivariate M-Elo** [[Abdi et al. 2019, M-Elo, arXiv:1910.12581](https://doi.org/10.48550/arxiv.1910.12581); Pelánek §2.4]: per-concept student parameters + one global item `b`; a multi-concept item's expected score uses `λ̄ = Σ_l θ_l·ω_l`; **each tagged concept updates separately** `θ_j += c_ij·K·(correct − P)`. → our multi-concept (integration) updates (§4.6).
- **Guessing / 3PL** [3PL c-param; Pelánek shifted logistic]: MCQ has a `1/k` floor. → §0.1 formula; lucky guesses are absorbed because the *expected* score already includes the floor (§8.4).

---

## §2. Quantities (per concept/bucket; concept = leaf MileDown tag)
Persisted in `meercatProf:{bucket}` (synced config), schema v2:
```
BucketProficiencyState v2:
  memory_elo: f64            # M, [0,1000] display / [600,1000] internal; flashcards cap at 1000
  memory_rd: f64             # RD_M
  reasoning_elo: f64         # R, [600,3000]
  reasoning_rd: f64          # RD_R
  reasoning_answered: i64    # n_R  (S2–S4/CARS question count)
  knowledge_answered: i64    # n_K  (S1 recall question count; also feeds M above cap)
  review_matches: i64        # flashcard reviews folded
  last_revlog_id: i64        # idempotency cursor for the memory log
  last_outcome_seq: i64      # idempotency cursor for the reasoning log
  last_practiced_ms: i64     # for inactivity RD growth + decay
  schema_version: u32 = 2
```
Derived (not stored; computed on read): **P (TOTAL)**, **ladder rung**, **trust τ**. Overall/topic proficiency rolls up per axis via the existing weighted-mean in `mod.rs`.

---

## §3. Scales + the harmony contract
- One scale, `[ELO_FLOOR=600, PERFECT_ELO=3000]`, baseline 1000.
- Item `skill_demand b` (from the vetted bank, calibrated in `SPEC.md §11–§12`) is on this scale. **Five item tiers ↔ five student rungs (L1..L5), aligned 1:1** — the 230's four labels + one beyond-MCAT tier: **L1=1500 (Easy), L2=1850 (Moderate), L3=2200 (Difficult), L4=2550 (Expert), L5=2800 (beyond-MCAT/overprepare, `SPEC §16`; no L6, no CARS at L5)**.
- **Harmony invariants (asserted in tests, §12):**
  1. Selection serves an item of band `b` to a student iff their axis rating is in that rung's range (§6) — same scale.
  2. Updating uses the *same* `b` that selection used and that is stored in the outcome log.
  3. If calibration changes an item's `b` (new bank version), **past outcomes keep the `b` recorded at answer time** (stored in the log), so replay is stable; only future answers use the new `b` (§8.8).
  4. Item ids are **stable across bank versions** (`stable_id` hash of concept+model+bound-slots) so the seen-gate and outcome history map correctly (§8.8).

---

## §4. Update equations (atom-level)

### 4.1 Expected score (guessing-aware)
`expected(θ, b, k) = 1/k + (1 − 1/k)/(1 + 10^((b − θ)/400))`. For flashcards (no options) use `k→∞` ⇒ plain logistic `1/(1+10^((b−θ)/400))`.

### 4.2 K-factor (decaying, provisional-aware) — research-grounded
`question_k(n, rd) = clamp( BASE · (rd/RD0) , K_Q_MIN, K_Q_PROVISIONAL )` where `BASE=32`, `RD0=350`, `K_Q_MIN=16`, `K_Q_PROVISIONAL=48`. This realizes both USCF "high-K-when-few-games" (RD high early) and Glicko "move less when confident" (RD low late). Equivalent closed form kept from current code as a fallback: `max(16, 48 − 8·n)`. Memory K: `K_MEM=8` (flashcards move M gently).

### 4.3 Memory review (flashcards → M only; capped at 1000)
On each new revlog row (ease∈1..4), `grade = {Again:0.0, Hard:0.33, Good:0.67, Easy:1.0}`:
```
delta = K_MEM · (grade − expected(M, MEMORY_CAP=1000, ∞))
M = (M + delta).min(max(M, 1000)) if delta>0 else (M + delta).max(ELO_FLOOR)   # flashcards can't push M above 1000
RD_M = shrink(RD_M)        # §4.5
review_matches += 1; last_revlog_id = row.id   # idempotent cursor
```

### 4.4 Question outcome (route by skill)
Given an answered item `(id, skill, b, k, correct, ts)` newer than `last_outcome_seq`:
```
if skill == "S1":   axis = M   (knowledge; may exceed 1000 via questions), n = knowledge_answered, rd = RD_M
else:               axis = R   (S2/S3/S4/CARS),                            n = reasoning_answered, rd = RD_R
E = expected(axis, b, k)
axis = clamp(axis + question_k(n, rd)·τ_item·(correct − E), ELO_FLOOR, PERFECT_ELO)   # τ_item = item calibration trust (SPEC §12.3)
n += 1; rd = shrink(rd); last_outcome_seq = seq; last_practiced_ms = ts
```
Note: S1 questions can lift M **above** 1000 (real recall proof), even though flashcards alone cannot — matches the design ("flashcards get you to a 1000 baseline; questions take you higher").

### 4.5 RD dynamics (Glicko-style) — uncertainty, inactivity
- Init: `RD=350` (Glicko default). Floor `RD_MIN=30`.
- Shrink after an answer: `shrink(rd) = max(RD_MIN, rd·0.97)` (monotone decrease; ~ Glicko "games decrease RD").
- Grow on inactivity: on read, `rd = min(350, sqrt(rd² + C_RD²·days_inactive))`, `C_RD` chosen so RD returns to ~350 after ~365 idle days (`C_RD² = (350²−RD_MIN²)/365`). ([Glicko RD growth](https://www.glicko.net/glicko/glicko.pdf)).
- Uses of RD: (a) K-factor (§4.2), (b) trust `τ = 1 − rd/350 ∈ [0,~0.91]` for P weighting (§5) and provisional display, (c) 95% CI shown as `θ ± 1.96·rd`.

### 4.6 Multi-concept (integration) items (M-Elo)
An item tags concepts `{1..L}` with weights `ω_l` (default equal). Expected uses the weighted mean ability `θ̄ = Σ ω_l·axis_l`; then **each** tagged concept updates separately ([M-Elo]):
```
for l in tagged: axis_l += c·question_k(n_l, rd_l)·τ_item·(correct − expected(θ̄, b, k))
```
`c=1` for the primary concept, `c=ω_l` for partners (bounded ≤1). A miss dents all tagged concepts; a win lifts all — proportional to weight.

### 4.7 Decay of the rating itself (gentle, encouraging) — separate from RD
Keep the existing mild decay so long-unpracticed ratings ease off then recover: after `DECAY_GRACE_DAYS=10`, subtract `min(DECAY_MAX=120, DECAY_PER_DAY=1.5·(days−grace))`, floored at `DECAY_FLOOR=1000`, applied to both M and R on read. (RD growth handles *uncertainty*; this handles the *encouraging nudge*. Both are documented; decay never drops below 1000 so it's never punishing.)

---

## §5. TOTAL proficiency P (front page + skill determination)
P blends M and R by **reasoning-evidence weighting**: the reasoning weight grows with the number of reasoning questions answered.
```
w_R = n_R / (n_R + P_HALF) ;  w_M = 1 − w_R        (P_HALF = 25)
P   = w_M · M + w_R · R      # clamped [600, 3000]
```
Why count, not inverse-RD: flashcard reviews flood the memory axis with data, driving RD_M to its floor, so an inverse-variance blend would let memory dominate P *forever*. Weighting by reasoning **count** is what makes P become question-driven no matter how many flashcards were done — matching "after a while it's just questions." (RD is still used for the K-factor and inactivity, §4; it just doesn't set the P blend.)
Behavior:
- **Early (few questions):** `n_R` small ⇒ `w_R→0` ⇒ **P ≈ M (≤1000)** — memory bootstraps the front-page number so a new student isn't stuck at the floor.
- **Later (many questions):** `n_R` large ⇒ `w_R→1` ⇒ **P ≈ R (→3000)** — memory's weight fades; P is reasoning-driven.
- **Only memory** (no questions) ⇒ P = M; **only reasoning** ⇒ P = R; **neither** ⇒ no value.
Worked example (user's case): M=200, R=1400, many questions ⇒ w_R≈1 ⇒ P≈1400 (a low rung by total); and independently the **memory gate** (M=200 < 800) caps the ladder at L1 (§6). Both agree: the student stays at L1. Nothing lets a lopsided profile over-promote.

---

## §6. Skill ladder (driven by P, gated by components) — no wrong-leveling
`current_level = min( level_from_total(P), component_cap(M, R) )`.

### 6.1 `level_from_total(P)` — TOTAL thresholds
Promote a rung when P crosses (Core sits ~200 below rating for ~76% success, [Wilson 2019]): **L2 ≥ 2000, L3 ≥ 2300, L4 ≥ 2550, L5 ≥ 2800**. Below 2000 ⇒ L1. (Five rungs; L5 is the top.)

### 6.2 `component_cap(M, R)` — per-level eligibility gates (the safety net)
Highest level whose **both** floors are met:
| Level | Memory floor `M_floor` | Reasoning floor `R_floor` |
| --- | --- | --- |
| L1 | — | — |
| L2 | **800** | 1600 |
| L3 | 850 | 1950 |
| L4 | 920 | 2300 |
| L5 | 1000 | 2650 |
(Represented as arrays in `config`, tunable; these are the exact values in `proficiency.rs`.) Memory floors rise slowly and hit the 1000 cap at **L5** (top rung ⇒ memory fully maxed, consistent with the readiness gate); reasoning floors rise steeply (higher levels are gated by reasoning — "later it's just questions"). **Example:** for **L2 you need M ≥ 800 (80%) and R ≥ 1600** — matches "80% on memory and a good-enough R score."

### 6.3 Promotion/demotion + hysteresis
- Promote to N iff `P ≥ P_thresh(N)` AND `M ≥ M_floor(N)` AND `R ≥ R_floor(N)`.
- Demote to N−1 only if the driving quantity falls below its threshold minus `LADDER_HYSTERESIS=75` (prevents flapping). Rating decay (§4.7) can nudge a gentle demotion; recovers on return.

### 6.4 Selection at the current rung (Core/Stretch/Review)
Per axis, fill test slots: **70% Core** (items with `b` in the current rung's band), **20% Stretch** (rung+1 preview), **10% Review** (rung−1). Winning Stretch raises the axis rating past the next threshold → auto-promote (the ladder climbs itself). Extends existing `role_for_slot`/`target_tier_for_role`.

---

## §7. No student left behind, none in the wrong level (guarantees)
- **Can't be over-promoted:** component gates (§6.2) cap the rung at the level justified by the *weakest* required component — a huge reasoning score with weak memory (or vice versa) is held back.
- **Can't be stranded (always a path up):** when a gate holds you, the runtime **explicitly targets the weak component** — if memory-gated, it surfaces more flashcards for that concept; if reasoning-gated, more at-rung questions — so there is always a concrete action that lifts the blocking component. The dashboard names the blocker ("Reach 800 memory to unlock Level 2").
- **Can't be tanked:** the rating floor (§8.6) + gentle-only decay (never below 1000) mean a bad streak never buries a student.
- **Cold start isn't stuck:** provisional high-K + high-RD (§8.1) move a new student quickly to their true level.

---

## §8. Edge cases (exhaustive, each with the handling)
1. **Cold start (no data):** M=R=1000 baseline, RD=350 (max uncertainty), rung L1. First answers move fast (high K via high RD). P≈1000 initially.
2. **Flashcards only, no questions ever:** M climbs to ≤1000, R stays baseline with huge RD ⇒ w_R≈0 ⇒ **P≈M (≤1000)**; ladder capped where memory-only allows (≤ the level whose `R_floor` you can't meet) — typically L1/L2 region. Correct: you can't reach exam-ready on flashcards alone.
3. **Lopsided high-R low-M (the user's case) / high-M low-R:** component_cap holds the rung; §7 targets the weak axis. No over-promotion.
4. **Guessing on MCQ:** the shifted-logistic `expected` already includes the `1/k` floor, so a low-ability correct on a hard item yields `K·(1 − (~0.25))` — a real but bounded gain; a lucky guess on an at-level item barely moves you because `E` was already ~0.5–0.76. Optional extra guard (§8.9). Research: [3PL c-param], [Pelánek shifted logistic].
5. **Inactivity:** RD grows (§4.5) so the next answer counts more (re-acquire signal fast); rating decays gently (§4.7); both recover on return.
6. **Rating floor:** global `ELO_FLOOR=600`; **personal floor** = `min(1000, 600 + 4·wins_at_or_above_rung)` (USCF-style anti-tank), so demonstrated ability can't fully evaporate.
7. **First exposure to a flashcard:** the first review is ground-zero (no prior); it's recorded like any review, but because M starts at 1000 baseline and flashcards can't exceed 1000, early "Again/Hard" correctly *lower* M (poor memory shows), preventing upward skew. (Matches "initial not-knowing must count.")
8. **Bank recalibration / new item `b`:** each outcome stores the `b` used at answer time; replay uses historical `b`; only new answers use new `b`. Item ids are stable (`stable_id`), so seen-gate + history stay aligned. No desync (§3 invariants 3–4).
9. **Erratic performance (volatility):** optional Glicko-2 volatility σ can widen RD after upset streaks to avoid locking in a fluke; default off, documented, behind a flag.
10. **Repeated/seen items:** the seen-gate + freshness stamp (`QUESTION_SEEN_KEY`) prevent re-serving; if a duplicate outcome arrives (sync), the `last_outcome_seq`/id cursor makes replay idempotent (no double-count).
11. **Multi-device concurrent answers:** both append to the synced outcome log; on merge, replay the union in timestamp+seq order (idempotent) → deterministic state regardless of device order (§9).
12. **Clock skew across devices:** order the reasoning log by a monotonic `(seq, timestamp)`; ties broken by item id; decay/RD-growth use `max(0, now − last_practiced_ms)` clamped ≥ 0 so backward clocks don't inflate.

---

## §9. Sync + robustness (the harmony's guarantee across devices)
- **Source of truth = two synced logs:** revlog (Anki-synced) + the reasoning outcome log (in `meercatTests`/a dedicated synced config key, append-only, each entry `{seq, item_id, skill, b, k, correct, ts, concepts}`).
- **Cached state is derivable:** `meercatProf:{bucket}` is a memoized fold; `recompute(bucket)` replays both logs from scratch → identical state. A dedicated `just`/debug action forces full recompute.
- **Idempotency:** every fold advances a cursor (`last_revlog_id`, `last_outcome_seq`); re-applying a synced batch is a no-op past the cursor.
- **Conflict resolution:** if two devices wrote divergent cached state, **discard cache and recompute from the merged logs** (logs merge cleanly because append-only + unique seq/id). Never last-writer-wins on the rating itself.
- **Determinism:** replay order = `(seq, ts, item_id)`; all math is pure f64 with fixed constants ⇒ same inputs → same P/rung on every device. (Test §12.)
- **Bank consistency across devices:** the vetted bank (`mcat_questions.json`) ships in the app binary, versioned by `bank_schema_version`; all devices on the same app version have identical items + `b`. Outcomes store historical `b` so a device on an older bank still replays correctly.
- **Schema migration:** v1 (single blended `elo`) → v2: set `memory_elo = min(elo,1000)`, then **recompute** M from revlog and R from the reasoning log (route S1→M, else→R); write v2. Idempotent; safe to re-run.

---

## §10. Mapping to code (concrete; see `SPEC.md §18` for the full refactor)
- `proficiency.rs`: replace `BucketProficiencyState` with the §2 v2 struct; `apply_memory_review`→M; `apply_question(skill,b,k,correct)`→routes M/R; add `shrink`/RD-growth; `bucket_proficiency` returns M,R,P,rung,τ; add `recompute(bucket)`; migration.
- `mod.rs`: `mastery_gate` = both M≥2400-equivalent? No — readiness uses R≥2400 AND M≥1000 (memory maxed) per the gates; headline `performance` = P (§5). Ladder rung computed here for UI.
- `confidence.proto`: `Question.skill`, `Question.k_options`; `RecordQuestionOutcomeRequest.skill`, `.b_used`, `.k_options`; `ConceptStat`/`SubconceptStat` gain `memory_elo,reasoning_elo,total_elo,rung,memory_rd,reasoning_rd,has_*`; `QuestionOutcome` gains `total_elo, rung, updated_axis`.
- Qt: `practice_test.py` sends `skill,b_used,k_options`; `dashboard.py` shows **P** headline + rung ("Reasoning path: Level 4/5") + the blocker hint (§7); `_elo_info_html` explains M/R/P + decay + ladder.

---

## §11. Constants (in `rslib` config / `config.py` mirror)
`S=400, ELO_BASELINE=1000, ELO_FLOOR=600, MEMORY_CAP=1000, PERFECT_ELO=3000, K_MEM=8, BASE_Q_K=32, K_Q_MIN=16, K_Q_PROVISIONAL=48, RD0=350, RD_MIN=30, RD_SHRINK=0.97, C_RD²=(350²−30²)/365, DECAY_GRACE_DAYS=10, DECAY_PER_DAY=1.5, DECAY_MAX=120, DECAY_FLOOR=1000, P_HALF=25 (reasoning-evidence weight for the TOTAL blend), bands(L1..L5)=[1500,1850,2200,2550,2800], P_thresh(L2..L5)=[2000,2300,2550,2800], M_floor(L1..L5)=[0,800,850,920,1000], R_floor(L1..L5)=[0,1600,1950,2300,2650], mix=70/20/10`. (All five-element/four-element arrays match `proficiency.rs` exactly.)

## §12. Verification (property tests; `tests/`)
- **Replay determinism:** shuffle the outcome log order → identical P/rung (order-independent up to (seq,ts,id)).
- **Idempotency:** applying the same synced batch twice = once.
- **Harmony:** for random students+items, the item selected for a rung has `b` in that rung's band; the update uses that same `b`.
- **Gate correctness:** a lopsided profile (high R, M<800) never reaches L2 (the user's invariant).
- **Guessing:** low-θ students don't systematically climb from random guessing (Monte Carlo: expected drift ≈ 0).
- **No-strand:** from any gated state there exists a study action (flashcards or questions) that raises the blocking component and unlocks the next rung.
- **Migration:** v1→v2 recompute equals a from-scratch replay.
