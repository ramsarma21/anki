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

mod flashcards;
mod proficiency;
mod service;
mod study_plan;

use std::collections::BTreeMap;
use std::collections::HashMap;

use fsrs::FSRS;
use fsrs::FSRS5_DEFAULT_DECAY;
use rusqlite::params;

use crate::prelude::*;
use crate::storage::card::data::CardData;

/// FSRS-memory level (on the 1-10 = 1+9*R scale) at/above which a concept is
/// considered memory-mastered (R >= 0.9 -> 1 + 9*0.9 = 9.1). Memory is the
/// self-report/FSRS leg of the dual-mastery gate; it is NOT an Elo.
const MEMORY_MASTERY_10: f64 = 9.1;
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
        // Normal topic buckets are `tag:<hierarchical tag>`; CARS skill buckets
        // (`cars:X`) map to their canonical flashcard tag so CARS self-report
        // works exactly like every other subject.
        let tag = if let Some(t) = bucket.strip_prefix("tag:") {
            t.to_string()
        } else if let Some(t) = cars_tag_for_bucket(bucket) {
            t.to_string()
        } else {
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
    /// memory (FSRS retrievability), self-report (revlog ease), and
    /// proficiency, plus the three product scores in one place so the UI is
    /// a pure renderer — it never re-derives numbers with its own SQL, and
    /// never fabricates a value: Performance and Readiness abstain
    /// (has_value=false) until their inputs exist.
    pub(crate) fn concept_overview_inner(
        &mut self,
    ) -> Result<anki_proto::confidence::ConceptOverviewResponse> {
        use anki_proto::confidence::ConceptOverviewResponse;
        use anki_proto::confidence::ConceptStat;

        // Fold flashcard reviews into each bucket's running Elo (memory stream)
        // before reading, so studied concepts reflect their latest retention.
        self.fold_all_memory_streams()?;

        // Dashboard activity counters (cards studied, coverage) count only reviews
        // since the last reset, so a reset zeroes them without deleting revlog.
        let epoch = self.memory_fold_epoch();

        let total_cards = self
            .storage
            .db()
            .query_row("SELECT count(*) FROM cards", [], |r| r.get::<_, i64>(0))?
            as u32;
        let reviews_total = self.storage.db().query_row(
            "SELECT count(*) FROM revlog WHERE type IN (0, 1, 2, 3) AND id > ?",
            params![epoch],
            |r| r.get::<_, i64>(0),
        )? as u32;
        let timing = self.timing_today()?;
        // Count DISTINCT cards reviewed today, not total review events, so a card
        // that comes back (learning steps, relearn, or the remediation mixer)
        // isn't double-counted in the dashboard "Cards reviewed" tile.
        let day_start_ms = timing.next_day_at.adding_secs(-86_400).as_millis().0;
        let reviews_today = self.storage.db().query_row(
            "SELECT count(DISTINCT cid) FROM revlog WHERE id >= ? AND id > ? AND type IN (0,1,2,3)",
            params![day_start_ms, epoch],
            |r| r.get::<_, i64>(0),
        )? as u32;

        // 1. card -> SUB-CONCEPT (leaf) bucket, accumulating per-card FSRS memory (R).
        //    Proficiency is tracked at this finest level; topics roll their
        //    sub-concepts up in step 4.
        // One combined query pulls each card's tags AND its FSRS `data` column,
        // so memory state is read inline instead of via a per-card get_card().
        // On a 50k-card deck that removed ~50k SQL round-trips and cut the
        // dashboard aggregation from ~1.1s to well under the 500ms target
        // (see evals/benchmark.py).
        let mut card_stmt = self.storage.db().prepare(
            "SELECT c.id, n.tags, c.data FROM cards c JOIN notes n ON n.id = c.nid",
        )?;
        let card_rows: Vec<(i64, String, String)> = card_stmt
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?
            .collect::<std::result::Result<_, _>>()?;
        drop(card_stmt);

        let fsrs = FSRS::new(None).unwrap();
        let mut subs: HashMap<String, SubAcc> = HashMap::new();
        let mut all_memory: Vec<f64> = Vec::new();

        for (cid, tags, data_str) in card_rows {
            let Some(tag) = first_hierarchical_tag(&tags) else {
                continue;
            };
            let (bucket_key, topic_key, subject, topic, subconcept) = resolve_card_bucket(&tag);
            let acc = subs.entry(bucket_key).or_insert_with(|| SubAcc {
                topic_key,
                subject,
                topic,
                subconcept,
                ..Default::default()
            });
            acc.card_count += 1;
            let data = CardData::from_str(&data_str);
            if let Some(state) = data.memory_state() {
                // Elapsed since last review: use the stored last-review time (the
                // common case); only for the rare card that has memory state but
                // no last-review time do we load the full card, so the result is
                // identical to the previous get_card path.
                let elapsed = match data.last_review_time {
                    Some(lrt) => timing.now.elapsed_secs_since(lrt) as u32,
                    None => self
                        .storage
                        .get_card(CardId(cid))?
                        .and_then(|c| c.seconds_since_last_review(&timing))
                        .unwrap_or_default(),
                };
                let r = fsrs.current_retrievability_seconds(
                    state.into(),
                    elapsed,
                    data.decay.unwrap_or(FSRS5_DEFAULT_DECAY),
                ) as f64;
                acc.mem_sum += r;
                acc.mem_count += 1;
                all_memory.push(r);
            }
        }

        // 2. native revlog review counts per sub-concept.
        let mut rev_stmt = self.storage.db().prepare(
            "SELECT n.tags FROM revlog r
             JOIN cards c ON c.id = r.cid
             JOIN notes n ON n.id = c.nid
             WHERE r.type IN (0, 1, 2, 3) AND r.id > ?",
        )?;
        let rev_tags: Vec<String> = rev_stmt
            .query_map(params![epoch], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<_, _>>()?;
        drop(rev_stmt);
        for tags in rev_tags {
            if let Some(tag) = first_hierarchical_tag(&tags) {
                let bucket_key = cars_bucket_for_tag(&tag)
                    .map(String::from)
                    .unwrap_or_else(|| format!("tag:{tag}"));
                if let Some(acc) = subs.get_mut(&bucket_key) {
                    acc.review_count += 1;
                }
            }
        }

        // 3. finalize each sub-concept (memory, self-report, proficiency) and group the
        //    sub-concepts under their parent topic.
        let mut topics: BTreeMap<String, TopicGroup> = BTreeMap::new();
        for (key, a) in subs {
            let has_memory = a.mem_count > 0;
            let memory = if has_memory {
                1.0 + 9.0 * (a.mem_sum / a.mem_count as f64)
            } else {
                0.0
            };
            let reported = self.bucket_ease_prior(&key)?;
            let prof = self.bucket_proficiency(&key)?;
            let group = topics
                .entry(a.topic_key.clone())
                .or_insert_with(|| TopicGroup {
                    subject: a.subject.clone(),
                    topic: a.topic.clone(),
                    subs: Vec::new(),
                });
            group.subs.push(SubFinal {
                key,
                name: a.subconcept,
                card_count: a.card_count,
                review_count: a.review_count,
                mem_sum: a.mem_sum,
                mem_count: a.mem_count,
                memory,
                has_memory,
                reported,
                prof,
            });
        }

        // 3b. CARS: inject as a first-class topic with three sub-concepts even
        //     when no flashcards exist, so the hub always shows it. Its Elo is
        //     fed only by CARS questions (bucket_proficiency below).
        {
            let group = topics
                .entry(CARS_TOPIC_KEY.to_string())
                .or_insert_with(|| TopicGroup {
                    subject: CARS_SUBJECT.to_string(),
                    topic: CARS_TOPIC.to_string(),
                    subs: Vec::new(),
                });
            for (key, name) in CARS_SUBTOPICS {
                // Skip subtopics that CARS flashcards already contributed (they
                // carry both memory and proficiency); only fill in the ones with
                // no flashcards yet, proficiency-only.
                if group.subs.iter().any(|s| s.key == key) {
                    continue;
                }
                let prof = self.bucket_proficiency(key)?;
                group.subs.push(SubFinal {
                    key: key.to_string(),
                    name: name.to_string(),
                    card_count: 0,
                    review_count: 0,
                    mem_sum: 0.0,
                    mem_count: 0,
                    memory: 0.0,
                    has_memory: false,
                    reported: None,
                    prof,
                });
            }
        }

        // 4. build one ConceptStat per topic, rolling up its sub-concepts.
        let mut concepts: Vec<ConceptStat> = Vec::with_capacity(topics.len());
        let mut all_elo: Vec<f64> = Vec::new();
        let mut buckets_with_both = 0u32;
        for (topic_key, mut group) in topics {
            group.subs.sort_by(|x, y| x.name.cmp(&y.name));

            let card_count: u32 = group.subs.iter().map(|s| s.card_count).sum();
            let review_count: u32 = group.subs.iter().map(|s| s.review_count).sum();

            // Memory: pooled FSRS retrievability across the topic's cards.
            let mem_sum: f64 = group.subs.iter().map(|s| s.mem_sum).sum();
            let mem_count: u32 = group.subs.iter().map(|s| s.mem_count).sum();
            let has_memory = mem_count > 0;
            let memory = if has_memory {
                1.0 + 9.0 * (mem_sum / mem_count as f64)
            } else {
                0.0
            };

            // Self-report: review-weighted mean of the sub-concepts' priors.
            let mut r_num = 0.0;
            let mut r_den = 0.0;
            for s in &group.subs {
                if let Some(v) = s.reported {
                    let w = s.review_count.max(1) as f64;
                    r_num += v * w;
                    r_den += w;
                }
            }
            let reported = (r_den > 0.0).then_some(r_num / r_den.max(1.0));

            // Topic axes: evidence-weighted means over the sub-concepts.
            //   * TOTAL P (the front-page number): weighted by questions answered.
            //   * Reasoning / Memory Elos: each weighted within its own axis.
            let mut p_num = 0.0;
            let mut p_den = 0.0;
            let mut r_num = 0.0;
            let mut r_den = 0.0;
            let mut m_num = 0.0;
            let mut m_den = 0.0;
            let mut questions_answered = 0u32;
            let mut knowledge_answered = 0u32;
            let mut reasoning_answered = 0u32;
            for s in &group.subs {
                questions_answered += s.prof.answered.max(0) as u32;
                knowledge_answered += s.prof.knowledge_answered.max(0) as u32;
                reasoning_answered += s.prof.reasoning_answered.max(0) as u32;
                if s.prof.has_value {
                    let w = s.prof.answered.max(1) as f64;
                    p_num += s.prof.elo * w;
                    p_den += w;
                }
                if s.prof.has_reasoning {
                    let w = s.prof.reasoning_answered.max(1) as f64;
                    r_num += s.prof.reasoning_elo * w;
                    r_den += w;
                }
                if s.prof.has_memory_elo {
                    let w = s.review_count.max(1) as f64;
                    m_num += s.prof.memory_elo * w;
                    m_den += w;
                }
            }
            let has_proficiency = p_den > 0.0;
            let topic_p = if has_proficiency { p_num / p_den } else { 0.0 };
            let has_reasoning = r_den > 0.0;
            let topic_reasoning = if has_reasoning { r_num / r_den } else { 0.0 };
            let has_memory_elo = m_den > 0.0;
            let topic_memory_elo = if has_memory_elo { m_num / m_den } else { 0.0 };
            let proficiency = if has_proficiency {
                proficiency::proficiency_from_elo(topic_p)
            } else {
                0.0
            };
            let rung = if has_proficiency {
                proficiency::rung_for(topic_p, topic_memory_elo, topic_reasoning)
            } else {
                0
            };
            if has_proficiency {
                all_elo.push(topic_p);
            }
            if has_proficiency && has_memory {
                buckets_with_both += 1;
            }

            // Dual-mastery: FSRS memory mastered AND reasoning exam-ready AND
            // the student's self-report concurs.
            let mastered =
                mastery_gate(memory, has_memory, topic_reasoning, has_reasoning, reported);

            let subconcepts: Vec<anki_proto::confidence::SubconceptStat> = group
                .subs
                .iter()
                .map(|s| {
                    let sub_mastered = mastery_gate(
                        s.memory,
                        s.has_memory,
                        s.prof.reasoning_elo,
                        s.prof.has_reasoning,
                        s.reported,
                    );
                    anki_proto::confidence::SubconceptStat {
                        bucket: s.key.clone(),
                        name: s.name.clone(),
                        elo: if s.prof.has_value { s.prof.elo } else { 0.0 },
                        has_elo: s.prof.has_value,
                        proficiency: s.prof.proficiency,
                        questions_answered: s.prof.answered.max(0) as u32,
                        mastered: sub_mastered,
                        level: if s.prof.has_value {
                            proficiency::elo_level_label(s.prof.elo).to_string()
                        } else {
                            String::new()
                        },
                        memory: s.memory,
                        has_memory: s.has_memory,
                        memory_elo: if s.prof.has_memory_elo {
                            s.prof.memory_elo
                        } else {
                            0.0
                        },
                        has_memory_elo: s.prof.has_memory_elo,
                        reasoning_elo: if s.prof.has_reasoning {
                            s.prof.reasoning_elo
                        } else {
                            0.0
                        },
                        has_reasoning: s.prof.has_reasoning,
                        rung: if s.prof.has_value { s.prof.rung } else { 0 },
                    }
                })
                .collect();

            concepts.push(ConceptStat {
                bucket: topic_key,
                subject: group.subject,
                topic: group.topic,
                card_count,
                review_count,
                mean_reported: reported.unwrap_or(0.0),
                has_reported: reported.is_some(),
                memory,
                has_memory,
                proficiency,
                has_proficiency,
                questions_answered,
                mastered,
                elo: if has_proficiency { topic_p } else { 0.0 },
                level: if has_proficiency {
                    proficiency::elo_level_label(topic_p).to_string()
                } else {
                    String::new()
                },
                subconcepts,
                memory_elo: if has_memory_elo { topic_memory_elo } else { 0.0 },
                has_memory_elo,
                reasoning_elo: if has_reasoning { topic_reasoning } else { 0.0 },
                has_reasoning,
                knowledge_answered,
                reasoning_answered,
                rung,
            });
        }
        concepts.sort_by(|x, y| x.subject.cmp(&y.subject).then(x.topic.cmp(&y.topic)));
        let concepts_studied = concepts.iter().filter(|c| c.review_count > 0).count() as u32;
        let total_buckets = concepts.len();

        let memory = memory_score(&all_memory, total_cards);
        let performance = performance_score(&all_elo, total_buckets);
        let readiness = readiness_score(&memory, &performance, buckets_with_both, total_buckets);
        let topics = self.overarching_topics(&concepts)?;
        // Onboarding + today's plan + readiness, from the same live data, so the
        // mobile dashboard has everything in this one read (and behaves like web).
        let plan = self.build_study_plan_state(&concepts)?;

        Ok(ConceptOverviewResponse {
            concepts,
            memory: Some(memory),
            performance: Some(performance),
            readiness: Some(readiness),
            total_cards,
            reviews_today,
            reviews_total,
            concepts_studied,
            topics,
            plan: Some(plan),
        })
    }

    /// The main overarching topics for the "My Topics" hub: the master deck's
    /// child decks (display names) plus the virtual CARS topic, each coloured by
    /// the mean Elo of its rated Subject::Topic concepts. Mirrors the desktop
    /// deck browser's topic grid so mobile and desktop show the identical set.
    fn overarching_topics(
        &mut self,
        concepts: &[anki_proto::confidence::ConceptStat],
    ) -> Result<Vec<anki_proto::confidence::TopicOverview>> {
        use anki_proto::confidence::TopicOverview;
        use anki_proto::decks::DeckTreeNode;

        // subject (lowercased) -> (Elo sum, count) over its rated topics.
        let mut sums: HashMap<String, (f64, u32)> = HashMap::new();
        for c in concepts {
            if c.has_proficiency {
                let e = sums.entry(c.subject.trim().to_lowercase()).or_insert((0.0, 0));
                e.0 += c.elo;
                e.1 += 1;
            }
        }
        let lookup = |subject: &str| -> (f64, bool) {
            match sums.get(&subject.trim().to_lowercase()) {
                Some((sum, n)) if *n > 0 => (sum / *n as f64, true),
                _ => (0.0, false),
            }
        };

        let tree = self.deck_tree(None)?;
        // Single-deck mode: the one top-level deck (preferring the known master
        // name) is the master; its children are the study topics.
        let master = tree
            .children
            .iter()
            .find(|d| d.name == MASTER_DECK_NAME)
            .or_else(|| tree.children.first());
        let Some(master) = master else {
            // No decks: just the virtual CARS topic.
            let (elo, has_proficiency) = lookup(CARS_SUBJECT);
            return Ok(vec![TopicOverview {
                name: CARS_SUBJECT.to_string(),
                elo,
                has_proficiency,
            }]);
        };
        let topic_nodes: Vec<&DeckTreeNode> = if master.children.is_empty() {
            vec![master]
        } else {
            master.children.iter().collect()
        };

        // Map every deck id to the topic it belongs to (a topic deck + all its
        // descendants), so a topic's subject can be inferred from its cards'
        // tags — robust to deck renames, exactly like the desktop deck browser.
        fn collect_dids(node: &DeckTreeNode, topic_idx: usize, out: &mut HashMap<i64, usize>) {
            out.insert(node.deck_id, topic_idx);
            for child in &node.children {
                collect_dids(child, topic_idx, out);
            }
        }
        let mut did_topic: HashMap<i64, usize> = HashMap::new();
        for (idx, node) in topic_nodes.iter().enumerate() {
            collect_dids(node, idx, &mut did_topic);
        }

        // Per topic: count the humanized 2nd tag segment across its cards.
        let mut subj_counts: Vec<HashMap<String, u32>> = vec![HashMap::new(); topic_nodes.len()];
        let mut stmt = self
            .storage
            .db()
            .prepare("SELECT c.did, n.tags FROM cards c JOIN notes n ON n.id = c.nid")?;
        let rows: Vec<(i64, String)> = stmt
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?
            .collect::<std::result::Result<_, _>>()?;
        drop(stmt);
        for (did, tags) in rows {
            if let Some(&idx) = did_topic.get(&did) {
                if let Some(tag) = first_hierarchical_tag(&tags) {
                    let (subject, _, _) = split_hierarchy(&tag);
                    *subj_counts[idx].entry(subject.to_lowercase()).or_insert(0) += 1;
                }
            }
        }

        let mut topics = Vec::with_capacity(topic_nodes.len() + 1);
        for (idx, node) in topic_nodes.iter().enumerate() {
            let subject = subj_counts[idx]
                .iter()
                .max_by_key(|(_, n)| **n)
                .map(|(k, _)| k.as_str())
                .unwrap_or("");
            let (elo, has_proficiency) = lookup(subject);
            topics.push(TopicOverview {
                name: node.name.clone(),
                elo,
                has_proficiency,
            });
        }
        // CARS is a deck-less virtual topic; always offered.
        let (elo, has_proficiency) = lookup(CARS_SUBJECT);
        topics.push(TopicOverview {
            name: CARS_SUBJECT.to_string(),
            elo,
            has_proficiency,
        });
        Ok(topics)
    }
}

/// Mutable accumulator for one SUB-CONCEPT (leaf) bucket while scanning cards.
#[derive(Default)]
struct SubAcc {
    topic_key: String,
    subject: String,
    topic: String,
    subconcept: String,
    card_count: u32,
    review_count: u32,
    mem_sum: f64,
    mem_count: u32,
}

/// A finalized sub-concept: raw counts plus the two channels (memory + the
/// objective proficiency read) ready to roll up into its topic.
struct SubFinal {
    key: String,
    name: String,
    card_count: u32,
    review_count: u32,
    mem_sum: f64,
    mem_count: u32,
    memory: f64,
    has_memory: bool,
    reported: Option<f64>,
    prof: proficiency::ProficiencyStat,
}

/// A topic and the sub-concepts gathered under it.
struct TopicGroup {
    subject: String,
    topic: String,
    subs: Vec<SubFinal>,
}

/// Dual-mastery gate: FSRS memory mastery AND REASONING mastery (the reasoning
/// Elo, not the blended TOTAL — reasoning is the exam-relevant leg) AND the
/// student's self-report concurs (or, absent any self-report, strong memory
/// stands in). Applied identically at the topic and sub-concept levels.
fn mastery_gate(
    memory: f64,
    has_memory: bool,
    reasoning_elo: f64,
    has_reasoning: bool,
    reported: Option<f64>,
) -> bool {
    let concurs = match reported {
        Some(v) => v >= CONCUR_SELF_REPORT,
        None => has_memory && memory >= MEMORY_MASTERY_10,
    };
    has_memory
        && memory >= MEMORY_MASTERY_10
        && has_reasoning
        && reasoning_elo >= proficiency::MASTERY_ELO
        && concurs
}

/// First hierarchical (containing `::`) tag in a space-separated tag string.
pub(super) fn first_hierarchical_tag(tags: &str) -> Option<String> {
    tags.split_whitespace()
        .find(|t| t.contains("::"))
        .map(str::to_string)
}

/// Split a full hierarchical tag into (subject, topic, subconcept) display
/// labels. The topic is the larger bucket shown on the dashboard; the
/// subconcept is the finest leaf at which proficiency is tracked.
///
/// Tags are expected as `Deck::Subject::Topic::Subconcept`; shallower tags fall
/// back gracefully (a 3-segment `Deck::Subject::Topic` treats the topic as its
/// own single subconcept).
pub(super) fn split_hierarchy(tag: &str) -> (String, String, String) {
    let parts: Vec<&str> = tag.split("::").filter(|p| !p.is_empty()).collect();
    let humanize = |s: &str| s.replace('_', " ");
    match parts.as_slice() {
        [] => (tag.to_string(), tag.to_string(), tag.to_string()),
        [only] => (humanize(only), humanize(only), humanize(only)),
        [a, b] => (humanize(a), humanize(b), humanize(b)),
        // Deck::Subject::Topic -> the topic is its own (degenerate) subconcept.
        [_deck, subject, topic] => (humanize(subject), humanize(topic), humanize(topic)),
        // Deck::Subject::Topic::..::Subconcept
        [_deck, subject, topic, .., leaf] => (humanize(subject), humanize(topic), humanize(leaf)),
    }
}

/// The TOPIC bucket key for a full hierarchical tag: the `tag:` prefix plus the
/// first three `::` segments (`Deck::Subject::Topic`). Sub-concepts under the
/// same topic share this key, so topics can roll them up. Falls back to the
/// whole tag when there are fewer than three segments.
/// CARS is a first-class topic that exists with NO flashcards: it is not a
/// content area to memorize, so its Elo comes solely from CARS questions. It is
/// split into the three AAMC CARS skills as sub-concepts, each with its own Elo.
/// The single top-level study deck whose children are the overarching topics.
pub(super) const MASTER_DECK_NAME: &str = "The Ultimate MCAT Prep";
pub(super) const CARS_SUBJECT: &str = "CARS";
pub(super) const CARS_TOPIC: &str = "Critical Analysis & Reasoning";
pub(super) const CARS_TOPIC_KEY: &str = "cars:topic";
/// (bucket key, sub-concept display name) for the three CARS skills.
pub(super) const CARS_SUBTOPICS: [(&str, &str); 3] = [
    ("cars:foundations", "Foundations of Comprehension"),
    ("cars:within", "Reasoning Within the Text"),
    ("cars:beyond", "Reasoning Beyond the Text"),
];

/// True for the CARS skill bucket keys (`cars:foundations` etc.).
pub(super) fn is_cars_bucket(key: &str) -> bool {
    key.starts_with("cars:")
}

/// Canonical (cars skill bucket, flashcard tag) pairs. CARS flashcards carry
/// these hierarchical tags so the tag-driven engine schedules them like any
/// other subject, but their memory folds into the SAME `cars:X` bucket that CARS
/// questions feed — so CARS gets a unified Memory + Proficiency exactly like the
/// content subjects, without a duplicate topic.
pub(super) const CARS_CARD_TAGS: [(&str, &str); 3] = [
    ("cars:foundations", "MileDown::CARS::Foundations_of_Comprehension"),
    ("cars:within", "MileDown::CARS::Reasoning_Within_the_Text"),
    ("cars:beyond", "MileDown::CARS::Reasoning_Beyond_the_Text"),
];

/// The `cars:X` bucket a flashcard tag maps to, if it is a CARS card tag.
pub(super) fn cars_bucket_for_tag(tag: &str) -> Option<&'static str> {
    for (bucket, t) in CARS_CARD_TAGS {
        if tag == t || tag.starts_with(&format!("{t}::")) {
            return Some(bucket);
        }
    }
    None
}

/// The flashcard tag a `cars:X` bucket maps to (for tag-pattern review queries).
pub(super) fn cars_tag_for_bucket(bucket: &str) -> Option<&'static str> {
    for (b, t) in CARS_CARD_TAGS {
        if b == bucket {
            return Some(t);
        }
    }
    None
}

/// Resolve a card's first hierarchical tag to
/// `(bucket_key, topic_key, subject, topic, subconcept)`. CARS cards collapse
/// onto their `cars:X` skill bucket and the canonical CARS topic; every other
/// tag uses normal tag-driven bucketing.
pub(super) fn resolve_card_bucket(tag: &str) -> (String, String, String, String, String) {
    if let Some(bucket) = cars_bucket_for_tag(tag) {
        let name = CARS_SUBTOPICS
            .iter()
            .find(|(k, _)| *k == bucket)
            .map(|(_, n)| n.to_string())
            .unwrap_or_default();
        (
            bucket.to_string(),
            CARS_TOPIC_KEY.to_string(),
            CARS_SUBJECT.to_string(),
            CARS_TOPIC.to_string(),
            name,
        )
    } else {
        let (subject, topic, subconcept) = split_hierarchy(tag);
        (
            format!("tag:{tag}"),
            topic_key_from_tag(tag),
            subject,
            topic,
            subconcept,
        )
    }
}

pub(super) fn topic_key_from_tag(tag: &str) -> String {
    let parts: Vec<&str> = tag.split("::").filter(|p| !p.is_empty()).collect();
    if parts.len() >= 3 {
        format!("tag:{}", parts[..3].join("::"))
    } else {
        format!("tag:{tag}")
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
    let clamp = |v: f64| v.clamp(600.0, 3000.0);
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
            reason: "Locked until enough concepts have both study history and \
                     practice-test results to project a band from."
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

    fn mc_outcome(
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
    fn topic_rolls_up_subconcepts_with_weighted_elo() {
        let mut col = Collection::new();
        // Two sub-concepts under one topic (4-level tags).
        add_tagged(&mut col, "MileDown::Biochemistry::Enzymes::Kinetics");
        add_tagged(&mut col, "MileDown::Biochemistry::Enzymes::Inhibition");

        let kin = "tag:MileDown::Biochemistry::Enzymes::Kinetics";
        let inh = "tag:MileDown::Biochemistry::Enzymes::Inhibition";
        for _ in 0..8 {
            let _ = col
                .record_question_outcome_inner(mc_outcome(kin, 5, true))
                .unwrap();
            let _ = col
                .record_question_outcome_inner(mc_outcome(inh, 1, false))
                .unwrap();
        }

        let ov = col.concept_overview_inner().unwrap();
        assert_eq!(
            ov.concepts.iter().filter(|c| c.subject != "CARS").count(),
            1,
            "one content topic bucket (Enzymes); CARS is always also present"
        );
        let enz = ov.concepts.iter().find(|c| c.topic == "Enzymes").unwrap();
        assert_eq!(enz.topic, "Enzymes");
        assert_eq!(enz.subject, "Biochemistry");
        assert_eq!(enz.subconcepts.len(), 2, "two sub-concepts");
        assert!(enz.has_proficiency);
        assert!(!enz.level.is_empty(), "topic carries a level label");

        let strong = enz
            .subconcepts
            .iter()
            .find(|s| s.name == "Kinetics")
            .unwrap();
        let weak = enz
            .subconcepts
            .iter()
            .find(|s| s.name == "Inhibition")
            .unwrap();
        assert!(
            strong.elo > enz.elo && enz.elo > weak.elo,
            "topic Elo {} should sit between sub-concept Elos {} and {}",
            enz.elo,
            strong.elo,
            weak.elo
        );
    }

    #[test]
    fn cars_flashcards_unify_under_cars_skill_buckets() {
        let mut col = Collection::new();
        // A CARS skill flashcard, tagged like every other subject.
        add_tagged(&mut col, "MileDown::CARS::Foundations_of_Comprehension");
        let ov = col.concept_overview_inner().unwrap();

        // CARS stays ONE unified topic — the card must not spawn a duplicate
        // topic from a tag:MileDown::CARS bucket.
        let cars: Vec<_> = ov.concepts.iter().filter(|c| c.subject == "CARS").collect();
        assert_eq!(cars.len(), 1, "CARS must remain a single unified topic");
        assert!(
            ov.concepts.iter().all(|c| c.subject == "CARS"),
            "a CARS flashcard must not fabricate a separate content topic"
        );
        // Its subconcepts are exactly the three cars:X skill buckets.
        let buckets: Vec<&str> = cars[0]
            .subconcepts
            .iter()
            .map(|s| s.bucket.as_str())
            .collect();
        for k in ["cars:foundations", "cars:within", "cars:beyond"] {
            assert!(buckets.contains(&k), "missing CARS skill bucket {k}");
        }
        assert!(
            !buckets.iter().any(|b| b.starts_with("tag:")),
            "CARS flashcard memory must fold into cars:X, not a tag bucket"
        );
    }

    #[test]
    fn overview_of_empty_collection_abstains() {
        let mut col = Collection::new();
        let ov = col.concept_overview_inner().unwrap();
        // CARS is always present (needs no flashcards); no CONTENT concept is
        // fabricated for an empty collection.
        assert!(ov.concepts.iter().all(|c| c.subject == "CARS"));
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
        assert_eq!(
            ov.concepts.iter().filter(|c| c.subject != "CARS").count(),
            2,
            "two distinct content topic buckets (CARS is always also present)"
        );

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
