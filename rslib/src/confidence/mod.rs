// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Two parallel, independent channels (False Confidence Fix).
//!
//!   * MEMORY / CONFIDENCE — self-report only. The student's 1-10 rating drives
//!     FSRS scheduling as usual; we read it back from the native revlog ease
//!     history. Answer time and keystroke activity are NOT collected and NEVER
//!     affect confidence.
//!   * PROFICIENCY — objective only (see `proficiency`). Correctness on
//!     application questions drives a per-concept Elo score. Nothing
//!     self-reported can move it.
//!
//! This module builds the dashboard overview: per-concept memory (FSRS
//! retrievability) and self-report (revlog ease), the proficiency channel, and
//! the three product scores. It is read-only over the collection and never
//! touches card data, the revlog, or scheduling.

mod proficiency;
mod service;

use std::collections::HashMap;

use fsrs::FSRS;
use fsrs::FSRS5_DEFAULT_DECAY;
use rusqlite::params;

use crate::prelude::*;

/// FSRS-memory level (on the 1-10 = 1+9*R scale) at/above which a concept is
/// considered memory-mastered (R >= ~0.78).
const MEMORY_MASTERY_10: f64 = 8.0;
/// Self-report (1-10) at/above which the student's own rating "concurs" with a
/// mastery verdict — the third leg of the dual-mastery gate.
const CONCUR_SELF_REPORT: f64 = 7.0;

impl Collection {
    /// Per-bucket self-report prior derived from Anki's own revlog history. We
    /// average the bucket's historical grades — converted from Anki's 1-4 ease
    /// buttons to 1-10 midpoints — as the concept's self-reported confidence.
    ///
    /// This is read-only over the native `revlog`/`notes` tables and only the
    /// `ease` grade is used; answer duration (`revlog.time`) is ignored. Only
    /// tag buckets are supported (our topic buckets are tag-driven); other
    /// bucket kinds return None.
    pub(super) fn bucket_ease_prior(&self, bucket: &str) -> Result<Option<f64>> {
        let Some(tag) = bucket.strip_prefix("tag:") else {
            return Ok(None);
        };
        // Anki stores note tags space-separated with leading/trailing spaces.
        let pattern = format!("% {tag} %");
        self.storage
            .db()
            .query_row(
                "SELECT count(*),
                        coalesce(avg(CASE r.ease
                            WHEN 1 THEN 1.25 WHEN 2 THEN 3.75
                            WHEN 3 THEN 6.25 WHEN 4 THEN 8.75 END), 0)
                 FROM revlog r
                 JOIN cards c ON c.id = r.cid
                 JOIN notes n ON n.id = c.nid
                 WHERE r.ease BETWEEN 1 AND 4
                   AND r.type IN (0, 1, 2, 3)
                   AND (' ' || n.tags || ' ') LIKE ?",
                params![pattern],
                |r| {
                    let n: i64 = r.get(0)?;
                    let mean: f64 = r.get(1)?;
                    Ok((n > 0).then_some(mean))
                },
            )
            .map_err(Into::into)
    }

    /// Whole-collection read for the dashboard. Aggregates per-concept-bucket
    /// memory (FSRS retrievability), self-report (revlog ease), and proficiency,
    /// plus the three product scores in one place so the UI is a pure renderer —
    /// it never re-derives numbers with its own SQL, and never fabricates a
    /// value: Performance and Readiness abstain (has_value=false) until their
    /// inputs exist.
    pub(crate) fn concept_overview_inner(
        &mut self,
    ) -> Result<anki_proto::confidence::ConceptOverviewResponse> {
        use anki_proto::confidence::ConceptOverviewResponse;
        use anki_proto::confidence::ConceptStat;

        let total_cards = self
            .storage
            .db()
            .query_row("SELECT count(*) FROM cards", [], |r| r.get::<_, i64>(0))?
            as u32;
        let reviews_total = self.storage.db().query_row(
            "SELECT count(*) FROM revlog WHERE type IN (0, 1, 2, 3)",
            [],
            |r| r.get::<_, i64>(0),
        )? as u32;
        let timing = self.timing_today()?;
        // Count DISTINCT cards reviewed today, not total review events, so a card
        // that comes back (learning steps, relearn, or the remediation mixer)
        // isn't double-counted in the dashboard "Cards reviewed" tile.
        let day_start_ms = timing.next_day_at.adding_secs(-86_400).as_millis().0;
        let reviews_today = self.storage.db().query_row(
            "SELECT count(DISTINCT cid) FROM revlog WHERE id >= ? AND type IN (0,1,2,3)",
            params![day_start_ms],
            |r| r.get::<_, i64>(0),
        )? as u32;

        // 1. card -> concept bucket, accumulating per-card FSRS memory (R).
        let mut card_stmt = self
            .storage
            .db()
            .prepare("SELECT c.id, n.tags FROM cards c JOIN notes n ON n.id = c.nid")?;
        let card_rows: Vec<(i64, String)> = card_stmt
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?
            .collect::<std::result::Result<_, _>>()?;
        drop(card_stmt);

        let fsrs = FSRS::new(None).unwrap();
        let mut buckets: HashMap<String, BucketAcc> = HashMap::new();
        let mut all_memory: Vec<f64> = Vec::new();

        for (cid, tags) in card_rows {
            let Some(tag) = first_hierarchical_tag(&tags) else {
                continue;
            };
            let (subject, topic) = split_concept(&tag);
            let acc = buckets
                .entry(format!("tag:{tag}"))
                .or_insert_with(|| BucketAcc {
                    subject,
                    topic,
                    ..Default::default()
                });
            acc.card_count += 1;
            if let Some(card) = self.storage.get_card(CardId(cid))? {
                if let Some(state) = card.memory_state {
                    let elapsed = card.seconds_since_last_review(&timing).unwrap_or_default();
                    let r = fsrs.current_retrievability_seconds(
                        state.into(),
                        elapsed,
                        card.decay.unwrap_or(FSRS5_DEFAULT_DECAY),
                    ) as f64;
                    acc.mem_sum += r;
                    acc.mem_count += 1;
                    all_memory.push(r);
                }
            }
        }

        // 2. native revlog review counts per bucket.
        let mut rev_stmt = self.storage.db().prepare(
            "SELECT n.tags FROM revlog r
             JOIN cards c ON c.id = r.cid
             JOIN notes n ON n.id = c.nid
             WHERE r.type IN (0, 1, 2, 3)",
        )?;
        let rev_tags: Vec<String> = rev_stmt
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        drop(rev_stmt);
        for tags in rev_tags {
            if let Some(tag) = first_hierarchical_tag(&tags) {
                if let Some(acc) = buckets.get_mut(&format!("tag:{tag}")) {
                    acc.review_count += 1;
                }
            }
        }

        // 3. self-report (revlog ease), proficiency, and the dual-mastery gate.
        let mut concepts: Vec<ConceptStat> = Vec::with_capacity(buckets.len());
        let mut all_elo: Vec<f64> = Vec::new();
        let mut buckets_with_both = 0u32;
        for (bucket, a) in buckets {
            let memory = if a.mem_count > 0 {
                1.0 + 9.0 * (a.mem_sum / a.mem_count as f64)
            } else {
                0.0
            };
            let has_memory = a.mem_count > 0;

            let reported = self.bucket_ease_prior(&bucket)?;
            let prof = self.bucket_proficiency(&bucket)?;
            if prof.has_value {
                all_elo.push(prof.elo);
            }
            if prof.has_value && has_memory {
                buckets_with_both += 1;
            }

            // Dual-mastery gate: memory mastery AND proficiency mastery AND the
            // student's self-report concurs.
            let concurs = match reported {
                Some(v) => v >= CONCUR_SELF_REPORT,
                None => has_memory && memory >= MEMORY_MASTERY_10,
            };
            let mastered = has_memory
                && memory >= MEMORY_MASTERY_10
                && prof.has_value
                && prof.proficiency >= proficiency::MASTERY_PROFICIENCY
                && concurs;

            concepts.push(ConceptStat {
                bucket,
                subject: a.subject,
                topic: a.topic,
                card_count: a.card_count,
                review_count: a.review_count,
                mean_reported: reported.unwrap_or(0.0),
                has_reported: reported.is_some(),
                memory,
                has_memory,
                proficiency: prof.proficiency,
                has_proficiency: prof.has_value,
                questions_answered: prof.answered.max(0) as u32,
                mastered,
            });
        }
        concepts.sort_by(|x, y| x.subject.cmp(&y.subject).then(x.topic.cmp(&y.topic)));
        let concepts_studied = concepts.iter().filter(|c| c.review_count > 0).count() as u32;
        let total_buckets = concepts.len();

        let memory = memory_score(&all_memory, total_cards);
        let performance = performance_score(&all_elo, total_buckets);
        let readiness = readiness_score(&memory, &performance, buckets_with_both, total_buckets);

        Ok(ConceptOverviewResponse {
            concepts,
            memory: Some(memory),
            performance: Some(performance),
            readiness: Some(readiness),
            total_cards,
            reviews_today,
            reviews_total,
            concepts_studied,
        })
    }
}

/// Mutable accumulator for one concept bucket while building the overview.
#[derive(Default)]
struct BucketAcc {
    subject: String,
    topic: String,
    card_count: u32,
    review_count: u32,
    mem_sum: f64,
    mem_count: u32,
}

/// First hierarchical (containing `::`) tag in a space-separated tag string.
pub(super) fn first_hierarchical_tag(tags: &str) -> Option<String> {
    tags.split_whitespace()
        .find(|t| t.contains("::"))
        .map(str::to_string)
}

/// Split a hierarchical tag into (subject, leaf topic) display labels,
/// dropping a leading deck-name segment (e.g. `MileDown::Biochem::Enzymes`
/// -> ("Biochem", "Enzymes")).
pub(super) fn split_concept(tag: &str) -> (String, String) {
    let parts: Vec<&str> = tag.split("::").filter(|p| !p.is_empty()).collect();
    let humanize = |s: &str| s.replace('_', " ");
    match parts.as_slice() {
        [] => (tag.to_string(), tag.to_string()),
        [only] => (humanize(only), humanize(only)),
        [a, b] => (humanize(a), humanize(b)),
        [_, subject, .., leaf] => (humanize(subject), humanize(leaf)),
    }
}

/// Memory score from FSRS retrievability across reviewed cards. Abstains when
/// too few cards have memory state (the give-up rule). `point`/`low`/`high` are
/// retention percentages (0-100).
fn memory_score(rs: &[f64], total_cards: u32) -> anki_proto::confidence::ScoreEstimate {
    use anki_proto::confidence::ScoreEstimate;
    const MIN_CARDS: usize = 20;
    let coverage = if total_cards > 0 {
        (rs.len() as f64 / total_cards as f64).min(1.0)
    } else {
        0.0
    };
    if rs.len() < MIN_CARDS {
        return ScoreEstimate {
            has_value: false,
            coverage,
            reason: "Not enough reviews yet — study a little to unlock your memory score."
                .to_string(),
            ..Default::default()
        };
    }
    let n = rs.len() as f64;
    let mean = rs.iter().sum::<f64>() / n;
    let sd = (rs.iter().map(|r| (r - mean).powi(2)).sum::<f64>() / n).sqrt();
    let pct = |v: f64| (v * 100.0).clamp(0.0, 100.0);
    ScoreEstimate {
        has_value: true,
        point: pct(mean),
        low: pct(mean - sd),
        high: pct(mean + sd),
        coverage,
        sureness: coverage,
        reason: String::new(),
    }
}

/// Performance score: mean objective Elo ability across concepts that have any
/// objective data, reported on the raw Elo scale (~800..1800) so the dashboard
/// "Proficiency Elo" tile shows a real rating. Abstains until at least one
/// concept has been probed (the give-up rule) so we never fabricate a number.
fn performance_score(elos: &[f64], total_buckets: usize) -> anki_proto::confidence::ScoreEstimate {
    use anki_proto::confidence::ScoreEstimate;
    let coverage = if total_buckets > 0 {
        (elos.len() as f64 / total_buckets as f64).min(1.0)
    } else {
        0.0
    };
    if elos.is_empty() {
        return ScoreEstimate {
            has_value: false,
            coverage,
            reason: "Take a practice test to unlock your performance score — it grades \
                     application, not just recall."
                .to_string(),
            ..Default::default()
        };
    }
    let n = elos.len() as f64;
    let mean = elos.iter().sum::<f64>() / n;
    let sd = (elos.iter().map(|p| (p - mean).powi(2)).sum::<f64>() / n).sqrt();
    let clamp = |v: f64| v.clamp(400.0, 2400.0);
    ScoreEstimate {
        has_value: true,
        point: clamp(mean),
        low: clamp(mean - sd),
        high: clamp(mean + sd),
        coverage,
        sureness: coverage,
        reason: String::new(),
    }
}

/// Readiness score: projects test-day readiness only when BOTH channels exist
/// (memory and performance) with enough joint coverage to project from. It
/// weights performance above memory, since applying a concept is the harder,
/// exam-relevant skill. Abstains otherwise rather than guessing.
fn readiness_score(
    memory: &anki_proto::confidence::ScoreEstimate,
    performance: &anki_proto::confidence::ScoreEstimate,
    buckets_with_both: u32,
    total_buckets: usize,
) -> anki_proto::confidence::ScoreEstimate {
    use anki_proto::confidence::ScoreEstimate;
    const MIN_JOINT_COVERAGE: f64 = 0.3;
    let coverage = if total_buckets > 0 {
        buckets_with_both as f64 / total_buckets as f64
    } else {
        0.0
    };
    if !memory.has_value || !performance.has_value || coverage < MIN_JOINT_COVERAGE {
        return ScoreEstimate {
            has_value: false,
            coverage,
            reason: "Locked until enough concepts have both a memory and a performance \
                     signal to project readiness from."
                .to_string(),
            ..Default::default()
        };
    }
    // Performance is on the Elo scale; convert to a percentage before blending
    // it with memory (a retention %).
    let perf_pct = proficiency::proficiency_from_elo(performance.point);
    let perf_low = proficiency::proficiency_from_elo(performance.low);
    let perf_high = proficiency::proficiency_from_elo(performance.high);
    let clamp = |v: f64| v.clamp(0.0, 100.0);
    ScoreEstimate {
        has_value: true,
        point: clamp(0.4 * memory.point + 0.6 * perf_pct),
        low: clamp(0.4 * memory.low + 0.6 * perf_low),
        high: clamp(0.4 * memory.high + 0.6 * perf_high),
        coverage,
        sureness: coverage.min(performance.sureness),
        reason: String::new(),
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::tests::NoteAdder;

    /// Add a card carrying `tag` and return its card id.
    fn add_tagged(col: &mut Collection, tag: &str) -> CardId {
        let mut note = NoteAdder::basic(col).note();
        note.tags = vec![tag.to_string()];
        col.add_note(&mut note, DeckId(1)).unwrap();
        col.storage.all_cards_of_note(note.id).unwrap()[0].id
    }

    #[test]
    fn overview_of_empty_collection_abstains() {
        let mut col = Collection::new();
        let ov = col.concept_overview_inner().unwrap();
        assert!(ov.concepts.is_empty());
        assert_eq!(ov.total_cards, 0);
        // No fabricated numbers: every score abstains until it has inputs.
        assert!(!ov.memory.unwrap().has_value);
        assert!(!ov.performance.unwrap().has_value);
        assert!(!ov.readiness.unwrap().has_value);
    }

    #[test]
    fn overview_buckets_cards_by_hierarchical_tag() {
        let mut col = Collection::new();
        add_tagged(&mut col, "MileDown::Biochemistry::Enzymes");
        add_tagged(&mut col, "MileDown::Biochemistry::Enzymes");
        add_tagged(&mut col, "MileDown::Physics::Optics");

        let ov = col.concept_overview_inner().unwrap();
        assert_eq!(ov.total_cards, 3);
        assert_eq!(ov.concepts.len(), 2, "two distinct topic buckets");

        let enzymes = ov
            .concepts
            .iter()
            .find(|c| c.topic == "Enzymes")
            .expect("enzymes bucket present");
        assert_eq!(enzymes.subject, "Biochemistry");
        assert_eq!(enzymes.card_count, 2);
        assert_eq!(enzymes.review_count, 0);
        assert!(!enzymes.has_memory);
        assert!(!enzymes.has_proficiency);
        assert_eq!(ov.concepts_studied, 0);
    }

    #[test]
    fn overview_reports_self_report_from_revlog_ease() {
        use crate::revlog::RevlogEntry;
        use crate::revlog::RevlogReviewKind;
        let mut col = Collection::new();
        let cid = add_tagged(&mut col, "MileDown::Physics::Optics");
        // Two "Easy" (button 4) reviews in the native revlog.
        for i in 0..2 {
            let entry = RevlogEntry {
                id: crate::revlog::RevlogId(TimestampMillis::now().0 + i),
                cid,
                button_chosen: 4,
                review_kind: if i == 0 {
                    RevlogReviewKind::Learning
                } else {
                    RevlogReviewKind::Review
                },
                ease_factor: 2500,
                ..Default::default()
            };
            col.storage.add_revlog_entry(&entry, false).unwrap();
        }
        let ov = col.concept_overview_inner().unwrap();
        let optics = ov
            .concepts
            .iter()
            .find(|c| c.topic == "Optics")
            .expect("optics bucket present");
        assert!(optics.has_reported);
        assert!((optics.mean_reported - 8.75).abs() < 1e-6, "Easy -> 8.75");
        assert_eq!(optics.review_count, 2);
    }
}
