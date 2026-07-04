// Real backend: Swift ⇄ the Anki Rust core via the ankiffi C shim.
//
// NOT part of the MeerCATKit SPM target (it needs the compiled ankiffi
// .xcframework + SwiftProtobuf-generated types). Add this file, the generated
// protobuf Swift, and the Ankiffi module to your Xcode iOS app target, then use
//     RootView(backend: try AnkiBackend(collectionPath:…, mediaFolder:…))
//
// Prereqs (see README_iOS.md): build Ankiffi.xcframework from `mobile/ankiffi`,
// add `apple/swift-protobuf`, and `protoc --swift_out` the anki protos
// (generic, backend, collection, confidence).

import Foundation
import Ankiffi
import SwiftProtobuf
import MeerCATKit

/// Backend service + method indices from the GENERATED dispatch table. Find the
/// numbers by grepping the generated Python after a build, e.g. in
/// `out/pylib/anki/_backend_generated.py` the ConfidenceService methods call
/// `self._run_command(SERVICE, METHOD, …)` — copy those two integers here.
private enum RPC {
    static let confidenceService: UInt32 = 0   // TODO: ConfidenceService index
    static let conceptOverview: UInt32 = 0      // TODO
    static let generateTest: UInt32 = 0         // TODO
    static let recordOutcome: UInt32 = 0        // TODO

    static let collectionService: UInt32 = 0    // TODO: CollectionService index
    static let openCollection: UInt32 = 0       // TODO: OpenCollection method index
}

enum AnkiError: Error { case openFailed, backend(String), badResponse }

public final class AnkiBackend: MeerCATBackend {
    private let handle: OpaquePointer

    public init(collectionPath: String, mediaFolder: String, langs: [String] = ["en"]) throws {
        var initMsg = Anki_Backend_BackendInit()
        initMsg.preferredLangs = langs
        let initBytes = try initMsg.serializedData()
        let opened: OpaquePointer? = initBytes.withUnsafeBytes {
            ankiffi_open_backend($0.bindMemory(to: UInt8.self).baseAddress, initBytes.count)
                .map(OpaquePointer.init)
        }
        guard let h = opened else { throw AnkiError.openFailed }
        self.handle = h

        var open = Anki_Collection_OpenCollectionRequest()
        open.collectionPath = collectionPath
        open.mediaFolderPath = mediaFolder
        let _: Anki_Generic_Empty = try call(RPC.collectionService, RPC.openCollection, open)
    }

    deinit { ankiffi_close_backend(UnsafeMutablePointer(handle)) }

    /// Encode `input`, run the method, decode the protobuf response `T`.
    private func call<T: SwiftProtobuf.Message>(_ service: UInt32, _ method: UInt32,
                                                 _ input: SwiftProtobuf.Message) throws -> T {
        let inBytes = try input.serializedData()
        let res: AnkiffiBytes = inBytes.withUnsafeBytes {
            ankiffi_command(UnsafeMutablePointer(handle), service, method,
                            $0.bindMemory(to: UInt8.self).baseAddress, inBytes.count)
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
        ScoreEstimate(hasValue: s.hasValue, point: s.point, coverage: s.coverage, reason: s.reason)
    }
    static func concept(_ c: Anki_Confidence_ConceptStat) -> ConceptStat {
        ConceptStat(bucket: c.bucket, subject: c.subject, topic: c.topic, cardCount: Int(c.cardCount),
                    reviewCount: Int(c.reviewCount), proficiency: c.proficiency,
                    hasProficiency: c.hasProficiency, questionsAnswered: Int(c.questionsAnswered),
                    mastered: c.mastered, elo: c.elo, level: c.level, rung: Int(c.rung),
                    subconcepts: c.subconcepts.map(sub))
    }
    static func sub(_ s: Anki_Confidence_SubconceptStat) -> SubconceptStat {
        SubconceptStat(bucket: s.bucket, name: s.name, elo: s.elo, hasElo: s.hasElo,
                       proficiency: s.proficiency, questionsAnswered: Int(s.questionsAnswered),
                       mastered: s.mastered, level: s.level, memory: s.memory, hasMemory: s.hasMemory,
                       reasoningElo: s.reasoningElo, hasReasoning: s.hasReasoning, rung: Int(s.rung))
    }
    static func question(_ q: Anki_Confidence_Question) -> Question {
        Question(id: q.id, bucket: q.bucket, subject: q.subject, topic: q.topic,
                 subconcept: q.subconcept, difficulty: Int(q.difficulty), stem: q.stem,
                 choices: q.choices.map { Choice(text: $0.text) }, correctIndex: Int(q.correctIndex),
                 skill: q.skill, targetElo: q.targetElo, buckets: q.concepts.map { $0.bucket },
                 kOptions: Int(q.kOptions))
    }
}
