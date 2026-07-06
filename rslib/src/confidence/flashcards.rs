// Copyright: Ram Sarma (False Confidence Fix fork)
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Flashcard review for the mobile app's daily "flashcards" stage. Rendering,
//! card selection, and FSRS scheduling all live in the Rust core so the mobile
//! reviewer is byte-for-byte the same experience as desktop: the SAME cards
//! (focus subject's weakest subtopics + spaced review), the SAME 1-10 self-report
//! → FSRS grade mapping (`confidence_to_ease`), and therefore the SAME Memory Elo.

use anki_proto::confidence::Flashcard;
use anki_proto::confidence::FlashcardBatch;

use crate::prelude::*;
use crate::scheduler::answering::CardAnswer;
use crate::scheduler::answering::Rating;
use crate::search::SortMode;

/// Anki ease bucket midpoints on the 1-10 scale (mirrors pylib anki.confidence).
const EASE_MIDPOINTS: [(u8, f64); 4] = [(1, 1.25), (2, 3.75), (3, 6.25), (4, 8.75)];

/// Quantize a 1-10 self-report confidence to the nearest FSRS grade (1-4).
/// Identical to `anki.confidence.confidence_to_ease` used by the desktop reviewer.
fn confidence_to_ease(confidence: u32) -> u8 {
    let c = (confidence.clamp(1, 10)) as f64;
    EASE_MIDPOINTS
        .iter()
        .min_by(|a, b| {
            (a.1 - c)
                .abs()
                .partial_cmp(&(b.1 - c).abs())
                .unwrap_or(std::cmp::Ordering::Equal)
        })
        .map(|(ease, _)| *ease)
        .unwrap_or(3)
}

impl Collection {
    /// Today's flashcards: the focus subject's weakest subtopics first (falling
    /// back to the whole subject), plus spaced review from other subjects on day
    /// 2 onward — the exact selection the desktop's "MeerCAT Today" filtered deck
    /// uses. Fully rendered (question/answer HTML + CSS). Empty only when there
    /// is no focus subject.
    pub(super) fn get_flashcards_inner(
        &mut self,
        focus_subject: String,
        limit: u32,
        weak_subtopics: Vec<String>,
        review_limit: u32,
        include_review: bool,
    ) -> Result<FlashcardBatch> {
        if focus_subject.is_empty() {
            return Ok(FlashcardBatch::default());
        }
        let lim = if limit == 0 { 20 } else { limit } as usize;
        let focus_clause = if weak_subtopics.is_empty() {
            format!("(\"tag:MileDown::{f}\" OR \"tag:MileDown::{f}::*\")", f = focus_subject)
        } else {
            let ors = weak_subtopics
                .iter()
                .map(|t| format!("\"tag:{t}\" OR \"tag:{t}::*\""))
                .collect::<Vec<_>>()
                .join(" OR ");
            format!("({ors})")
        };
        let mut cids =
            self.search_cards(format!("(is:due OR is:new) {focus_clause}").as_str(), SortMode::NoOrder)?;
        cids.truncate(lim);

        if include_review && review_limit > 0 {
            let review_q = format!(
                "is:due -(\"tag:MileDown::{f}\" OR \"tag:MileDown::{f}::*\")",
                f = focus_subject
            );
            let mut review = self.search_cards(review_q.as_str(), SortMode::NoOrder)?;
            review.retain(|c| !cids.contains(c));
            review.truncate(review_limit as usize);
            cids.extend(review);
        }

        let mut cards = Vec::new();
        for cid in cids {
            let out = self.render_existing_card(cid, false, false)?;
            cards.push(Flashcard {
                card_id: cid.0,
                question: out.question().into_owned(),
                answer: out.answer().into_owned(),
                css: out.css,
            });
        }
        Ok(FlashcardBatch { cards })
    }

    /// Answer one flashcard from a 1-10 self-report confidence: quantized to an
    /// FSRS grade (same as desktop) and applied via the real scheduler, writing
    /// the revlog that feeds Memory Elo.
    pub(super) fn answer_flashcard_inner(&mut self, card_id: i64, confidence: u32) -> Result<()> {
        let cid = CardId(card_id);
        let states = self.get_scheduling_states(cid)?;
        let (new_state, rating) = match confidence_to_ease(confidence) {
            1 => (states.again, Rating::Again),
            2 => (states.hard, Rating::Hard),
            4 => (states.easy, Rating::Easy),
            _ => (states.good, Rating::Good),
        };
        let mut answer = CardAnswer {
            card_id: cid,
            current_state: states.current,
            new_state,
            rating,
            answered_at: TimestampMillis::now(),
            milliseconds_taken: 0,
            custom_data: None,
            from_queue: false,
        };
        self.answer_card(&mut answer)?;
        Ok(())
    }
}
