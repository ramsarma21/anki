// Real backend: Swift ⇄ the Anki Rust core via the ankiffi C shim.
//
// Opens a collection and drives the SAME services the desktop uses — the
// `confidence` service (dashboard + practice + Elo) and the sync service
// (two-way AnkiWeb sync). Service/method indices come from the generated
// dispatch table (out/pylib/anki/_backend_generated.py).

import Foundation
import Ankiffi
import SwiftProtobuf
import MeerCATKit

private enum RPC {
    // BackendSyncService = 1: sync_media=0, abort_media_sync=1, media_sync_status=2,
    // sync_login=3, sync_status=4, sync_collection=5, full_upload_or_download=6,
    // abort_sync=7, set_custom_certificate=8.
    static let syncService: UInt32 = 1
    static let syncLogin: UInt32 = 3
    static let syncStatus: UInt32 = 4
    static let syncCollection: UInt32 = 5
    static let fullUploadOrDownload: UInt32 = 6
    static let abortSync: UInt32 = 7

    // CollectionService = 3: open_collection=0.
    static let collectionService: UInt32 = 3
    static let openCollection: UInt32 = 0

    // ConfidenceService = 29: concept_overview=0, generate_proficiency_test=1,
    // record_question_outcome=2, record_test_attempt=3, list_test_attempts=4,
    // reset_meercat_state=5.
    static let confidenceService: UInt32 = 29
    static let conceptOverview: UInt32 = 0
    static let generateTest: UInt32 = 1
    static let recordOutcome: UInt32 = 2
    static let resetMeercatState: UInt32 = 5
    static let saveStudyProfile: UInt32 = 6
    static let setPlanStage: UInt32 = 7
    static let getFlashcards: UInt32 = 8
    static let answerFlashcard: UInt32 = 9
}

enum AnkiError: Error { case openFailed, backend(String), badResponse }

public final class AnkiBackend: MeerCATBackend, @unchecked Sendable {
    private let handle: OpaquePointer
    // Serializes every FFI call and keeps blocking work (sync!) off the main
    // thread. The backend serializes internally too; this mirrors that Swift-side.
    private let queue = DispatchQueue(label: "com.meercat.ankibackend")

    public init(collectionPath: String, mediaFolder: String, mediaDB: String,
                langs: [String] = ["en"]) throws {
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
        open.mediaDbPath = mediaDB
        _ = try invoke(RPC.collectionService, RPC.openCollection, open.serializedData())
    }

    deinit { ankiffi_close_backend(handle) }

    // MARK: FFI plumbing

    /// Synchronous one-shot: encode is done by the caller; runs the command and
    /// returns the raw response bytes (or throws a decoded backend error).
    private func invoke(_ service: UInt32, _ method: UInt32, _ inBytes: Data) throws -> Data {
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
        return data
    }

    /// Async: encode `input`, run on the serial queue (off-main), decode `T`.
    private func call<T: SwiftProtobuf.Message>(_ service: UInt32, _ method: UInt32,
                                                _ input: SwiftProtobuf.Message) async throws -> T {
        let inBytes = try input.serializedData()
        let data: Data = try await withCheckedThrowingContinuation { cont in
            queue.async {
                do { cont.resume(returning: try self.invoke(service, method, inBytes)) }
                catch { cont.resume(throwing: error) }
            }
        }
        return try T(serializedBytes: data)
    }

    // MARK: MeerCATBackend — confidence service

    public func conceptOverview() async throws -> Overview {
        let r: Anki_Confidence_ConceptOverviewResponse =
            try await call(RPC.confidenceService, RPC.conceptOverview, Anki_Generic_Empty())
        return Map.overview(r)
    }

    public func generateTest(max: Int, focusSubject: String = "",
                             focusRatio: Double = 0) async throws -> GeneratedTest {
        var req = Anki_Confidence_GenerateTestRequest()
        req.maxQuestions = UInt32(Swift.max(0, max))
        req.focusSubject = focusSubject
        req.focusRatio = focusRatio
        let r: Anki_Confidence_GeneratedTest =
            try await call(RPC.confidenceService, RPC.generateTest, req)
        return GeneratedTest(questions: r.questions.map(Map.question), reason: r.reason)
    }

    public func recordOutcome(questionId: Int64, correct: Bool, bucket: String, buckets: [String],
                              skill: String, targetElo: Double, kOptions: Int) async throws -> QuestionOutcome {
        var req = Anki_Confidence_RecordQuestionOutcomeRequest()
        req.questionID = questionId; req.correct = correct; req.bucket = bucket
        req.buckets = buckets; req.skill = skill; req.targetElo = targetElo
        req.kOptions = UInt32(kOptions)
        let r: Anki_Confidence_QuestionOutcome =
            try await call(RPC.confidenceService, RPC.recordOutcome, req)
        return QuestionOutcome(bucket: r.bucket, proficiency: r.proficiency,
                               questionsAnswered: Int(r.questionsAnswered), totalElo: r.totalElo,
                               updatedAxis: r.updatedAxis, rung: Int(r.rung))
    }

    public func resetMeercatState() async throws {
        let _: Anki_Generic_Empty = try await call(
            RPC.confidenceService, RPC.resetMeercatState, Anki_Generic_Empty())
    }

    public func saveStudyProfile(examDate: String, desiredScore: Int, currentScore: Int) async throws {
        var req = Anki_Confidence_StudyProfile()
        req.examDate = examDate
        req.desiredScore = UInt32(max(0, desiredScore))
        req.currentScore = UInt32(max(0, currentScore))
        let _: Anki_Generic_Empty = try await call(
            RPC.confidenceService, RPC.saveStudyProfile, req)
    }

    public func setPlanStage(_ stage: String) async throws {
        var req = Anki_Confidence_SetPlanStageRequest()
        req.stage = stage
        let _: Anki_Generic_Empty = try await call(
            RPC.confidenceService, RPC.setPlanStage, req)
    }

    public func getFlashcards(focusSubject: String, limit: Int, weakSubtopics: [String],
                              reviewLimit: Int, includeReview: Bool) async throws -> [Flashcard] {
        var req = Anki_Confidence_GetFlashcardsRequest()
        req.focusSubject = focusSubject
        req.limit = UInt32(Swift.max(0, limit))
        req.weakSubtopics = weakSubtopics
        req.reviewLimit = UInt32(Swift.max(0, reviewLimit))
        req.includeReview = includeReview
        let r: Anki_Confidence_FlashcardBatch =
            try await call(RPC.confidenceService, RPC.getFlashcards, req)
        return r.cards.map {
            Flashcard(cardId: $0.cardID, question: $0.question, answer: $0.answer, css: $0.css)
        }
    }

    public func answerFlashcard(cardId: Int64, confidence: Int) async throws {
        var req = Anki_Confidence_AnswerFlashcardRequest()
        req.cardID = cardId
        req.confidence = UInt32(Swift.max(1, Swift.min(10, confidence)))
        let _: Anki_Generic_Empty = try await call(
            RPC.confidenceService, RPC.answerFlashcard, req)
    }

    // MARK: MeerCATBackend — sync service

    public var supportsSync: Bool { true }

    public func syncLogin(username: String, password: String,
                          endpoint: String?) async throws -> SyncCredentials {
        var req = Anki_Sync_SyncLoginRequest()
        req.username = username
        req.password = password
        if let endpoint, !endpoint.isEmpty { req.endpoint = endpoint }
        let auth: Anki_Sync_SyncAuth = try await call(RPC.syncService, RPC.syncLogin, req)
        return SyncCredentials(hkey: auth.hkey,
                               endpoint: auth.hasEndpoint ? auth.endpoint : nil,
                               username: username)
    }

    public func syncCollection(credentials: SyncCredentials,
                               resolveConflict: @Sendable () async -> SyncConflictChoice)
        async throws -> SyncOutcome {
        var auth = Anki_Sync_SyncAuth()
        auth.hkey = credentials.hkey
        if let endpoint = credentials.endpoint, !endpoint.isEmpty { auth.endpoint = endpoint }

        var req = Anki_Sync_SyncCollectionRequest()
        req.auth = auth
        req.syncMedia = false  // MeerCAT state lives in the collection DB, not media
        let resp: Anki_Sync_SyncCollectionResponse =
            try await call(RPC.syncService, RPC.syncCollection, req)

        // The server may redirect us to a shard endpoint; persist + reuse it.
        var updated = credentials
        if resp.hasNewEndpoint, !resp.newEndpoint.isEmpty {
            updated.endpoint = resp.newEndpoint
            auth.endpoint = resp.newEndpoint
        }

        switch resp.required {
        case .noChanges:
            return SyncOutcome(result: .noChanges, credentials: updated)
        case .normalSync:
            // A normal sync is performed in-line by sync_collection; reaching here
            // means the merge is applied.
            return SyncOutcome(result: .merged, credentials: updated)
        case .fullDownload:
            try await fullSync(auth: auth, upload: false)
            return SyncOutcome(result: .fullDownloaded, credentials: updated)
        case .fullUpload:
            try await fullSync(auth: auth, upload: true)
            return SyncOutcome(result: .fullUploaded, credentials: updated)
        case .fullSync:
            switch await resolveConflict() {
            case .downloadRemote:
                try await fullSync(auth: auth, upload: false)
                return SyncOutcome(result: .fullDownloaded, credentials: updated)
            case .uploadLocal:
                try await fullSync(auth: auth, upload: true)
                return SyncOutcome(result: .fullUploaded, credentials: updated)
            case .cancel:
                return SyncOutcome(result: .cancelled, credentials: updated)
            }
        case .UNRECOGNIZED:
            throw AnkiError.badResponse
        }
    }

    private func fullSync(auth: Anki_Sync_SyncAuth, upload: Bool) async throws {
        var req = Anki_Sync_FullUploadOrDownloadRequest()
        req.auth = auth
        req.upload = upload
        // server_usn left unset → media sync is skipped (we sync collection only).
        let _: Anki_Generic_Empty = try await call(RPC.syncService, RPC.fullUploadOrDownload, req)
    }
}

/// Maps generated protobuf → MeerCATKit models (field-for-field with the proto).
private enum Map {
    static func overview(_ r: Anki_Confidence_ConceptOverviewResponse) -> Overview {
        let concepts = r.concepts.map(concept)
        // The backend's deck-derived topics are authoritative; attach each one's
        // Subject::Topic concepts (matched by subject) for the expandable rows.
        let provided = r.topics.map { t in
            SubjectStat(
                name: t.name,
                concepts: concepts.filter { $0.subject.caseInsensitiveCompare(t.name) == .orderedSame },
                elo: t.elo, hasProficiency: t.hasProficiency_p)
        }
        return Overview(
            concepts: concepts,
            memory: score(r.memory),
            performance: score(r.performance), readiness: score(r.readiness),
            totalCards: Int(r.totalCards), reviewsToday: Int(r.reviewsToday),
            reviewsTotal: Int(r.reviewsTotal), conceptsStudied: Int(r.conceptsStudied),
            providedTopics: provided, plan: plan(r.plan))
    }
    static func plan(_ p: Anki_Confidence_StudyPlanState) -> StudyPlanState {
        StudyPlanState(
            hasProfile: p.hasProfile_p, examDate: p.examDate, desiredScore: Int(p.desiredScore),
            currentScore: Int(p.currentScore), daysLeft: Int(p.daysLeft),
            recommendedElo: Int(p.recommendedElo), currentElo: Int(p.currentElo),
            projectedScore: Int(p.projectedScore), dayIndex: Int(p.dayIndex), stage: p.stage,
            focusSubjects: p.focusSubjects, flashcards: Int(p.flashcards),
            reviewCards: Int(p.reviewCards), testLen: Int(p.testLen), weakSubtopics: p.weakSubtopics,
            currentFocus: p.currentFocus, focusIndex: Int(p.focusIndex), focusTotal: Int(p.focusTotal))
    }
    static func score(_ s: Anki_Confidence_ScoreEstimate) -> ScoreEstimate {
        ScoreEstimate(hasValue: s.hasValue_p, point: s.point, low: s.low, high: s.high,
                      coverage: s.coverage, sureness: s.sureness, reason: s.reason)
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
