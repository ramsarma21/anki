// Copyright: Ram Sarma (False Confidence Fix fork)
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Adaptive study plan — the shared engine behind the desktop `study_plan.py`
//! and the mobile app, so both surfaces behave identically. Turns the student's
//! profile (exam date + target/current score) plus their live proficiency into a
//! per-day plan: a focus subject (fixed rotation at first, then weakness-weighted)
//! and a two-stage day (flashcards -> mini-test). Reads/writes the synced
//! `meercatProfile` / `meercatPlan` config so desktop and mobile always agree.

use anki_proto::confidence::ConceptStat;
use anki_proto::confidence::StudyPlanState;
use chrono::Local;
use chrono::NaiveDate;
use serde::Deserialize;
use serde::Serialize;

use crate::prelude::*;

pub(super) const PROFILE_KEY: &str = "meercatProfile";
pub(super) const PLAN_KEY: &str = "meercatPlan";

const MCAT_MIN: i32 = 472;
const MCAT_MAX: i32 = 528;
/// Questions answered before weakness-weighting replaces the fixed rotation.
const DATA_THRESHOLD: i64 = 20;
/// Piecewise-linear score<->Elo anchors (mirrors study_plan.py exactly).
const ELO_ANCHORS: [(i32, i32); 6] = [
    (472, 1500),
    (500, 2000),
    (510, 2300),
    (515, 2450),
    (520, 2650),
    (528, 2900),
];
/// Cold-start focus order until there's enough data to weight by weakness.
const ROTATION: [&str; 7] = [
    "Biology",
    "Biochemistry",
    "General_Chemistry",
    "OChem",
    "Physics",
    "Behavioral",
    "CARS",
];

#[derive(Serialize, Deserialize, Default)]
struct StoredProfile {
    #[serde(default)]
    version: i32,
    #[serde(default)]
    exam_date: String,
    #[serde(default)]
    desired_score: i32,
    #[serde(default)]
    current_score: Option<i32>,
    #[serde(default)]
    created_at_ms: i64,
    #[serde(default)]
    updated_at_ms: i64,
}

#[derive(Serialize, Deserialize, Default)]
struct StoredPlan {
    #[serde(default)]
    date: String,
    #[serde(default)]
    day_index: i32,
    #[serde(default)]
    rotation_idx: i32,
    #[serde(default)]
    stage: String,
    #[serde(default)]
    focus: Vec<String>,
    /// Which focus subject's flashcards->test cycle is active today (0-based).
    #[serde(default)]
    focus_index: i32,
    #[serde(default)]
    completed_date: String,
}

fn recommended_elo(desired: i32) -> i32 {
    if desired <= 0 {
        return ELO_ANCHORS[3].1;
    }
    let s = desired.clamp(MCAT_MIN, MCAT_MAX);
    for w in ELO_ANCHORS.windows(2) {
        let (s0, e0) = w[0];
        let (s1, e1) = w[1];
        if s <= s1 {
            let t = if s1 != s0 {
                (s - s0) as f64 / (s1 - s0) as f64
            } else {
                0.0
            };
            return (e0 as f64 + t * (e1 - e0) as f64).round() as i32;
        }
    }
    ELO_ANCHORS[ELO_ANCHORS.len() - 1].1
}

fn projected_score(elo: f64) -> i32 {
    let last = ELO_ANCHORS.len() - 1;
    if elo <= ELO_ANCHORS[0].1 as f64 {
        return ELO_ANCHORS[0].0;
    }
    if elo >= ELO_ANCHORS[last].1 as f64 {
        return ELO_ANCHORS[last].0;
    }
    for w in ELO_ANCHORS.windows(2) {
        let (s0, e0) = w[0];
        let (s1, e1) = w[1];
        if elo <= e1 as f64 {
            let t = if e1 != e0 {
                (elo - e0 as f64) / (e1 - e0) as f64
            } else {
                0.0
            };
            return (s0 as f64 + t * (s1 - s0) as f64).round() as i32;
        }
    }
    ELO_ANCHORS[last].0
}

fn days_left(exam_date: &str) -> i32 {
    match NaiveDate::parse_from_str(exam_date, "%Y-%m-%d") {
        Ok(d) => {
            let today = Local::now().date_naive();
            (d - today).num_days().max(0) as i32
        }
        Err(_) => -1,
    }
}

/// Urgency tier -> (focus_subjects, flashcards, review_cards, test_len).
fn urgency_tier(days_left: i32) -> (i32, u32, u32, u32) {
    if days_left < 0 {
        (1, 25, 10, 10)
    } else if days_left > 90 {
        (1, 20, 8, 10)
    } else if days_left > 30 {
        (1, 30, 15, 10)
    } else if days_left > 10 {
        (2, 40, 20, 12)
    } else {
        (3, 50, 30, 15)
    }
}

fn today_iso() -> String {
    Local::now().date_naive().format("%Y-%m-%d").to_string()
}

fn subject_weakness(concepts: &[ConceptStat]) -> std::collections::HashMap<String, f64> {
    let mut groups: std::collections::HashMap<String, (f64, f64)> = Default::default();
    for c in concepts {
        if c.has_proficiency {
            let e = groups.entry(c.subject.to_lowercase()).or_insert((0.0, 0.0));
            e.0 += c.elo;
            e.1 += 1.0;
        }
    }
    // Negate: lower average Elo => higher weakness.
    groups
        .into_iter()
        .map(|(k, (s, n))| (k, -(s / n.max(1.0))))
        .collect()
}

fn weak_subtopics(concepts: &[ConceptStat], subject: &str, limit: usize) -> Vec<String> {
    let key = subject.to_lowercase();
    let mut subs: Vec<(f64, String)> = vec![];
    for c in concepts {
        if c.subject.to_lowercase() != key {
            continue;
        }
        for s in &c.subconcepts {
            if !s.has_elo {
                continue;
            }
            // Content subtopics are `tag:<tag>`; CARS skill subtopics (`cars:X`)
            // map to their flashcard tag so the scheduler's tag search matches.
            let tag = if let Some(t) = s.bucket.strip_prefix("tag:") {
                t.to_string()
            } else if let Some(t) = super::cars_tag_for_bucket(&s.bucket) {
                t.to_string()
            } else {
                continue;
            };
            subs.push((s.elo, tag));
        }
    }
    subs.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    subs.into_iter().take(limit).map(|(_, t)| t).collect()
}

/// Weakest-first focus, avoiding the immediately-previous focus so coverage
/// rotates; falls back to the fixed rotation before there's enough data.
fn pick_focus(
    concepts: &[ConceptStat],
    n: usize,
    rotation_idx: i32,
    answered: i64,
    prev: &[String],
) -> Vec<String> {
    let n = n.max(1);
    let subjects: Vec<String> = ROTATION.iter().map(|s| s.to_string()).collect();
    if answered < DATA_THRESHOLD {
        let idx = rotation_idx.max(0) as usize;
        return (0..n)
            .map(|i| subjects[(idx + i) % subjects.len()].clone())
            .collect();
    }
    let weakness = subject_weakness(concepts);
    let mut ranked = subjects.clone();
    ranked.sort_by(|a, b| {
        let wa = weakness.get(&a.to_lowercase()).copied().unwrap_or(0.0);
        let wb = weakness.get(&b.to_lowercase()).copied().unwrap_or(0.0);
        wb.partial_cmp(&wa).unwrap_or(std::cmp::Ordering::Equal)
    });
    let prev_lower: Vec<String> = prev.iter().map(|s| s.to_lowercase()).collect();
    let mut picked: Vec<String> = ranked
        .iter()
        .filter(|s| !prev_lower.contains(&s.to_lowercase()))
        .take(n)
        .cloned()
        .collect();
    if picked.len() < n {
        for s in &ranked {
            if !picked.contains(s) {
                picked.push(s.clone());
                if picked.len() >= n {
                    break;
                }
            }
        }
    }
    picked
}

impl Collection {
    fn stored_profile(&self) -> Option<StoredProfile> {
        self.get_config_optional::<StoredProfile, _>(PROFILE_KEY)
            .filter(|p| !p.exam_date.is_empty() && p.desired_score > 0)
    }

    /// Persist the study profile. A first-ever save clears prior progress, so
    /// onboarding starts from a clean slate (exactly like desktop onboarding).
    pub(super) fn save_study_profile_inner(
        &mut self,
        exam_date: String,
        desired_score: i32,
        current_score: i32,
    ) -> Result<()> {
        let existing: Option<StoredProfile> = self.get_config_optional(PROFILE_KEY);
        if existing.is_none() {
            self.reset_meercat_state_inner()?;
        }
        let now = TimestampMillis::now().0;
        let created = existing
            .as_ref()
            .map(|p| p.created_at_ms)
            .filter(|&c| c > 0)
            .unwrap_or(now);
        let prof = StoredProfile {
            version: 1,
            exam_date,
            desired_score,
            current_score: (current_score > 0).then_some(current_score),
            created_at_ms: created,
            updated_at_ms: now,
        };
        self.set_config(PROFILE_KEY, &prof)?;
        Ok(())
    }

    pub(super) fn set_plan_stage_inner(&mut self, stage: String) -> Result<()> {
        let mut plan: StoredPlan = self.get_config_optional(PLAN_KEY).unwrap_or_default();
        if stage == "advance" {
            // A mini-test just finished: move to the next focus subject's
            // flashcards, or mark the whole day done if that was the last.
            let n = plan.focus.len().max(1) as i32;
            if plan.focus_index + 1 < n {
                plan.focus_index += 1;
                plan.stage = "flashcards".to_string();
            } else {
                plan.stage = "done".to_string();
                plan.completed_date = today_iso();
            }
        } else {
            if stage == "done" {
                plan.completed_date = today_iso();
            }
            plan.stage = stage;
        }
        self.set_config(PLAN_KEY, &plan)?;
        Ok(())
    }

    /// Build today's plan + readiness for the dashboard. Rolls the day over
    /// (advancing day/rotation, resetting the stage) when the stored plan is
    /// stale, persisting only on change so a read doesn't churn the collection.
    pub(super) fn build_study_plan_state(
        &mut self,
        concepts: &[ConceptStat],
    ) -> Result<StudyPlanState> {
        let mut st = StudyPlanState::default();
        let Some(prof) = self.stored_profile() else {
            return Ok(st);
        };
        st.has_profile = true;
        st.exam_date = prof.exam_date.clone();
        st.desired_score = prof.desired_score as u32;
        st.current_score = prof.current_score.unwrap_or(0) as u32;
        let dl = days_left(&prof.exam_date);
        st.days_left = dl;
        st.recommended_elo = recommended_elo(prof.desired_score);

        let (mut num, mut den) = (0.0f64, 0.0f64);
        for c in concepts {
            if c.has_proficiency {
                let w = c.questions_answered.max(1) as f64;
                num += c.elo * w;
                den += w;
            }
        }
        if den > 0.0 {
            let cur = num / den;
            st.current_elo = cur.round() as i32;
            st.projected_score = projected_score(cur);
        }

        let (focus_n, flashcards, review_cards, test_len) = urgency_tier(dl);
        st.flashcards = flashcards;
        st.review_cards = review_cards;
        st.test_len = test_len;

        let answered: i64 = concepts.iter().map(|c| c.questions_answered as i64).sum();
        let mut plan: StoredPlan = self.get_config_optional(PLAN_KEY).unwrap_or_default();
        let today = today_iso();
        if plan.date != today {
            let prev_focus = plan.focus.clone();
            let rotation_idx = plan.rotation_idx + prev_focus.len().max(1) as i32;
            let focus = pick_focus(concepts, focus_n as usize, rotation_idx, answered, &prev_focus);
            plan = StoredPlan {
                date: today,
                day_index: plan.day_index + 1,
                rotation_idx,
                stage: "flashcards".to_string(),
                focus,
                focus_index: 0,
                completed_date: plan.completed_date,
            };
            self.set_config(PLAN_KEY, &plan)?;
        }

        let focus = if plan.focus.is_empty() {
            pick_focus(concepts, focus_n as usize, plan.rotation_idx, answered, &[])
        } else {
            plan.focus.clone()
        };
        st.day_index = plan.day_index.max(1);
        st.stage = if plan.stage.is_empty() {
            "flashcards".to_string()
        } else {
            plan.stage.clone()
        };
        st.focus_subjects = focus.clone();
        // Current flashcards->test cycle (when the exam is near, there are several).
        st.focus_total = focus.len() as i32;
        let fi = plan.focus_index.clamp(0, (focus.len() as i32 - 1).max(0));
        st.focus_index = fi;
        let current = focus.get(fi as usize).cloned().unwrap_or_default();
        if !current.is_empty() {
            // CARS now has flashcards too, so it targets weak subtopics like any
            // other subject (mapped to their flashcard tags in weak_subtopics).
            st.weak_subtopics = weak_subtopics(concepts, &current, 4);
        }
        st.current_focus = current;
        Ok(st)
    }
}
