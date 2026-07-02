// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Proficiency channel (False Confidence Fix).
//!
//! Memory/confidence is self-report-driven and left to FSRS. Proficiency is the
//! second, fully independent channel: objective performance on application
//! questions. The two never cross — self-report can't move the proficiency
//! score, and objective correctness can't move confidence. Progression requires
//! BOTH (the dual-mastery gate).
//!
//! Scoring model:
//!   * each concept bucket has an Elo ability, updated per answered question;
//!   * a question's rating comes from its difficulty tier (1..5);
//!   * proficiency is reported as the model's estimated accuracy on a
//!     medium-difficulty (tier 3) item — an interpretable 0-100 number;
//!   * ONLY correctness drives the score. Answer time and keystroke activity are
//!     not collected or used anywhere.
//!
//! Storage is a local `question_outcome` table, created lazily and kept OUTSIDE
//! the synced schema. Nothing here touches card data, the revlog, or scheduling.

use rusqlite::params;
use serde::Deserialize;

use crate::prelude::*;

/// Starting Elo ability for a concept with no objective data.
const ELO_START: f64 = 1200.0;
/// Elo update step size once a concept has some history.
const ELO_K: f64 = 32.0;
/// Larger step size while a concept is still "provisional" (few answers), so a
/// handful of questions can move the estimate meaningfully — standard practice
/// for provisional ratings.
const ELO_K_PROVISIONAL: f64 = 64.0;
/// Number of early answers treated as provisional (higher-K) for a concept.
const PROVISIONAL_GAMES: usize = 5;
/// Elo divisor (standard 400-point scale).
const ELO_SCALE: f64 = 400.0;
/// Rating of a medium (tier-3) question; proficiency is reported as expected
/// accuracy against this reference so the number is interpretable.
const REFERENCE_RATING: f64 = 1400.0;
/// Proficiency (0-100) at/above which a concept is proficiency-mastered.
pub(super) const MASTERY_PROFICIENCY: f64 = 80.0;
/// Default number of questions in a generated test.
const DEFAULT_TEST_LEN: usize = 10;
/// Questions drawn per concept bucket in a single test.
const PER_BUCKET: usize = 2;
/// Self-report (1-10) at/above which a concept counts as "high confidence".
const HIGH_SELF_REPORT: f64 = 7.0;

/// Rating of a question in the given difficulty tier (1..5 -> 1000..1800).
fn difficulty_rating(difficulty: u32) -> f64 {
    800.0 + 200.0 * difficulty.clamp(1, 5) as f64
}

/// Logistic expected score of `ability` against `opponent` on the Elo scale.
fn expected(ability: f64, opponent: f64) -> f64 {
    1.0 / (1.0 + 10f64.powf((opponent - ability) / ELO_SCALE))
}

/// One question in the embedded, misconception-tagged bank.
#[derive(Deserialize)]
struct SeedQuestion {
    #[allow(dead_code)]
    subject: String,
    topic: String,
    difficulty: u32,
    kind: String,
    stem: String,
    choices: Vec<SeedChoice>,
    correct_index: u32,
}

#[derive(Deserialize)]
struct SeedChoice {
    text: String,
    misconception: String,
}

static QUESTION_BANK_JSON: &str = include_str!("mcat_questions.json");

fn load_bank() -> Vec<SeedQuestion> {
    serde_json::from_str(QUESTION_BANK_JSON).expect("embedded question bank is valid JSON")
}

/// Normalize a topic label so bank topics match collection concept leaves
/// regardless of underscores/spacing/case (e.g. "Amino_Acids" == "amino acids").
fn normalize_topic(s: &str) -> String {
    s.replace(['_', '-'], " ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

/// Derived proficiency for one concept bucket.
#[derive(Debug, Default, Clone, Copy)]
pub(super) struct ProficiencyStat {
    /// Estimated accuracy at medium difficulty, 0-100.
    pub proficiency: f64,
    /// The bucket's raw Elo ability (~800..1800), used for the aggregate score.
    pub elo: f64,
    pub answered: i64,
    /// Next difficulty tier we'd probe (adaptive escalation), 1..5.
    pub next_difficulty: u32,
    /// False until at least one objective question has been answered.
    pub has_value: bool,
}

/// Convert an Elo ability into the interpretable proficiency percentage
/// (expected accuracy on a medium/tier-3 reference question), 0-100.
pub(super) fn proficiency_from_elo(elo: f64) -> f64 {
    (100.0 * expected(elo, REFERENCE_RATING)).clamp(0.0, 100.0)
}

impl Collection {
    /// Lazily create the local objective-outcome table (off the synced schema).
    pub(super) fn ensure_question_tables(&self) -> Result<()> {
        self.storage.db().execute_batch(
            "CREATE TABLE IF NOT EXISTS question_outcome (
                id INTEGER PRIMARY KEY,
                ts INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                bucket TEXT NOT NULL,
                difficulty INTEGER NOT NULL,
                correct INTEGER NOT NULL,
                chosen_misconception TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_question_outcome_bucket
                ON question_outcome (bucket);",
        )?;
        Ok(())
    }

    /// Replay a bucket's objective outcomes into an Elo ability and derive the
    /// reported proficiency, sample count, and next probe difficulty.
    pub(super) fn bucket_proficiency(&self, bucket: &str) -> Result<ProficiencyStat> {
        self.ensure_question_tables()?;
        let mut stmt = self.storage.db().prepare(
            "SELECT difficulty, correct
             FROM question_outcome WHERE bucket = ? ORDER BY id ASC",
        )?;
        let rows: Vec<(u32, bool)> = stmt
            .query_map(params![bucket], |r| {
                Ok((r.get::<_, i64>(0)? as u32, r.get::<_, i64>(1)? != 0))
            })?
            .collect::<std::result::Result<_, _>>()?;
        drop(stmt);

        if rows.is_empty() {
            return Ok(ProficiencyStat {
                next_difficulty: 2,
                ..Default::default()
            });
        }

        let mut ability = ELO_START;
        for (i, (difficulty, correct)) in rows.iter().enumerate() {
            let k = if i < PROVISIONAL_GAMES {
                ELO_K_PROVISIONAL
            } else {
                ELO_K
            };
            let e = expected(ability, difficulty_rating(*difficulty));
            ability += k * (if *correct { 1.0 } else { 0.0 } - e);
        }
        let proficiency = (100.0 * expected(ability, REFERENCE_RATING)).clamp(0.0, 100.0);
        let answered = rows.len() as i64;

        // Adaptive next difficulty: the tier nearest the current ability, bumped
        // one level once proficiency-mastered so we escalate toward the edge.
        let base_tier = (((ability - 800.0) / 200.0).round() as i64).clamp(1, 5) as u32;
        let next_difficulty = if proficiency >= MASTERY_PROFICIENCY {
            (base_tier + 1).min(5)
        } else {
            base_tier
        };

        Ok(ProficiencyStat {
            proficiency,
            elo: ability,
            answered,
            next_difficulty,
            has_value: true,
        })
    }

    /// Build an adaptive, stratified practice test from the bank, matched to the
    /// collection's concept buckets. Sampling deliberately spans the confidence
    /// spectrum: high-self-report-but-untested concepts get a calibration probe
    /// first (that is exactly where false confidence hides), low-proficiency
    /// concepts get remediation next, and mastered concepts get an occasional
    /// misconception trap to guard against overconfident slips.
    pub(crate) fn generate_proficiency_test_inner(
        &mut self,
        input: anki_proto::confidence::GenerateTestRequest,
    ) -> Result<anki_proto::confidence::GeneratedTest> {
        use anki_proto::confidence::GeneratedTest;

        self.ensure_question_tables()?;

        let max = if input.max_questions == 0 {
            DEFAULT_TEST_LEN
        } else {
            input.max_questions as usize
        };

        let bank = load_bank();
        if bank.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "The question bank is empty.".to_string(),
            });
        }

        // Collection concept buckets (leaf topic) reachable from cards.
        let buckets = self.collection_concept_buckets()?;
        if buckets.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "No concept-tagged cards found. Tag your cards hierarchically \
                         (e.g. Subject::Topic) to unlock proficiency testing."
                    .to_string(),
            });
        }

        // Priority-scored candidate questions across buckets.
        let mut candidates: Vec<(u8, anki_proto::confidence::Question)> = Vec::new();
        for bucket in &buckets {
            let matches: Vec<(usize, &SeedQuestion)> = bank
                .iter()
                .enumerate()
                .filter(|(_, q)| normalize_topic(&q.topic) == normalize_topic(&bucket.topic))
                .collect();
            if matches.is_empty() {
                continue;
            }

            let prof = self.bucket_proficiency(&bucket.key)?;
            let self_report = self.bucket_self_report(&bucket.key)?;
            let high_confidence = self_report.map(|v| v >= HIGH_SELF_REPORT).unwrap_or(false);

            // Target difficulty + selection priority (lower = surfaced first).
            let (target, priority) = if !prof.has_value {
                if high_confidence {
                    (3, 0) // calibration check on a confident-but-untested claim
                } else {
                    (2, 2) // gentle warm-up start
                }
            } else if prof.proficiency < MASTERY_PROFICIENCY {
                (prof.next_difficulty, 1) // remediation at their edge
            } else {
                (prof.next_difficulty, 3) // mastered: rare escalation/spot-check
            };

            let mastered = prof.has_value && prof.proficiency >= MASTERY_PROFICIENCY;
            let picks = select_near(&matches, target, PER_BUCKET);
            for (offset, (idx, q)) in picks.into_iter().enumerate() {
                // The last pick for a confident/mastered concept becomes a trap:
                // its hardest-tier misconception distractors spot-check for slips.
                let is_trap = mastered && offset + 1 == PER_BUCKET;
                candidates.push((priority, to_proto_question(idx, q, &bucket.key, is_trap)));
            }
        }

        if candidates.is_empty() {
            return Ok(GeneratedTest {
                questions: vec![],
                reason: "No bank questions match your current concepts yet.".to_string(),
            });
        }

        candidates.sort_by_key(|(p, _)| *p);
        let questions: Vec<_> = candidates.into_iter().take(max).map(|(_, q)| q).collect();

        Ok(GeneratedTest {
            questions,
            reason: String::new(),
        })
    }

    /// Record one objective-question outcome and return the bucket's refreshed
    /// proficiency. Correctness alone drives the Elo score. Never touches cards,
    /// the revlog, or scheduling.
    pub(crate) fn record_question_outcome_inner(
        &mut self,
        input: anki_proto::confidence::RecordQuestionOutcomeRequest,
    ) -> Result<anki_proto::confidence::QuestionOutcome> {
        self.ensure_question_tables()?;
        let ts = TimestampMillis::now().0;
        self.storage.db().execute(
            "INSERT INTO question_outcome
                (ts, question_id, bucket, difficulty, correct, chosen_misconception)
             VALUES (?, ?, ?, ?, ?, ?)",
            params![
                ts,
                input.question_id,
                input.bucket,
                input.difficulty,
                input.correct as i64,
                input.chosen_misconception,
            ],
        )?;

        let prof = self.bucket_proficiency(&input.bucket)?;
        Ok(anki_proto::confidence::QuestionOutcome {
            bucket: input.bucket,
            proficiency: prof.proficiency,
            questions_answered: prof.answered.max(0) as u32,
            next_difficulty: prof.next_difficulty,
        })
    }

    /// Mean self-report (1-10) for a bucket, from the native revlog ease history.
    /// This is the confidence channel — no behavioral data is involved.
    pub(super) fn bucket_self_report(&self, bucket: &str) -> Result<Option<f64>> {
        self.bucket_ease_prior(bucket)
    }

    /// Concept buckets reachable from the collection's cards (deduped), each as
    /// (bucket key, subject, leaf topic).
    fn collection_concept_buckets(&self) -> Result<Vec<ConceptBucketRef>> {
        use std::collections::BTreeMap;

        use super::first_hierarchical_tag;
        use super::split_concept;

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
                let key = format!("tag:{tag}");
                map.entry(key.clone()).or_insert_with(|| {
                    let (subject, topic) = split_concept(&tag);
                    ConceptBucketRef {
                        key,
                        subject,
                        topic,
                    }
                });
            }
        }
        Ok(map.into_values().collect())
    }
}

struct ConceptBucketRef {
    key: String,
    #[allow(dead_code)]
    subject: String,
    topic: String,
}

/// Pick up to `n` bank questions nearest `target` difficulty (closest tier
/// first; higher difficulty breaks ties so escalation is preferred).
fn select_near<'a>(
    matches: &[(usize, &'a SeedQuestion)],
    target: u32,
    n: usize,
) -> Vec<(usize, &'a SeedQuestion)> {
    let mut sorted: Vec<(usize, &SeedQuestion)> = matches.to_vec();
    sorted.sort_by_key(|(_, q)| {
        let diff = q.difficulty as i64 - target as i64;
        (diff.abs(), -(q.difficulty as i64))
    });
    sorted.into_iter().take(n).collect()
}

/// Convert a bank question into the proto message, keyed to a collection bucket.
/// The stable question id is the bank index + 1.
fn to_proto_question(
    idx: usize,
    q: &SeedQuestion,
    bucket_key: &str,
    is_trap: bool,
) -> anki_proto::confidence::Question {
    use anki_proto::confidence::Choice;
    use anki_proto::confidence::Question;
    use anki_proto::confidence::QuestionKind;

    let kind = match q.kind.as_str() {
        "frq" => QuestionKind::Frq,
        _ => QuestionKind::Mc,
    };
    let (subject, topic) =
        super::split_concept(bucket_key.strip_prefix("tag:").unwrap_or(bucket_key));
    Question {
        id: idx as i64 + 1,
        bucket: bucket_key.to_string(),
        subject,
        topic,
        difficulty: q.difficulty,
        kind: kind as i32,
        stem: q.stem.clone(),
        choices: q
            .choices
            .iter()
            .map(|c| Choice {
                text: c.text.clone(),
                misconception: c.misconception.clone(),
            })
            .collect(),
        correct_index: q.correct_index,
        is_trap,
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::tests::NoteAdder;

    fn add_tagged(col: &mut Collection, tag: &str) -> CardId {
        let mut note = NoteAdder::basic(col).note();
        note.tags = vec![tag.to_string()];
        col.add_note(&mut note, DeckId(1)).unwrap();
        col.storage.all_cards_of_note(note.id).unwrap()[0].id
    }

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
        }
    }

    #[test]
    fn embedded_bank_parses() {
        let bank = load_bank();
        assert!(bank.len() >= 10, "expected a seeded bank, got {}", bank.len());
        // Every MC question has a valid correct index and its correct choice
        // carries no misconception (distractors do).
        for q in &bank {
            assert!((q.correct_index as usize) < q.choices.len());
            assert!(q.choices[q.correct_index as usize].misconception.is_empty());
        }
    }

    #[test]
    fn correct_answers_raise_proficiency_wrong_lower_it() {
        let mut col = Collection::new();
        let bucket = "tag:Test::Topic";

        for _ in 0..6 {
            let _ = col.record_question_outcome_inner(outcome(bucket, 3, true)).unwrap();
        }
        let strong = col.bucket_proficiency(bucket).unwrap();

        let bucket2 = "tag:Test::Other";
        for _ in 0..6 {
            let _ = col
                .record_question_outcome_inner(outcome(bucket2, 3, false))
                .unwrap();
        }
        let weak = col.bucket_proficiency(bucket2).unwrap();

        assert!(strong.has_value && weak.has_value);
        assert!(
            strong.proficiency > weak.proficiency,
            "all-correct {} should exceed all-wrong {}",
            strong.proficiency,
            weak.proficiency
        );
        assert!(strong.proficiency > 50.0);
        assert!(weak.proficiency < 50.0);
    }

    #[test]
    fn no_objective_data_abstains() {
        let col = Collection::new();
        let prof = col.bucket_proficiency("tag:Nothing::Here").unwrap();
        assert!(!prof.has_value);
        assert_eq!(prof.answered, 0);
    }

    #[test]
    fn test_generator_matches_bank_topics_to_collection_buckets() {
        let mut col = Collection::new();
        add_tagged(&mut col, "MileDown::Biochemistry::Enzymes");
        add_tagged(&mut col, "MileDown::Physics::Optics");

        let test = col
            .generate_proficiency_test_inner(anki_proto::confidence::GenerateTestRequest {
                max_questions: 10,
            })
            .unwrap();
        assert!(
            !test.questions.is_empty(),
            "bank should match Enzymes/Optics: {}",
            test.reason
        );
        assert!(test
            .questions
            .iter()
            .all(|q| q.bucket.starts_with("tag:") && !q.choices.is_empty()));
    }

    #[test]
    fn empty_collection_yields_no_questions_with_reason() {
        let mut col = Collection::new();
        let test = col
            .generate_proficiency_test_inner(anki_proto::confidence::GenerateTestRequest {
                max_questions: 5,
            })
            .unwrap();
        assert!(test.questions.is_empty());
        assert!(!test.reason.is_empty());
    }
}
