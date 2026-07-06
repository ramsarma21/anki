// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::confidence::AnswerFlashcardRequest;
use anki_proto::confidence::ConceptOverviewResponse;
use anki_proto::confidence::FlashcardBatch;
use anki_proto::confidence::GenerateTestRequest;
use anki_proto::confidence::GeneratedTest;
use anki_proto::confidence::GetFlashcardsRequest;
use anki_proto::confidence::QuestionOutcome;
use anki_proto::confidence::RecordQuestionOutcomeRequest;
use anki_proto::confidence::SetPlanStageRequest;
use anki_proto::confidence::StudyProfile;
use anki_proto::confidence::TestAttempt;
use anki_proto::confidence::TestAttemptList;

use crate::collection::Collection;
use crate::error;

impl crate::services::ConfidenceService for Collection {
    fn concept_overview(&mut self) -> error::Result<ConceptOverviewResponse> {
        self.concept_overview_inner()
    }

    fn generate_proficiency_test(
        &mut self,
        input: GenerateTestRequest,
    ) -> error::Result<GeneratedTest> {
        self.generate_proficiency_test_inner(input)
    }

    fn record_question_outcome(
        &mut self,
        input: RecordQuestionOutcomeRequest,
    ) -> error::Result<QuestionOutcome> {
        self.record_question_outcome_inner(input)
    }

    fn record_test_attempt(&mut self, input: TestAttempt) -> error::Result<()> {
        self.record_test_attempt_inner(input)
    }

    fn list_test_attempts(&mut self) -> error::Result<TestAttemptList> {
        self.list_test_attempts_inner()
    }

    fn reset_meercat_state(&mut self) -> error::Result<()> {
        self.reset_meercat_state_inner()
    }

    fn save_study_profile(&mut self, input: StudyProfile) -> error::Result<()> {
        self.save_study_profile_inner(
            input.exam_date,
            input.desired_score as i32,
            input.current_score as i32,
        )
    }

    fn set_plan_stage(&mut self, input: SetPlanStageRequest) -> error::Result<()> {
        self.set_plan_stage_inner(input.stage)
    }

    fn get_flashcards(&mut self, input: GetFlashcardsRequest) -> error::Result<FlashcardBatch> {
        self.get_flashcards_inner(
            input.focus_subject,
            input.limit,
            input.weak_subtopics,
            input.review_limit,
            input.include_review,
        )
    }

    fn answer_flashcard(&mut self, input: AnswerFlashcardRequest) -> error::Result<()> {
        self.answer_flashcard_inner(input.card_id, input.confidence)
    }
}
