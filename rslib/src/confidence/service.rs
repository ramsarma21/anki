// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::confidence::ConceptOverviewResponse;
use anki_proto::confidence::GenerateTestRequest;
use anki_proto::confidence::GeneratedTest;
use anki_proto::confidence::QuestionOutcome;
use anki_proto::confidence::RecordQuestionOutcomeRequest;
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
}
