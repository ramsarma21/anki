// Real backend: Swift ⇄ the Anki Rust core via the ankiffi C shim.
//
// Opens a collection and drives the SAME `confidence` service the desktop uses
// (dashboard + practice + Elo). Service/method indices come from the generated
// dispatch table (out/pylib/anki/_backend_generated.py).

import Foundation
import Ankiffi
import SwiftProtobuf
import MeerCATKit

private enum RPC {
    // ConfidenceService = 29; concept_overview=0, generate_proficiency_test=1,
    // record_question_outcome=2. CollectionService = 3; open_collection=0.
    static let confidenceService: UInt32 = 29
    static let conceptOverview: UInt32 = 0
    static let generateTest: UInt32 = 1
    static let recordOutcome: UInt32 = 2

    static let collectionService: UInt32 = 3
    static let openCollection: UInt32 = 0
}

enum AnkiError: Error { case openFailed, backend(String), badResponse }

public final class AnkiBackend: MeerCATBackend, @unchecked Sendable {
    private let handle: OpaquePointer

    public init(collectionPath: String, mediaFolder: String, langs: [String] = ["en"]) throws {
        var initMsg = Anki_Backend_BackendInit()
        initMsg.preferredLangs = langs
        let initBytes = try initMsg.serializedData()
        let opened: OpaquePointer? = initBytes.withUnsafeBytes { buf in
            ankiffi_open_backend(buf.bindMemory(to: UInt8.self).baseAddress, initBytes.count)
        }
        guard let h = opened else { throw AnkiError.openFailed }
        self.handle = h

        var open = Anki_Collection_OpenCollectionRequest()
        open.collectionPath = collectionPath
        open.mediaFolderPath = mediaFolder
        let _: Anki_Generic_Empty = try call(RPC.collectionService, RPC.openCollection, open)
    }

    deinit { ankiffi_close_backend(handle) }

    /// Encode `input`, run the method, decode the protobuf response `T`.
    private func call<T: SwiftProtobuf.Message>(_ service: UInt32, _ method: UInt32,
                                                 _ input: SwiftProtobuf.Message) throws -> T {
        let inBytes = try input.serializedData()
        let res: AnkiffiBytes = inBytes.withUnsafeBytes { buf in
            ankiffi_command(handle, service, method,
                            buf.bindMemory(to: UInt8.self).baseAddress, inBytes.count)
        }
        defer { if res.ptr != nil { ankiffi_free_bytes(res.ptr, res.len) } }
        guard let ptr = res.ptr else { throw AnkiError.badResponse }
        let data = Data(bytes: ptr, count: res.len)
        if res.is_err != 0 {
            let err = try? Anki_Backend_BackendError(serializedBytes: data)
            throw AnkiError.backend(err?.message ?? "backend error")
        }
        return try T(serializedBytes: data)
    }

    // MARK: MeerCATBackend

    public func conceptOverview() async throws -> Overview {
        let r: Anki_Confidence_ConceptOverviewResponse =
            try call(RPC.confidenceService, RPC.conceptOverview, Anki_Generic_Empty())
        return Map.overview(r)
    }

    public func generateTest(max: Int) async throws -> GeneratedTest {
        var req = Anki_Confidence_GenerateTestRequest()
        req.maxQuestions = UInt32(Swift.max(0, max))
        let r: Anki_Confidence_GeneratedTest = try call(RPC.confidenceService, RPC.generateTest, req)
        return GeneratedTest(questions: r.questions.map(Map.question), reason: r.reason)
    }

    public func recordOutcome(questionId: Int64, correct: Bool, bucket: String, buckets: [String],
                              skill: String, targetElo: Double, kOptions: Int) async throws -> QuestionOutcome {
        var req = Anki_Confidence_RecordQuestionOutcomeRequest()
        req.questionID = questionId; req.correct = correct; req.bucket = bucket
        req.buckets = buckets; req.skill = skill; req.targetElo = targetElo
        req.kOptions = UInt32(kOptions)
        let r: Anki_Confidence_QuestionOutcome =
            try call(RPC.confidenceService, RPC.recordOutcome, req)
        return QuestionOutcome(bucket: r.bucket, proficiency: r.proficiency,
                               questionsAnswered: Int(r.questionsAnswered), totalElo: r.totalElo,
                               updatedAxis: r.updatedAxis, rung: Int(r.rung))
    }
}

/// Maps generated protobuf → MeerCATKit models (field-for-field with the proto).
private enum Map {
    static func overview(_ r: Anki_Confidence_ConceptOverviewResponse) -> Overview {
        Overview(
            concepts: r.concepts.map(concept),
            performance: score(r.performance), readiness: score(r.readiness),
            totalCards: Int(r.totalCards), reviewsToday: Int(r.reviewsToday),
            reviewsTotal: Int(r.reviewsTotal), conceptsStudied: Int(r.conceptsStudied))
    }
    static func score(_ s: Anki_Confidence_ScoreEstimate) -> ScoreEstimate {
        ScoreEstimate(hasValue: s.hasValue_p, point: s.point, coverage: s.coverage, reason: s.reason)
    }
    static func concept(_ c: Anki_Confidence_ConceptStat) -> ConceptStat {
        ConceptStat(bucket: c.bucket, subject: c.subject, topic: c.topic, cardCount: Int(c.cardCount),
                    reviewCount: Int(c.reviewCount), proficiency: c.proficiency,
                    hasProficiency: c.hasProficiency_p, questionsAnswered: Int(c.questionsAnswered),
                    mastered: c.mastered, elo: c.elo, level: c.level, rung: Int(c.rung),
                    subconcepts: c.subconcepts.map(sub))
    }
    static func sub(_ s: Anki_Confidence_SubconceptStat) -> SubconceptStat {
        SubconceptStat(bucket: s.bucket, name: s.name, elo: s.elo, hasElo: s.hasElo_p,
                       proficiency: s.proficiency, questionsAnswered: Int(s.questionsAnswered),
                       mastered: s.mastered, level: s.level, memory: s.memory, hasMemory: s.hasMemory_p,
                       reasoningElo: s.reasoningElo, hasReasoning: s.hasReasoning_p, rung: Int(s.rung))
    }
    static func question(_ q: Anki_Confidence_Question) -> Question {
        Question(id: q.id, bucket: q.bucket, subject: q.subject, topic: q.topic,
                 subconcept: q.subconcept, difficulty: Int(q.difficulty), stem: q.stem,
                 choices: q.choices.map { Choice(text: $0.text) }, correctIndex: Int(q.correctIndex),
                 skill: q.skill, targetElo: q.targetElo, buckets: q.concepts.map { $0.bucket },
                 kOptions: Int(q.kOptions))
    }
}
