import Foundation

/// The single backend contract — mirrors the Rust `ConfidenceService` RPCs, so
/// the same intelligence (Elo, ladder, question bank) drives desktop AND mobile.
public protocol MeerCATBackend: Sendable {
    func conceptOverview() async throws -> Overview
    func generateTest(max: Int) async throws -> GeneratedTest
    func recordOutcome(questionId: Int64, correct: Bool, bucket: String,
                       buckets: [String], skill: String, targetElo: Double,
                       kOptions: Int) async throws -> QuestionOutcome
}

public enum BackendError: Error { case notWired }

/// Renders real-shaped data offline (no device backend needed) so the UI is
/// demonstrable now. Swap for `AnkiBackend` once rslib is linked.
public struct MockBackend: MeerCATBackend {
    public init() {}
    public func conceptOverview() async throws -> Overview { MockData.overview }
    public func generateTest(max: Int) async throws -> GeneratedTest {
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

/// Real backend: talks to the Rust `confidence` service in rslib (linked as an
/// .xcframework on device). Each method maps 1:1 to an RPC and protobuf message
/// (see README_iOS.md). Left as a documented stub until the xcframework is built.
public struct AnkiBackend: MeerCATBackend {
    public init() {}
    // ConceptOverview(Empty) -> ConceptOverviewResponse
    public func conceptOverview() async throws -> Overview { throw BackendError.notWired }
    // GenerateProficiencyTest(GenerateTestRequest{max_questions}) -> GeneratedTest
    public func generateTest(max: Int) async throws -> GeneratedTest { throw BackendError.notWired }
    // RecordQuestionOutcome(RecordQuestionOutcomeRequest{...}) -> QuestionOutcome
    public func recordOutcome(questionId: Int64, correct: Bool, bucket: String,
                              buckets: [String], skill: String, targetElo: Double,
                              kOptions: Int) async throws -> QuestionOutcome {
        throw BackendError.notWired
    }
}
