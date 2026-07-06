// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Proficiency channel — the two-Elo scoring model (see itemgen/ELO_SYSTEM_SPEC.md).
//!
//! Every concept (leaf tag) carries TWO independent Elo ratings on one shared
//! 1000-3000 scale, plus a Glicko-style rating deviation (RD) per axis:
//!   * MEMORY (Knowledge, SIRS S1): fed by flashcard reviews (each a match vs a
//!     fixed 1000 opponent, capped at 1000 — flashcards alone asymptote to the
//!     baseline and early lapses start a concept low) PLUS S1 recall questions
//!     (which CAN push it above 1000).
//!   * REASONING (SIRS S2-S4 / CARS): fed ONLY by application/reasoning
//!     questions, uncapped toward 3000. Flashcards never move it.
//!
//! The front-page TOTAL proficiency P is an evidence-weighted blend of the two:
//! early it is memory (few questions), and it becomes reasoning-dominated as
//! questions accumulate (`w_r = n_r/(n_r+P_HALF)`), i.e. "after a while it's
//! just questions." The skill ladder rung is driven by P but capped by
//! per-component eligibility floors, so a lopsided profile (e.g. high reasoning
//! with weak memory) can never over-promote.
//!
//! Research grounding (cited in ELO_SYSTEM_SPEC.md): classic Elo update +
//! K-factor (Elo/USCF), guessing-aware expected score for MCQ (shifted logistic
//! / 3PL, k options), RD for uncertainty + inactivity (Glicko/Glicko-2),
//! education-Elo (Pelanek), and multi-concept M-Elo (each tagged concept
//! updates independently).
//!
//! Robustness: state is a deterministic replay of the synced logs (the native
//! revlog for memory + the question-outcome history for reasoning); the cached
//! per-bucket config is an optimization, folded idempotently via cursors so
//! sync conflicts resolve by recompute. All MCAT items are multiple choice.

use rusqlite::params;
use serde::Deserialize;
use serde::Serialize;

use crate::prelude::*;

/// Baseline / provisional Elo and the ceiling of the flashcard (memory) stream.
const ELO_BASELINE: f64 = 1000.0;
/// Ground-zero / soft floor.
const ELO_FLOOR: f64 = 600.0;
/// Flashcards (memory stream) can lift memory up to here but never above; only
/// questions (S1 recall or reasoning) break past it.
const MEMORY_CAP: f64 = ELO_BASELINE;
/// Perfect (asymptotic) rating.
const PERFECT_ELO: f64 = 3000.0;
/// Step size for a single flashcard-review "match" (memory stream).
const K_MEM: f64 = 8.0;
/// Elo divisor (standard 400-point scale).
const ELO_SCALE: f64 = 400.0;
/// Rating of the reference item that proficiency (0-100) is reported against,
/// so the percentage stays interpretable; chosen so mastery (~2400) reads ~85%.
const REFERENCE_RATING: f64 = 2100.0;
/// Elo at/above which the REASONING leg is exam-ready — the objective leg of
/// the dual-mastery gate.
pub(super) const MASTERY_ELO: f64 = 2400.0;
/// Default number of questions in a generated test.
const DEFAULT_TEST_LEN: usize = 10;
/// Questions drawn per concept bucket in a single test.
const PER_BUCKET: usize = 2;

// --- Question K-factor + RD (Glicko-style uncertainty) ---
/// Max question step (provisional / high RD).
const K_Q_MAX: f64 = 48.0;
/// Min question step (well practiced / low RD).
const K_Q_MIN: f64 = 16.0;
/// Initial / maximum rating deviation.
const RD0: f64 = 350.0;
/// Floor of the rating deviation.
const RD_MIN: f64 = 30.0;
/// Multiplicative RD shrink per answered match (games decrease RD).
const RD_SHRINK: f64 = 0.97;
/// RD regrowth constant so an idle rating's RD returns to ~RD0 after ~365 idle
/// days (inactivity increases uncertainty, Glicko).
const C_RD2: f64 = (RD0 * RD0 - RD_MIN * RD_MIN) / 365.0;
/// Reasoning questions answered at which reasoning reaches 50% of the TOTAL
/// blend weight (evidence accumulation on the reasoning axis).
const P_HALF: f64 = 25.0;

// --- Idle Elo decay (mild, encouraging; separate from RD growth) ---
const DECAY_GRACE_DAYS: f64 = 10.0;
const DECAY_PER_DAY: f64 = 1.5;
const DECAY_MAX: f64 = 120.0;
const DECAY_FLOOR: f64 = ELO_BASELINE;

// --- Skill ladder (skill-demand bands + TOTAL thresholds + component floors) ---
// FIVE item tiers ↔ FIVE student rungs (L1..L5), aligned 1:1 (no L6):
//   L1 Easy 1500 | L2 Moderate 1850 | L3 Difficult 2200 | L4 Expert 2550
//   L5 beyond-MCAT/overprepare 2800 (the 230's 4 labels + one harder tier).
/// Item skill-demand `b` for bank tiers 1..5 (L1..L5), on the 1000-3000 scale.
/// Tier 5 (beyond-MCAT) is populated only by concept-matched, verified harder
/// external items (SPEC §16); CARS has no tier 5.
const BANDS: [f64; 5] = [1500.0, 1850.0, 2200.0, 2550.0, 2800.0];
/// TOTAL proficiency P at/above which the learner is promoted to rung 2..5.
const RUNG_THRESHOLDS: [f64; 4] = [2000.0, 2300.0, 2550.0, 2800.0];
/// Per-rung Memory eligibility floor (index = rung-1; L1 ungated; L5 maxed).
const M_FLOOR: [f64; 5] = [0.0, 800.0, 850.0, 920.0, 1000.0];
/// Per-rung Reasoning eligibility floor (index = rung-1; L1 ungated).
const R_FLOOR: [f64; 5] = [0.0, 1600.0, 1950.0, 2300.0, 2650.0];

/// Item skill-demand `b` for a legacy bank difficulty band 1..5.
fn band_skill_demand(difficulty: u32) -> f64 {
    BANDS[(difficulty.clamp(1, 5) - 1) as usize]
}

/// Conceptual level label nearest an Elo, so a rating reads as the level the
/// student is operating at.
pub(super) fn elo_level_label(elo: f64) -> &'static str {
    if elo < 1400.0 {
        "Recall"
    } else if elo < 1800.0 {
        "Comprehension"
    } else if elo < 2200.0 {
        "Application"
    } else if elo < 2600.0 {
        "Analysis"
    } else {
        "Evaluation"
    }
}

/// Guessing-aware logistic expected score of `ability` vs `opponent`. For a
/// multiple-choice item with `k` options the probability floors at 1/k (shifted
/// logistic / 3PL); pass `k = 0` (or 1) for no guessing (flashcard reviews).
fn expected(ability: f64, opponent: f64, k: u32) -> f64 {
    let base = 1.0 / (1.0 + 10f64.powf((opponent - ability) / ELO_SCALE));
    if k >= 2 {
        let g = 1.0 / k as f64;
        g + (1.0 - g) * base
    } else {
        base
    }
}

/// Idle decay applied to a stored ability given last-practiced time and now.
/// Mild, capped drift toward the baseline (never below it); reasoning ratings
/// above 1000 ease off when unpracticed, memory (<=1000) is untouched.
fn decay_elo(elo: f64, last_practiced_ms: i64, now_ms: i64) -> f64 {
    if last_practiced_ms <= 0 || now_ms <= last_practiced_ms {
        return elo;
    }
    let idle_days = (now_ms - last_practiced_ms) as f64 / 86_400_000.0 - DECAY_GRACE_DAYS;
    if idle_days <= 0.0 {
        return elo;
    }
    let decayable = (elo - DECAY_FLOOR).max(0.0);
    let loss = (DECAY_PER_DAY * idle_days).min(DECAY_MAX).min(decayable);
    elo - loss
}

/// A rating deviation, initialised to RD0 when unset (0 in legacy/new state).
fn rd_or_init(rd: f64) -> f64 {
    if rd <= 0.0 {
        RD0
    } else {
        rd
    }
}

/// Question step size from the current RD: high RD (provisional/idle) moves
/// fast, low RD (well practiced) barely moves.
fn question_k(rd: f64) -> f64 {
    (K_Q_MAX * rd / RD0).clamp(K_Q_MIN, K_Q_MAX)
}

/// RD after one answered match (monotone decrease, floored).
fn shrink_rd(rd: f64) -> f64 {
    (rd_or_init(rd) * RD_SHRINK).max(RD_MIN)
}

/// RD after `idle_days` of inactivity (monotone increase toward RD0).
fn grow_rd(rd: f64, idle_days: f64) -> f64 {
    if idle_days <= 0.0 {
        rd_or_init(rd)
    } else {
        (rd_or_init(rd) * rd_or_init(rd) + C_RD2 * idle_days)
            .sqrt()
            .min(RD0)
    }
}

/// Outcome (0..1) of one flashcard review from its 1-4 ease grade:
/// Again=0, Hard=0.33, Good=0.67, Easy=1.0.
fn grade_to_outcome(ease: u8) -> f64 {
    match ease {
        1 => 0.0,
        2 => 0.33,
        3 => 0.67,
        _ => 1.0,
    }
}

/// Apply one flashcard-review match (memory stream) vs the fixed MEMORY_CAP
/// opponent: a good review lifts memory only up to MEMORY_CAP (never above a
/// higher question-earned memory), a failed one always pulls down (floored).
fn apply_memory_review(elo: f64, ease: u8) -> f64 {
    let delta = K_MEM * (grade_to_outcome(ease) - expected(elo, MEMORY_CAP, 0));
    if delta > 0.0 {
        (elo + delta).min(elo.max(MEMORY_CAP))
    } else {
        (elo + delta).max(ELO_FLOOR)
    }
}

/// Apply one answered-question match vs skill-demand `b` (k options), stepping
/// by the RD-scaled K and clamping to the scale.
fn apply_question(elo: f64, rd: f64, b: f64, k: u32, correct: bool) -> f64 {
    let outcome = if correct { 1.0 } else { 0.0 };
    let stepped = elo + question_k(rd) * (outcome - expected(elo, b, k));
    stepped.clamp(ELO_FLOOR, PERFECT_ELO)
}

/// Evidence-weighted TOTAL proficiency P from the memory (M) and reasoning (R)
/// legs. Reasoning's weight grows with the number of reasoning questions so P
/// starts memory-driven and becomes reasoning-driven with practice.
fn blend_total(m: f64, r: f64, reasoning_answered: i64) -> f64 {
    let w_r = reasoning_answered as f64 / (reasoning_answered as f64 + P_HALF);
    ((1.0 - w_r) * m + w_r * r).clamp(ELO_FLOOR, PERFECT_ELO)
}

/// Ladder rung (1..5) from TOTAL P alone (before component gating).
fn level_from_total(p: f64) -> u32 {
    let mut rung = 1u32;
    for (i, &t) in RUNG_THRESHOLDS.iter().enumerate() {
        if p >= t {
            rung = i as u32 + 2;
        }
    }
    rung
}

/// Highest rung (1..5) whose BOTH component floors (memory + reasoning) are met.
fn component_cap(m: f64, r: f64) -> u32 {
    let mut cap = 1u32;
    for rung in 2..=5u32 {
        let idx = (rung - 1) as usize;
        if m >= M_FLOOR[idx] && r >= R_FLOOR[idx] {
            cap = rung;
        } else {
            break;
        }
    }
    cap
}

/// Current skill-ladder rung: TOTAL-driven but capped by the per-component
/// eligibility floors, so a lopsided profile can't over-promote.
fn ladder_rung(p: f64, m: f64, r: f64) -> u32 {
    level_from_total(p).min(component_cap(m, r))
}

/// One question in the embedded bank. All items are multiple choice.
#[derive(Deserialize)]
struct SeedQuestion {
    #[serde(default)]
    id: Option<i64>,
    #[serde(default)]
    subject: String,
    topic: String,
    #[serde(default)]
    subconcept: String,
    /// Legacy difficulty band 1..5 (used to derive skill-demand when an item
    /// carries no explicit `skill_demand`).
    difficulty: u32,
    stem: String,
    choices: Vec<SeedChoice>,
    correct_index: u32,
    /// SIRS/CARS skill this item exercises. "S1" routes to Memory; anything
    /// else (or empty => "S2") routes to Reasoning.
    #[serde(default)]
    skill: String,
    /// Explicit skill-demand `b` on the 1000-3000 scale (vetted items). 0 =>
    /// derive from the difficulty band.
    #[serde(default)]
    skill_demand: f64,
    /// Multi-concept unlock gate: full `tag:` concept keys this item requires to
    /// ALL have been seen in flashcards before it may appear. Empty (single-
    /// concept) => no extra gate beyond the primary bucket being seen.
    #[serde(default)]
    concepts: Vec<String>,
    /// Provenance: "" / "curated" for human-authored items; "ai_solver" for
    /// solver-verified AI-generated items (surfaced with an "AI-generated" badge).
    #[serde(default)]
    source: String,
}

#[derive(Deserialize)]
struct SeedChoice {
    text: String,
}

static QUESTION_BANK_JSON: &str = include_str!("mcat_questions.json");

fn load_bank() -> Vec<SeedQuestion> {
    serde_json::from_str(QUESTION_BANK_JSON).expect("embedded question bank is valid JSON")
}

/// The effective skill-demand `b` of a bank item (explicit, else derived).
fn seed_skill_demand(q: &SeedQuestion) -> f64 {
    if q.skill_demand > 0.0 {
        q.skill_demand
    } else {
        band_skill_demand(q.difficulty)
    }
}

/// The effective skill tag of a bank item ("S2" reasoning by default).
fn seed_skill(q: &SeedQuestion) -> String {
    if q.skill.is_empty() {
        "S2".to_string()
    } else {
        q.skill.clone()
    }
}

/// Whether a skill tag routes to the Memory (Knowledge) axis rather than
/// Reasoning. Only S1 (recall) feeds memory.
fn is_knowledge_skill(skill: &str) -> bool {
    skill == "S1"
}

/// Normalize a topic label so bank topics match collection concept leaves.
fn normalize_topic(s: &str) -> String {
    s.replace(['_', '-'], " ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

/// Derived proficiency for one concept bucket (the two Elos + the TOTAL P).
#[derive(Debug, Default, Clone, Copy)]
pub(super) struct ProficiencyStat {
    /// Estimated accuracy at reference difficulty, 0-100 (from TOTAL P).
    pub proficiency: f64,
    /// TOTAL proficiency P (~600..3000) — the headline number and the value
    /// aggregated for the dashboard "Proficiency Elo".
    pub elo: f64,
    /// Memory (Knowledge) leg.
    pub memory_elo: f64,
    /// Reasoning leg.
    pub reasoning_elo: f64,
    /// Total questions answered (knowledge + reasoning).
    pub answered: i64,
    pub knowledge_answered: i64,
    pub reasoning_answered: i64,
    /// Memory has data (flashcard reviews or S1 questions).
    pub has_memory_elo: bool,
    /// Reasoning has data (>=1 reasoning question).
    pub has_reasoning: bool,
    /// Skill-ladder rung 1..5 (0 when no data).
    pub rung: u32,
    /// Next skill band we'd probe (adaptive escalation), 1..5.
    pub next_difficulty: u32,
    /// False until any objective data exists.
    pub has_value: bool,
}

/// Convert an Elo ability into the interpretable proficiency percentage.
pub(super) fn proficiency_from_elo(elo: f64) -> f64 {
    (100.0 * expected(elo, REFERENCE_RATING, 0)).clamp(0.0, 100.0)
}

/// Skill-ladder rung (1..5) for a rolled-up topic: TOTAL-driven, component
/// gated. Exposed for the dashboard rollup.
pub(super) fn rung_for(total: f64, memory: f64, reasoning: f64) -> u32 {
    ladder_rung(total, memory, reasoning)
}

/// Per-bucket proficiency state (schema v2), persisted in synced config.
#[derive(Serialize, Deserialize, Default, Clone, Copy)]
struct BucketProficiencyState {
    /// Memory (Knowledge) Elo.
    #[serde(default)]
    memory_elo: f64,
    /// Memory rating deviation.
    #[serde(default)]
    memory_rd: f64,
    /// Reasoning Elo.
    #[serde(default)]
    reasoning_elo: f64,
    /// Reasoning rating deviation.
    #[serde(default)]
    reasoning_rd: f64,
    /// Reasoning questions answered (S2-S4/CARS).
    #[serde(default)]
    reasoning_answered: i64,
    /// Knowledge (S1) questions answered.
    #[serde(default)]
    knowledge_answered: i64,
    /// Flashcard reviews folded into memory.
    #[serde(default)]
    review_matches: i64,
    /// Highest revlog id already folded (memory-stream cursor).
    #[serde(default)]
    last_revlog_id: i64,
    /// Unix-ms of the most recent match, for idle decay + RD growth.
    #[serde(default)]
    last_practiced_ms: i64,
    /// Schema version (2 = two-Elo).
    #[serde(default)]
    schema_version: u32,
    /// Legacy v1 single blended Elo (migrated away).
    #[serde(default)]
    elo: f64,
    /// Legacy v1 answered count (migrated away).
    #[serde(default)]
    answered: i64,
}

impl BucketProficiencyState {
    /// Migrate a v1 (single blended Elo) state to v2 (two Elos), and initialise
    /// rating deviations. Idempotent; safe to run on every load.
    fn migrated(mut self) -> Self {
        if self.schema_version < 2 {
            let had_activity =
                self.elo > 0.0 || self.answered > 0 || self.review_matches > 0;
            if self.memory_elo == 0.0 && self.reasoning_elo == 0.0 && had_activity {
                let legacy = if self.elo > 0.0 { self.elo } else { ELO_BASELINE };
                // The old blend caps memory at 1000 and carries the earned
                // rating onto reasoning (which drives P). Reviews re-fold from
                // the revlog and future questions refine both.
                self.memory_elo = legacy.min(MEMORY_CAP);
                self.reasoning_elo = legacy;
                self.reasoning_answered = self.answered;
            }
            self.schema_version = 2;
            self.elo = 0.0;
            self.answered = 0;
        }
        if self.memory_rd <= 0.0 {
            self.memory_rd = RD0;
        }
        if self.reasoning_rd <= 0.0 {
            self.reasoning_rd = RD0;
        }
        self
    }

    fn has_memory(&self) -> bool {
        self.review_matches > 0 || self.knowledge_answered > 0
    }

    fn has_reasoning(&self) -> bool {
        self.reasoning_answered > 0
    }
}

/// Synced config key holding a bucket's proficiency state.
fn proficiency_config_key(bucket: &str) -> String {
    format!("meercatProf:{bucket}")
}

/// Synced config key holding completed practice-test attempts (oldest first).
const TEST_HISTORY_KEY: &str = "meercatTests";

/// Synced config key holding per-question last-seen timestamps.
const QUESTION_SEEN_KEY: &str = "meercatQSeen";

/// Synced config key: the highest revlog id at the last reset. Memory folding
/// starts AFTER this id, so a reset zeroes Memory Elo without touching revlog.
const MEMORY_FOLD_EPOCH_KEY: &str = "meercatFoldEpoch";

/// One completed test attempt as persisted in config.
#[derive(Serialize, Deserialize, Default, Clone)]
struct StoredAttempt {
    #[serde(default)]
    id: String,
    #[serde(default)]
    timestamp_ms: i64,
    #[serde(default)]
    total: u32,
    #[serde(default)]
    correct: u32,
    #[serde(default)]
    outcomes: Vec<StoredOutcome>,
}

#[derive(Serialize, Deserialize, Default, Clone)]
struct StoredOutcome {
    #[serde(default)]
    question_id: i64,
    #[serde(default)]
    bucket: String,
    #[serde(default)]
    difficulty: u32,
    #[serde(default)]
    correct: bool,
    #[serde(default)]
    chosen_misconception: String,
    /// Skill exercised (routes memory vs reasoning on replay).
    #[serde(default)]
    skill: String,
}

impl StoredAttempt {
    fn from_proto(a: anki_proto::confidence::TestAttempt) -> Self {
        StoredAttempt {
            id: a.id,
            timestamp_ms: a.timestamp_ms,
            total: a.total,
            correct: a.correct,
            outcomes: a
                .outcomes
                .into_iter()
                .map(|o| StoredOutcome {
                    question_id: o.question_id,
                    bucket: o.bucket,
                    difficulty: o.difficulty,
                    correct: o.correct,
                    chosen_misconception: o.chosen_misconception,
                    skill: o.skill,
                })
                .collect(),
        }
    }

    fn into_proto(self) -> anki_proto::confidence::TestAttempt {
        anki_proto::confidence::TestAttempt {
            id: self.id,
            timestamp_ms: self.timestamp_ms,
            total: self.total,
            correct: self.correct,
            outcomes: self
                .outcomes
                .into_iter()
                .map(|o| anki_proto::confidence::TestQuestionOutcome {
                    question_id: o.question_id,
                    bucket: o.bucket,
                    difficulty: o.difficulty,
                    correct: o.correct,
                    chosen_misconception: o.chosen_misconception,
                    skill: o.skill,
                })
                .collect(),
        }
    }
}

impl Collection {
    /// Load a bucket's proficiency state, migrated to the current schema. A
    /// fresh bucket (no folded reviews yet) starts its memory-fold cursor at the
    /// reset epoch, so pre-reset flashcard reviews are not re-folded.
    /// The revlog-id baseline recorded at the last MeerCAT reset (0 if never
    /// reset). Reviews with a larger id happened "since reset"; the dashboard
    /// counts only those so its cards-studied / coverage tiles zero out on reset
    /// without deleting revlog (which would break FSRS scheduling).
    pub(crate) fn memory_fold_epoch(&self) -> i64 {
        self.get_config_optional::<i64, _>(MEMORY_FOLD_EPOCH_KEY)
            .unwrap_or(0)
    }

    fn load_prof_state(&self, bucket: &str) -> BucketProficiencyState {
        let s: BucketProficiencyState = self
            .get_config_optional(proficiency_config_key(bucket).as_str())
            .unwrap_or_default();
        let mut s = s.migrated();
        if s.last_revlog_id == 0 {
            if let Some(epoch) = self.get_config_optional::<i64, _>(MEMORY_FOLD_EPOCH_KEY) {
                s.last_revlog_id = epoch;
            }
        }
        s
    }

    /// Wipe all per-user MeerCAT progress: every `meercatProf:*` bucket state,
    /// the test history, per-question seen-state, and the study profile + plan
    /// (so the app returns to onboarding on EVERY device, not just desktop);
    /// then record the current max revlog id as the memory fold epoch so Memory
    /// Elo restarts at 0 (flashcards, FSRS state, and the question bank are
    /// untouched).
    pub(super) fn reset_meercat_state_inner(&mut self) -> Result<()> {
        let prof_keys: Vec<String> = self
            .storage
            .db()
            .prepare("SELECT key FROM config WHERE key LIKE 'meercatProf:%'")?
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        let epoch: i64 = self.storage.db().query_row(
            "SELECT coalesce(max(id), 0) FROM revlog",
            [],
            |r| r.get(0),
        )?;
        self.transact_no_undo(|col| {
            for key in &prof_keys {
                col.remove_config_inner(key.as_str())?;
            }
            col.remove_config_inner(TEST_HISTORY_KEY)?;
            col.remove_config_inner(QUESTION_SEEN_KEY)?;
            // Clearing the profile/plan sends the app back to onboarding (a true
            // clean slate) on reset — desktop already did this in Python; doing
            // it here makes mobile's reset behave identically.
            col.remove_config_inner(super::study_plan::PROFILE_KEY)?;
            col.remove_config_inner(super::study_plan::PLAN_KEY)?;
            col.remove_config_inner("meercatTestsTaken")?;
            col.set_config(MEMORY_FOLD_EPOCH_KEY, &epoch)?;
            Ok(())
        })
    }

    /// Fold every studied bucket's new flashcard reviews into its memory Elo,
    /// idempotently via a per-bucket last-revlog-id cursor. Called before reads.
    pub(super) fn fold_all_memory_streams(&mut self) -> Result<()> {
        use super::first_hierarchical_tag;
        let mut stmt = self.storage.db().prepare(
            "SELECT DISTINCT n.tags FROM revlog r
             JOIN cards c ON c.id = r.cid
             JOIN notes n ON n.id = c.nid
             WHERE r.type IN (0, 1, 2, 3) AND r.ease BETWEEN 1 AND 4",
        )?;
        let tag_rows: Vec<String> = stmt
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        drop(stmt);
        let mut buckets: std::collections::BTreeSet<String> = std::collections::BTreeSet::new();
        for tags in tag_rows {
            if let Some(tag) = first_hierarchical_tag(&tags) {
                // CARS cards fold into their `cars:X` skill bucket (the same one
                // CARS questions feed); every other tag is its own bucket.
                let bucket = super::cars_bucket_for_tag(&tag)
                    .map(String::from)
                    .unwrap_or_else(|| format!("tag:{tag}"));
                buckets.insert(bucket);
            }
        }
        if buckets.is_empty() {
            return Ok(());
        }
        // Compute the folds with pure reads first, collecting only the buckets
        // whose cursor actually advanced. We must NOT open a transaction when
        // there is nothing to persist: transact_no_undo always bumps col.mod
        // (see collection/transact.rs), so a read-only overview would dirty the
        // collection every call, making the periodic background sync believe
        // there are changes and re-render the dashboard forever (visible as a
        // constant ~3s flicker / main-thread stall).
        let mut pending: Vec<(String, BucketProficiencyState)> = Vec::new();
        for bucket in &buckets {
            let mut state = self.load_prof_state(bucket);
            let before = state.last_revlog_id;
            self.fold_reviews_into_state(bucket, &mut state)?;
            if state.last_revlog_id != before {
                pending.push((proficiency_config_key(bucket), state));
            }
        }
        if pending.is_empty() {
            return Ok(());
        }
        self.transact_no_undo(|col| {
            for (key, state) in &pending {
                col.set_config(key.as_str(), state)?;
            }
            Ok(())
        })
    }

    /// Fold this bucket's flashcard reviews newer than the cursor into `state`'s
    /// memory Elo (and shrink its RD), advancing the cursor. Pure DB read.
    fn fold_reviews_into_state(
        &self,
        bucket: &str,
        state: &mut BucketProficiencyState,
    ) -> Result<()> {
        // Normal buckets are `tag:<tag>`; CARS skill buckets map to their
        // canonical flashcard tag so CARS memory folds like any other subject.
        let tag = if let Some(t) = bucket.strip_prefix("tag:") {
            t.to_string()
        } else if let Some(t) = super::cars_tag_for_bucket(bucket) {
            t.to_string()
        } else {
            return Ok(());
        };
        let pattern = format!("% {tag} %");
        let mut stmt = self.storage.db().prepare(
            "SELECT r.id, r.ease FROM revlog r
             JOIN cards c ON c.id = r.cid
             JOIN notes n ON n.id = c.nid
             WHERE r.type IN (0, 1, 2, 3) AND r.ease BETWEEN 1 AND 4
               AND (' ' || n.tags || ' ') LIKE ?1
               AND r.id > ?2
             ORDER BY r.id ASC",
        )?;
        let rows = stmt.query_map(params![pattern, state.last_revlog_id], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?))
        })?;
        for row in rows {
            let (id, ease) = row?;
            // First touch of the memory axis starts at the floor so early
            // lapses are priced in (anti-skew).
            if !state.has_memory() {
                state.memory_elo = ELO_FLOOR;
            }
            state.memory_elo = apply_memory_review(state.memory_elo, ease as u8);
            state.memory_rd = shrink_rd(state.memory_rd);
            state.review_matches += 1;
            state.last_revlog_id = id;
            state.last_practiced_ms = id;
        }
        Ok(())
    }

    /// Current proficiency for one concept bucket (the two Elos + TOTAL P +
    /// ladder rung), a pure read of the maintained state. Callers fold the
    /// memory stream first so it is current.
    pub(super) fn bucket_proficiency(&self, bucket: &str) -> Result<ProficiencyStat> {
        let state = self.load_prof_state(bucket);
        let has_m = state.has_memory();
        let has_r = state.has_reasoning();
        if !has_m && !has_r {
            return Ok(ProficiencyStat {
                next_difficulty: 2,
                ..Default::default()
            });
        }

        let now = TimestampMillis::now().0;
        let m = decay_elo(state.memory_elo, state.last_practiced_ms, now);
        let r = decay_elo(state.reasoning_elo, state.last_practiced_ms, now);
        let p = match (has_m, has_r) {
            (true, true) => blend_total(m, r, state.reasoning_answered),
            (true, false) => m,
            (false, true) => r,
            (false, false) => unreachable!(),
        };
        let rung = ladder_rung(p, m, r);

        Ok(ProficiencyStat {
            proficiency: proficiency_from_elo(p),
            elo: p,
            memory_elo: m,
            reasoning_elo: r,
            answered: state.knowledge_answered + state.reasoning_answered,
            knowledge_answered: state.knowledge_answered,
            reasoning_answered: state.reasoning_answered,
            has_memory_elo: has_m,
            has_reasoning: has_r,
            rung,
            next_difficulty: rung.clamp(1, 5),
            has_value: true,
        })
    }

    /// Build a fresh, weak-first practice test matched to the collection's
    /// concept buckets, using the skill-ladder: each slot is Core (current
    /// rung), Stretch (rung+1), or Review (rung-1). Only concepts whose
    /// flashcards have been seen are eligible; weaker concepts get the majority
    /// of items; not-recently-seen questions are preferred.
    pub(crate) fn generate_proficiency_test_inner(
        &mut self,
        input: anki_proto::confidence::GenerateTestRequest,
    ) -> Result<anki_proto::confidence::GeneratedTest> {
        use anki_proto::confidence::GeneratedTest;

        let max = if input.max_questions == 0 {
            DEFAULT_TEST_LEN
        } else {
            input.max_questions as usize
        };

        self.fold_all_memory_streams()?;

        let bank = load_bank();
        // AI-off mode (shared by desktop + mobile): when `meercatAiEnabled` is
        // explicitly false, drop AI-generated items so the app runs on the
        // human-curated bank only and still produces a score. Default true keeps
        // current behaviour.
        let ai_enabled = self
            .get_config_optional::<bool, _>("meercatAiEnabled")
            .unwrap_or(true);
        let bank: Vec<SeedQuestion> = if ai_enabled {
            bank
        } else {
            bank.into_iter().filter(|q| q.source != "ai_solver").collect()
        };
        if bank.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "The question bank is empty.".to_string(),
            });
        }

        let buckets = self.collection_concept_buckets()?;
        if buckets.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "No concept-tagged cards found. Tag your cards hierarchically \
                         (e.g. Subject::Topic) to unlock proficiency testing."
                    .to_string(),
            });
        }

        let seen = self.seen_bucket_keys()?;

        let mut picks: Vec<BucketPick> = Vec::new();
        for bucket in &buckets {
            // CARS has no flashcards, so it is exempt from the seen-gate;
            // every other concept must have been studied to unlock.
            if !super::is_cars_bucket(&bucket.key) && !seen.contains(&bucket.key) {
                continue;
            }
            let bucket_sub = normalize_topic(&bucket.subconcept);
            let bucket_topic = normalize_topic(&bucket.topic);
            let bucket_subject = normalize_topic(&bucket.subject);
            let match_idx: Vec<usize> = bank
                .iter()
                .enumerate()
                .filter(|(_, q)| {
                    seed_matches_bucket(q, &bucket_subject, &bucket_topic, &bucket_sub)
                        // multi-concept items unlock only when ALL tagged concepts seen
                        && q.concepts.iter().all(|c| seen.contains(c))
                })
                .map(|(i, _)| i)
                .collect();
            if match_idx.is_empty() {
                continue;
            }
            let prof = self.bucket_proficiency(&bucket.key)?;
            let (elo, rung) = if prof.has_value {
                (prof.elo, prof.rung.max(1))
            } else {
                (ELO_BASELINE, 1)
            };
            picks.push(BucketPick {
                bucket_key: bucket.key.clone(),
                subject: bucket_subject.clone(),
                elo,
                rung,
                match_idx,
            });
        }
        if picks.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "No practice questions for your studied concepts yet — study a \
                         little more to unlock them."
                    .to_string(),
            });
        }

        // Weakest-first so low-proficiency concepts get the majority of items.
        picks.sort_by(|a, b| {
            a.elo
                .partial_cmp(&b.elo)
                .unwrap_or(std::cmp::Ordering::Equal)
        });

        let q_seen = self.load_question_seen();

        let mut questions: Vec<anki_proto::confidence::Question> = Vec::new();
        let mut used: std::collections::HashSet<i64> = std::collections::HashSet::new();
        let focus = normalize_topic(&input.focus_subject);
        let focus_ratio = input.focus_ratio.clamp(0.0, 1.0);
        if !focus.is_empty() && focus_ratio > 0.0 {
            // Daily-plan focus: fill ~focus_ratio of the test from the focus
            // subject's buckets (weakest-first => weak subtopics get more), then
            // review from the rest, then top up. Difficulty stays rung-matched
            // per bucket via fill_from.
            let focus_target = (((max as f64) * focus_ratio).round() as usize).clamp(1, max);
            let focus_picks: Vec<&BucketPick> = picks.iter().filter(|p| p.subject == focus).collect();
            let review_picks: Vec<&BucketPick> = picks.iter().filter(|p| p.subject != focus).collect();
            let all_picks: Vec<&BucketPick> = picks.iter().collect();
            fill_from(&focus_picks, focus_target, &bank, &q_seen, &mut questions, &mut used);
            fill_from(&review_picks, max, &bank, &q_seen, &mut questions, &mut used);
            fill_from(&focus_picks, max, &bank, &q_seen, &mut questions, &mut used);
            fill_from(&all_picks, max, &bank, &q_seen, &mut questions, &mut used);
        } else {
            let all_picks: Vec<&BucketPick> = picks.iter().collect();
            fill_from(&all_picks, max, &bank, &q_seen, &mut questions, &mut used);
        }

        if questions.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "No bank questions match your current concepts yet.".to_string(),
            });
        }

        Ok(GeneratedTest {
            questions,
            reason: String::new(),
        })
    }

    /// Record one objective-question outcome and return the primary bucket's
    /// refreshed proficiency. The item's `skill` routes it: "S1" updates the
    /// Memory Elo, anything else the Reasoning Elo. A multi-concept item lists
    /// every concept in `buckets`; each is updated as its own independent match
    /// (M-Elo). Never touches cards, the revlog, or scheduling.
    pub(crate) fn record_question_outcome_inner(
        &mut self,
        input: anki_proto::confidence::RecordQuestionOutcomeRequest,
    ) -> Result<anki_proto::confidence::QuestionOutcome> {
        let primary = input.bucket.clone();
        let correct = input.correct;
        let knowledge = is_knowledge_skill(&input.skill);
        let k_options = if input.k_options >= 2 {
            input.k_options
        } else {
            4
        };
        // Skill-demand `b`: an explicit target_elo wins, else derive from band.
        let b = if input.target_elo > 0.0 {
            input.target_elo
        } else {
            band_skill_demand(input.difficulty)
        };
        let mut buckets = input.buckets.clone();
        if buckets.is_empty() {
            buckets.push(primary.clone());
        }

        self.transact_no_undo(|col| {
            for bucket in &buckets {
                let key = proficiency_config_key(bucket);
                let mut state = col.load_prof_state(bucket);
                // Keep the memory stream current first.
                col.fold_reviews_into_state(bucket, &mut state)?;
                let now = TimestampMillis::now().0;
                // Inactivity grows RD (Glicko): a returning student's next answer
                // counts more, then RD shrinks again with the match.
                let idle_days = if state.last_practiced_ms > 0 && now > state.last_practiced_ms {
                    (now - state.last_practiced_ms) as f64 / 86_400_000.0
                } else {
                    0.0
                };
                if knowledge {
                    // S1 recall question -> Memory axis (can exceed 1000).
                    let base = if state.has_memory() {
                        decay_elo(state.memory_elo, state.last_practiced_ms, now)
                    } else {
                        ELO_BASELINE
                    };
                    let rd = grow_rd(state.memory_rd, idle_days);
                    state.memory_elo = apply_question(base, rd, b, k_options, correct);
                    state.memory_rd = shrink_rd(rd);
                    state.knowledge_answered += 1;
                } else {
                    // Reasoning question -> Reasoning axis.
                    let base = if state.has_reasoning() {
                        decay_elo(state.reasoning_elo, state.last_practiced_ms, now)
                    } else {
                        ELO_BASELINE
                    };
                    let rd = grow_rd(state.reasoning_rd, idle_days);
                    state.reasoning_elo = apply_question(base, rd, b, k_options, correct);
                    state.reasoning_rd = shrink_rd(rd);
                    state.reasoning_answered += 1;
                }
                state.last_practiced_ms = now;
                col.set_config(key.as_str(), &state)?;
            }
            Ok(())
        })?;

        let prof = self.bucket_proficiency(&primary)?;
        Ok(anki_proto::confidence::QuestionOutcome {
            bucket: primary,
            proficiency: prof.proficiency,
            questions_answered: prof.answered.max(0) as u32,
            next_difficulty: prof.next_difficulty,
            total_elo: prof.elo,
            updated_axis: if knowledge { "memory" } else { "reasoning" }.to_string(),
            rung: prof.rung,
        })
    }

    /// Persist one completed practice-test attempt into the synced config.
    pub(crate) fn record_test_attempt_inner(
        &mut self,
        input: anki_proto::confidence::TestAttempt,
    ) -> Result<()> {
        let mut attempt = StoredAttempt::from_proto(input);
        let now = TimestampMillis::now().0;
        if attempt.timestamp_ms == 0 {
            attempt.timestamp_ms = now;
        }
        if attempt.id.is_empty() {
            attempt.id = format!("t{now}");
        }
        self.transact_no_undo(|col| {
            let mut q_seen: std::collections::HashMap<i64, i64> = col
                .get_config_optional(QUESTION_SEEN_KEY)
                .unwrap_or_default();
            for o in &attempt.outcomes {
                q_seen.insert(o.question_id, now);
            }
            col.set_config(QUESTION_SEEN_KEY, &q_seen)?;

            let mut history: Vec<StoredAttempt> = col
                .get_config_optional(TEST_HISTORY_KEY)
                .unwrap_or_default();
            history.push(attempt);
            col.set_config(TEST_HISTORY_KEY, &history)?;
            Ok(())
        })
    }

    /// List completed practice-test attempts, most recent first.
    pub(crate) fn list_test_attempts_inner(
        &self,
    ) -> Result<anki_proto::confidence::TestAttemptList> {
        let history: Vec<StoredAttempt> = self
            .get_config_optional(TEST_HISTORY_KEY)
            .unwrap_or_default();
        let attempts = history
            .into_iter()
            .rev()
            .map(StoredAttempt::into_proto)
            .collect();
        Ok(anki_proto::confidence::TestAttemptList { attempts })
    }

    /// Bucket keys (leaf) with at least one native flashcard review.
    fn seen_bucket_keys(&self) -> Result<std::collections::HashSet<String>> {
        use super::first_hierarchical_tag;
        let mut stmt = self.storage.db().prepare(
            "SELECT DISTINCT n.tags FROM revlog r
             JOIN cards c ON c.id = r.cid
             JOIN notes n ON n.id = c.nid
             WHERE r.type IN (0, 1, 2, 3)",
        )?;
        let rows: Vec<String> = stmt
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        drop(stmt);
        let mut set = std::collections::HashSet::new();
        for tags in rows {
            if let Some(tag) = first_hierarchical_tag(&tags) {
                let key = super::cars_bucket_for_tag(&tag)
                    .map(String::from)
                    .unwrap_or_else(|| format!("tag:{tag}"));
                set.insert(key);
            }
        }
        Ok(set)
    }

    /// Per-question last-seen timestamps (question_id -> ms), for freshness.
    fn load_question_seen(&self) -> std::collections::HashMap<i64, i64> {
        self.get_config_optional(QUESTION_SEEN_KEY)
            .unwrap_or_default()
    }

    /// Sub-concept buckets reachable from the collection's cards (deduped).
    fn collection_concept_buckets(&self) -> Result<Vec<ConceptBucketRef>> {
        use std::collections::BTreeMap;

        use super::first_hierarchical_tag;

        let mut stmt = self
            .storage
            .db()
            .prepare("SELECT DISTINCT n.tags FROM cards c JOIN notes n ON n.id = c.nid")?;
        let tag_rows: Vec<String> = stmt
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        drop(stmt);

        let mut map: BTreeMap<String, ConceptBucketRef> = BTreeMap::new();
        for tags in tag_rows {
            if let Some(tag) = first_hierarchical_tag(&tags) {
                // CARS cards collapse onto their cars:X skill bucket (unified with
                // CARS questions); other tags are normal tag buckets.
                let (key, _topic_key, subject, topic, subconcept) =
                    super::resolve_card_bucket(&tag);
                map.entry(key.clone()).or_insert(ConceptBucketRef {
                    key,
                    subject,
                    topic,
                    subconcept,
                });
            }
        }
        // CARS skill buckets are always offered even before any CARS flashcards
        // exist, so CARS questions are available from the start.
        for (key, name) in super::CARS_SUBTOPICS {
            map.entry(key.to_string()).or_insert_with(|| ConceptBucketRef {
                key: key.to_string(),
                subject: super::CARS_SUBJECT.to_string(),
                topic: super::CARS_TOPIC.to_string(),
                subconcept: name.to_string(),
            });
        }
        Ok(map.into_values().collect())
    }
}

struct ConceptBucketRef {
    key: String,
    subject: String,
    topic: String,
    subconcept: String,
}

/// Whether a bank question applies to a concept bucket (labels pre-normalized).
fn seed_matches_bucket(
    q: &SeedQuestion,
    bucket_subject: &str,
    bucket_topic: &str,
    bucket_sub: &str,
) -> bool {
    let subject_ok = q.subject.is_empty() || normalize_topic(&q.subject) == bucket_subject;
    subject_ok
        && if q.subconcept.is_empty() {
            normalize_topic(&q.topic) == bucket_topic
        } else {
            normalize_topic(&q.subconcept) == bucket_sub
        }
}

/// A studied, eligible bucket during test generation.
struct BucketPick {
    bucket_key: String,
    /// Normalized subject (for daily-plan focus matching).
    subject: String,
    elo: f64,
    rung: u32,
    match_idx: Vec<usize>,
}

/// Round-robin fill `questions` from `picks` (weakest-first order preserved) up
/// to `cap` total, choosing each item at its bucket's rung-matched difficulty.
fn fill_from(
    picks: &[&BucketPick],
    cap: usize,
    bank: &[SeedQuestion],
    q_seen: &std::collections::HashMap<i64, i64>,
    questions: &mut Vec<anki_proto::confidence::Question>,
    used: &mut std::collections::HashSet<i64>,
) {
    for _round in 0..PER_BUCKET {
        for pick in picks {
            if questions.len() >= cap {
                return;
            }
            let role = role_for_slot(questions.len());
            let target = target_band_for_role(pick.rung, role);
            if let Some((idx, q)) = choose_question(bank, &pick.match_idx, target, q_seen, used) {
                used.insert(stable_id(idx, q));
                questions.push(to_proto_question(idx, q, &pick.bucket_key));
            }
        }
    }
}

/// Ladder role for a test slot: Core (current rung), Stretch (rung+1 preview),
/// Review (rung-1). ~70% / 20% / 10% (14 / 4 / 2 per 20 slots).
#[derive(Clone, Copy)]
enum Role {
    Core,
    Stretch,
    Review,
}

fn role_for_slot(i: usize) -> Role {
    match i % 20 {
        0..=13 => Role::Core,
        14..=17 => Role::Stretch,
        _ => Role::Review,
    }
}

/// Target skill band (1..5) for a role at the current ladder `rung`: Core at
/// the rung, Stretch one above, Review one below (clamped to the bank's bands).
fn target_band_for_role(rung: u32, role: Role) -> u32 {
    let r = rung as i64;
    let band = match role {
        Role::Core => r,
        Role::Stretch => r + 1,
        Role::Review => r - 1,
    };
    band.clamp(1, 5) as u32
}

/// Stable id for a bank question (explicit `id`, else bank index + 1).
fn stable_id(idx: usize, q: &SeedQuestion) -> i64 {
    q.id.unwrap_or(idx as i64 + 1)
}

/// Pick the unused bank question closest to `target` band, breaking ties toward
/// the least-recently-seen one then the harder item.
fn choose_question<'a>(
    bank: &'a [SeedQuestion],
    match_idx: &[usize],
    target: u32,
    q_seen: &std::collections::HashMap<i64, i64>,
    used: &std::collections::HashSet<i64>,
) -> Option<(usize, &'a SeedQuestion)> {
    let mut cands: Vec<(usize, &SeedQuestion)> = match_idx
        .iter()
        .map(|&i| (i, &bank[i]))
        .filter(|(i, q)| !used.contains(&stable_id(*i, q)))
        .collect();
    if cands.is_empty() {
        return None;
    }
    cands.sort_by(|(ia, a), (ib, b)| {
        let da = (a.difficulty as i64 - target as i64).abs();
        let db = (b.difficulty as i64 - target as i64).abs();
        let sa = q_seen.get(&stable_id(*ia, a)).copied().unwrap_or(0);
        let sb = q_seen.get(&stable_id(*ib, b)).copied().unwrap_or(0);
        da.cmp(&db)
            .then(sa.cmp(&sb))
            .then((b.difficulty).cmp(&a.difficulty))
    });
    cands.into_iter().next()
}

/// Convert a bank question into the proto message, keyed to a sub-concept
/// bucket. Carries a stable id, its skill tag, option count, and skill-demand.
fn to_proto_question(
    idx: usize,
    q: &SeedQuestion,
    bucket_key: &str,
) -> anki_proto::confidence::Question {
    use anki_proto::confidence::Choice;
    use anki_proto::confidence::Question;
    use anki_proto::confidence::QuestionConcept;

    let (subject, topic, subconcept) = if super::is_cars_bucket(bucket_key) {
        // CARS keys ("cars:foundations") aren't hierarchical tags; map to the
        // CARS subject/topic + the sub-concept display name.
        let sub = super::CARS_SUBTOPICS
            .iter()
            .find(|(k, _)| *k == bucket_key)
            .map(|(_, name)| name.to_string())
            .unwrap_or_default();
        (
            super::CARS_SUBJECT.to_string(),
            super::CARS_TOPIC.to_string(),
            sub,
        )
    } else {
        super::split_hierarchy(bucket_key.strip_prefix("tag:").unwrap_or(bucket_key))
    };
    Question {
        id: stable_id(idx, q),
        bucket: bucket_key.to_string(),
        subject: subject.clone(),
        topic: topic.clone(),
        difficulty: q.difficulty,
        stem: q.stem.clone(),
        choices: q
            .choices
            .iter()
            .map(|c| Choice {
                text: c.text.clone(),
                misconception: String::new(),
            })
            .collect(),
        correct_index: q.correct_index,
        is_trap: false,
        subconcept: subconcept.clone(),
        target_elo: seed_skill_demand(q),
        concepts: vec![QuestionConcept {
            bucket: bucket_key.to_string(),
            subject,
            topic,
            subconcept,
        }],
        image: String::new(),
        skill: seed_skill(q),
        k_options: q.choices.len() as u32,
        source: q.source.clone(),
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::revlog::RevlogEntry;
    use crate::revlog::RevlogId;
    use crate::revlog::RevlogReviewKind;
    use crate::tests::NoteAdder;

    fn add_tagged(col: &mut Collection, tag: &str) -> CardId {
        let mut note = NoteAdder::basic(col).note();
        note.tags = vec![tag.to_string()];
        col.add_note(&mut note, DeckId(1)).unwrap();
        col.storage.all_cards_of_note(note.id).unwrap()[0].id
    }

    fn add_review(col: &mut Collection, cid: CardId, ease: u8, at_ms: i64) {
        let entry = RevlogEntry {
            id: RevlogId(at_ms),
            cid,
            button_chosen: ease,
            review_kind: RevlogReviewKind::Review,
            ease_factor: 2500,
            ..Default::default()
        };
        col.storage.add_revlog_entry(&entry, false).unwrap();
    }

    /// A reasoning-question outcome (default skill) against a difficulty band.
    fn outcome(
        bucket: &str,
        difficulty: u32,
        correct: bool,
    ) -> anki_proto::confidence::RecordQuestionOutcomeRequest {
        anki_proto::confidence::RecordQuestionOutcomeRequest {
            question_id: 1,
            correct,
            chosen_misconception: String::new(),
            bucket: bucket.to_string(),
            difficulty,
            target_elo: 0.0,
            buckets: vec![],
            skill: String::new(),
            k_options: 4,
        }
    }

    #[test]
    fn embedded_bank_parses() {
        let bank = load_bank();
        assert!(bank.len() >= 10, "expected a seeded bank, got {}", bank.len());
        for q in &bank {
            assert!((q.correct_index as usize) < q.choices.len());
        }
    }

    #[test]
    fn correct_answers_raise_proficiency_wrong_lower_it() {
        let mut col = Collection::new();
        let bucket = "tag:Test::Topic";
        for _ in 0..10 {
            let _ = col
                .record_question_outcome_inner(outcome(bucket, 5, true))
                .unwrap();
        }
        let strong = col.bucket_proficiency(bucket).unwrap();

        let bucket2 = "tag:Test::Other";
        for _ in 0..10 {
            let _ = col
                .record_question_outcome_inner(outcome(bucket2, 1, false))
                .unwrap();
        }
        let weak = col.bucket_proficiency(bucket2).unwrap();

        assert!(strong.has_value && weak.has_value);
        assert!(strong.proficiency > weak.proficiency);
        // Reasoning-only buckets: P == reasoning Elo. Correct at a hard band
        // climbs above the 1000 baseline; wrong at an easy band sits below it.
        assert!(strong.elo > 1000.0, "strong elo {}", strong.elo);
        assert!(weak.elo <= 1000.0, "weak elo {}", weak.elo);
        assert!(strong.reasoning_elo > weak.reasoning_elo);
    }

    #[test]
    fn flashcards_alone_asymptote_to_the_1000_cap() {
        let mut col = Collection::new();
        let cid = add_tagged(&mut col, "Mem::Topic::Strong");
        let bucket = "tag:Mem::Topic::Strong";
        let base = 9_000_000_000_000;
        for i in 0..200 {
            add_review(&mut col, cid, 4, base + i);
        }
        col.fold_all_memory_streams().unwrap();
        let prof = col.bucket_proficiency(bucket).unwrap();
        assert!(prof.has_value);
        // Memory-only bucket: P == memory Elo, capped at 1000.
        assert!(prof.memory_elo <= 1000.0 + 1e-6, "memory {}", prof.memory_elo);
        assert!(prof.elo <= 1000.0 + 1e-6, "elo {}", prof.elo);
        assert!(prof.memory_elo > 990.0, "should saturate near cap, got {}", prof.memory_elo);
    }

    #[test]
    fn bad_flashcards_drag_total_down() {
        let mut col = Collection::new();
        let cid = add_tagged(&mut col, "Mem::Topic::Slipping");
        let bucket = "tag:Mem::Topic::Slipping";
        // Reasoning questions push the reasoning leg above the baseline.
        for _ in 0..20 {
            let _ = col
                .record_question_outcome_inner(outcome(bucket, 5, true))
                .unwrap();
        }
        let high = col.bucket_proficiency(bucket).unwrap().elo;
        assert!(high > 1000.0, "questions should break above baseline, got {high}");
        // Failed flashcards drag the memory leg down, which pulls TOTAL down.
        let base = 9_000_000_000_000;
        for i in 0..15 {
            add_review(&mut col, cid, 1, base + i);
        }
        col.fold_all_memory_streams().unwrap();
        let after = col.bucket_proficiency(bucket).unwrap();
        assert!(after.memory_elo < 800.0, "memory should be low, got {}", after.memory_elo);
        assert!(after.elo < high, "bad flashcards should drag TOTAL {high} down, got {}", after.elo);
    }

    #[test]
    fn lone_easy_after_many_lapses_stays_far_below_cap() {
        let mut col = Collection::new();
        let cid = add_tagged(&mut col, "Mem::Topic::Struggled");
        let bucket = "tag:Mem::Topic::Struggled";
        let base = 9_000_000_000_000;
        for i in 0..8 {
            add_review(&mut col, cid, 1, base + i);
        }
        add_review(&mut col, cid, 4, base + 100);
        col.fold_all_memory_streams().unwrap();
        let prof = col.bucket_proficiency(bucket).unwrap();
        assert!(prof.has_value);
        assert!(prof.memory_elo < 750.0, "struggled-then-Easy should stay low, got {}", prof.memory_elo);
    }

    #[test]
    fn s1_question_can_push_memory_above_cap() {
        let mut col = Collection::new();
        let bucket = "tag:Rec::Topic";
        // S1 (recall) questions feed the memory axis and CAN exceed 1000.
        for _ in 0..15 {
            let mut o = outcome(bucket, 5, true);
            o.skill = "S1".to_string();
            let _ = col.record_question_outcome_inner(o).unwrap();
        }
        let prof = col.bucket_proficiency(bucket).unwrap();
        assert!(prof.has_memory_elo && !prof.has_reasoning);
        assert!(prof.memory_elo > 1000.0, "S1 questions break the cap, got {}", prof.memory_elo);
    }

    #[test]
    fn no_objective_data_abstains() {
        let col = Collection::new();
        let prof = col.bucket_proficiency("tag:Nothing::Here").unwrap();
        assert!(!prof.has_value);
        assert_eq!(prof.answered, 0);
    }

    #[test]
    fn ladder_is_total_driven_but_component_gated() {
        // A lopsided profile (strong reasoning, weak memory) cannot pass L1: the
        // memory floor (800 for L2) holds it back even at a high total.
        assert_eq!(component_cap(200.0, 1400.0), 1);
        assert_eq!(ladder_rung(1600.0, 200.0, 1400.0), 1);
        // With both floors met, L2 unlocks (memory>=800 AND reasoning>=1600 AND
        // total>=2000).
        assert_eq!(component_cap(1000.0, 1700.0), 2);
        assert_eq!(ladder_rung(2000.0, 1000.0, 1700.0), 2);
        // TOTAL can still cap below the component cap.
        assert_eq!(ladder_rung(1500.0, 1000.0, 1700.0), 1);
        // The ladder tops out at L5 (no L6): a maxed profile reaches exactly 5.
        assert_eq!(level_from_total(3000.0), 5);
        assert_eq!(component_cap(1000.0, 3000.0), 5);
        assert_eq!(ladder_rung(3000.0, 1000.0, 3000.0), 5);
    }

    #[test]
    fn guessing_floor_dampens_low_ability_correct() {
        // With 4 options the expected score never drops below 0.25, so a lucky
        // correct on a very hard item is a bounded gain, not a full one.
        let e = expected(1000.0, 2600.0, 4);
        assert!((0.25 - 1e-9..0.30).contains(&e), "guess-floored expected {e}");
        let e_noguess = expected(1000.0, 2600.0, 0);
        assert!(e_noguess < e, "guessing raises the expected score");
    }

    #[test]
    fn idle_elo_decays_mildly_capped_and_floored() {
        const DAY: i64 = 86_400_000;
        let now = 1_000 * DAY;
        assert_eq!(decay_elo(1500.0, 0, now), 1500.0);
        assert_eq!(decay_elo(1500.0, now + DAY, now), 1500.0);
        let recent = now - (DECAY_GRACE_DAYS as i64 - 1) * DAY;
        assert_eq!(decay_elo(1500.0, recent, now), 1500.0);
        let decayed = decay_elo(1500.0, now - 30 * DAY, now);
        let expected_loss = DECAY_PER_DAY * (30.0 - DECAY_GRACE_DAYS);
        assert!((1500.0 - decayed - expected_loss).abs() < 1e-6, "{decayed}");
        let year = now - 365 * DAY;
        assert_eq!(decay_elo(1500.0, year, now), 1500.0 - DECAY_MAX);
        assert_eq!(decay_elo(1030.0, year, now), DECAY_FLOOR);
        assert_eq!(decay_elo(950.0, year, now), 950.0);
    }

    #[test]
    fn rd_shrinks_with_answers_and_grows_with_idle() {
        let rd = shrink_rd(RD0);
        assert!((RD_MIN..RD0).contains(&rd));
        let regrown = grow_rd(rd, 365.0);
        assert!(regrown > rd && regrown <= RD0 + 1e-6);
    }

    #[test]
    fn v1_state_migrates_to_two_elos() {
        let v1 = BucketProficiencyState {
            elo: 1600.0,
            answered: 12,
            review_matches: 3,
            ..Default::default()
        };
        let v2 = v1.migrated();
        assert_eq!(v2.schema_version, 2);
        assert!((v2.memory_elo - 1000.0).abs() < 1e-6, "memory capped at 1000");
        assert!((v2.reasoning_elo - 1600.0).abs() < 1e-6, "reasoning carries the rating");
        assert_eq!(v2.reasoning_answered, 12);
        assert!(v2.memory_rd > 0.0 && v2.reasoning_rd > 0.0);
    }

    #[test]
    fn subject_disambiguates_same_named_topics() {
        let q = SeedQuestion {
            id: Some(1),
            subject: "Behavioral".into(),
            topic: "Development".into(),
            subconcept: String::new(),
            difficulty: 2,
            stem: String::new(),
            choices: vec![],
            correct_index: 0,
            skill: String::new(),
            skill_demand: 0.0,
            concepts: vec![],
            source: String::new(),
        };
        let n = normalize_topic;
        assert!(seed_matches_bucket(&q, &n("Behavioral"), &n("Development"), &n("Development")));
        assert!(!seed_matches_bucket(&q, &n("Biology"), &n("Development"), &n("Development")));
        let q2 = SeedQuestion {
            subject: String::new(),
            ..q
        };
        assert!(seed_matches_bucket(&q2, &n("Biology"), &n("Development"), &n("Development")));
    }

    #[test]
    fn test_attempt_history_round_trips_and_syncs_via_config() {
        let mut col = Collection::new();
        let attempt = anki_proto::confidence::TestAttempt {
            id: String::new(),
            timestamp_ms: 0,
            total: 2,
            correct: 1,
            outcomes: vec![anki_proto::confidence::TestQuestionOutcome {
                question_id: 7,
                bucket: "tag:A::B::C".to_string(),
                difficulty: 3,
                correct: true,
                chosen_misconception: String::new(),
                skill: "S2".to_string(),
            }],
        };
        col.record_test_attempt_inner(attempt).unwrap();
        let list = col.list_test_attempts_inner().unwrap();
        assert_eq!(list.attempts.len(), 1);
        let a = &list.attempts[0];
        assert_eq!(a.total, 2);
        assert_eq!(a.correct, 1);
        assert!(!a.id.is_empty());
        assert!(a.timestamp_ms > 0);
        assert_eq!(a.outcomes.len(), 1);
        assert_eq!(a.outcomes[0].question_id, 7);
        let raw: Vec<StoredAttempt> = col.get_config_optional(TEST_HISTORY_KEY).unwrap();
        assert_eq!(raw.len(), 1);
    }

    #[test]
    fn test_generator_matches_bank_topics_to_collection_buckets() {
        let mut col = Collection::new();
        let c1 = add_tagged(&mut col, "MileDown::Biochemistry::Enzymes");
        let c2 = add_tagged(&mut col, "MileDown::Physics::Optics");
        add_review(&mut col, c1, 3, 9_000_000_000_000);
        add_review(&mut col, c2, 3, 9_000_000_000_001);
        let test = col
            .generate_proficiency_test_inner(anki_proto::confidence::GenerateTestRequest {
                max_questions: 10,
                focus_subject: String::new(),
                focus_ratio: 0.0,
            })
            .unwrap();
        assert!(!test.questions.is_empty(), "bank should match: {}", test.reason);
        assert!(test.questions.iter().all(|q| (q.bucket.starts_with("tag:")
            || q.bucket.starts_with("cars:"))
            && !q.choices.is_empty()
            && q.target_elo > 0.0
            && q.k_options >= 2
            && !q.skill.is_empty()
            && q.concepts.len() == 1));
    }

    #[test]
    fn generator_seen_gate_excludes_unreviewed_concepts() {
        let mut col = Collection::new();
        let c_enz = add_tagged(&mut col, "MileDown::Biochemistry::Enzymes");
        let _c_opt = add_tagged(&mut col, "MileDown::Physics::Optics");
        add_review(&mut col, c_enz, 3, 9_000_000_000_000);
        let test = col
            .generate_proficiency_test_inner(anki_proto::confidence::GenerateTestRequest {
                max_questions: 20,
                focus_subject: String::new(),
                focus_ratio: 0.0,
            })
            .unwrap();
        assert!(!test.questions.is_empty(), "{}", test.reason);
        // CARS is always eligible (no flashcards); every OTHER question must be
        // from the one reviewed content concept (Enzymes), not Optics.
        assert!(test
            .questions
            .iter()
            .filter(|q| q.subject != "CARS")
            .all(|q| q.topic == "Enzymes"));
    }

    #[test]
    fn multi_concept_outcome_updates_every_tagged_concept() {
        let mut col = Collection::new();
        let a = "tag:Bio::T1::A";
        let b = "tag:Bio::T2::B";
        let req = anki_proto::confidence::RecordQuestionOutcomeRequest {
            question_id: 1,
            correct: true,
            chosen_misconception: String::new(),
            bucket: a.to_string(),
            difficulty: 3,
            target_elo: 0.0,
            buckets: vec![a.to_string(), b.to_string()],
            skill: String::new(),
            k_options: 4,
        };
        let _ = col.record_question_outcome_inner(req).unwrap();
        let pa = col.bucket_proficiency(a).unwrap();
        let pb = col.bucket_proficiency(b).unwrap();
        assert!(pa.has_value && pb.has_value);
        assert_eq!(pa.reasoning_answered, 1);
        assert_eq!(pb.reasoning_answered, 1);
    }

    #[test]
    fn empty_collection_yields_no_questions_with_reason() {
        let mut col = Collection::new();
        let test = col
            .generate_proficiency_test_inner(anki_proto::confidence::GenerateTestRequest {
                max_questions: 5,
                focus_subject: String::new(),
                focus_ratio: 0.0,
            })
            .unwrap();
        // CARS needs no flashcards, so it is always available even for an empty
        // collection; content concepts still require study, so only CARS shows.
        assert!(test.questions.iter().all(|q| q.subject == "CARS"));
    }
}
