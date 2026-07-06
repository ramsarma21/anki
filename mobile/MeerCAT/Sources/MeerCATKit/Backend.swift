import Foundation

/// The single backend contract — mirrors the Rust `ConfidenceService` RPCs, so
/// the same intelligence (Elo, ladder, question bank) drives desktop AND mobile.
///
/// Sync is optional: only the native `AnkiBackend` (linked against rslib) talks
/// to AnkiWeb, so the protocol extension below supplies "unsupported" defaults
/// and previews/mocks don't have to implement them.
public protocol MeerCATBackend: Sendable {
    func conceptOverview() async throws -> Overview
    /// Build a practice test. A non-empty `focusSubject` biases ~`focusRatio` of
    /// items to that subject's weakest subtopics (the daily mini-test); empty =>
    /// a normal weak-first test.
    func generateTest(max: Int, focusSubject: String, focusRatio: Double) async throws -> GeneratedTest
    func recordOutcome(questionId: Int64, correct: Bool, bucket: String,
                       buckets: [String], skill: String, targetElo: Double,
                       kOptions: Int) async throws -> QuestionOutcome

    /// Wipe all MeerCAT progress (Elos, test history, seen-state) and set a
    /// memory-fold epoch so Elo + activity counters read 0 going forward. Keeps
    /// the question bank, flashcards, and FSRS scheduling intact.
    func resetMeercatState() async throws

    /// Save the study profile (exam date + target/current score) into the synced
    /// config. A first-ever save clears prior progress (clean-slate onboarding).
    func saveStudyProfile(examDate: String, desiredScore: Int, currentScore: Int) async throws

    /// Advance the daily plan stage ("flashcards" | "test" | "done").
    func setPlanStage(_ stage: String) async throws

    /// Today's flashcards (rendered HTML + CSS): the focus subject's weakest
    /// subtopics first (falling back to the whole subject), plus spaced review —
    /// the same selection the desktop's daily filtered deck uses.
    func getFlashcards(focusSubject: String, limit: Int, weakSubtopics: [String],
                       reviewLimit: Int, includeReview: Bool) async throws -> [Flashcard]

    /// Answer one flashcard from a 1-10 self-report confidence, quantized to an
    /// FSRS grade exactly like desktop — feeds Memory Elo the same way.
    func answerFlashcard(cardId: Int64, confidence: Int) async throws

    /// Whether this backend can sync with AnkiWeb / a self-hosted server.
    var supportsSync: Bool { get }

    /// Exchange AnkiWeb credentials for a sync key (`hkey`).
    func syncLogin(username: String, password: String,
                   endpoint: String?) async throws -> SyncCredentials

    /// Perform one full two-way sync round-trip against the server, applying a
    /// normal merge or a full upload/download as the server dictates. On a
    /// `FULL_SYNC` conflict, `resolveConflict` is awaited for the direction.
    /// Returns the sync result plus (possibly updated) credentials — the server
    /// may redirect us to a shard endpoint that should be persisted and reused.
    func syncCollection(credentials: SyncCredentials,
                        resolveConflict: @Sendable () async -> SyncConflictChoice)
        async throws -> SyncOutcome
}

public extension MeerCATBackend {
    var supportsSync: Bool { false }

    /// No-op defaults so mocks/previews don't have to implement these.
    func resetMeercatState() async throws {}
    func saveStudyProfile(examDate: String, desiredScore: Int, currentScore: Int) async throws {}
    func setPlanStage(_ stage: String) async throws {}
    func getFlashcards(focusSubject: String, limit: Int, weakSubtopics: [String],
                       reviewLimit: Int, includeReview: Bool) async throws -> [Flashcard] {
        MockData.flashcards
    }
    func answerFlashcard(cardId: Int64, confidence: Int) async throws {}

    func syncLogin(username: String, password: String,
                   endpoint: String?) async throws -> SyncCredentials {
        throw MeerCATSyncError.unsupported
    }

    func syncCollection(credentials: SyncCredentials,
                        resolveConflict: @Sendable () async -> SyncConflictChoice)
        async throws -> SyncOutcome {
        throw MeerCATSyncError.unsupported
    }
}

/// Renders real-shaped data offline (no device backend needed) so the UI is
/// demonstrable in previews. The device app injects the native `AnkiBackend`.
public struct MockBackend: MeerCATBackend {
    public init() {}
    public func conceptOverview() async throws -> Overview { MockData.overview }
    public func generateTest(max: Int, focusSubject: String = "",
                             focusRatio: Double = 0) async throws -> GeneratedTest {
        GeneratedTest(questions: Array(MockData.questions.prefix(max <= 0 ? 5 : max)))
    }
    public func recordOutcome(questionId: Int64, correct: Bool, bucket: String,
                              buckets: [String], skill: String, targetElo: Double,
                              kOptions: Int) async throws -> QuestionOutcome {
        // Local echo so the mock UI updates live; the real Elo math is in rslib.
        QuestionOutcome(bucket: bucket, proficiency: correct ? 64 : 47,
                        questionsAnswered: 1, totalElo: correct ? 1480 : 1360,
                        updatedAxis: skill == "S1" ? "memory" : "reasoning", rung: 2)
    }
}
