import Foundation

// Swift mirror of proto/anki/confidence.proto. The Anki backend returns these
// (mapped from protobuf); the Mock backend builds them directly. Field meanings
// match the proto exactly so the mobile UI shows the same numbers as desktop.

public struct SubconceptStat: Codable, Identifiable, Hashable {
    public var bucket: String
    public var name: String
    public var elo: Double            // TOTAL proficiency P (0 when !hasElo)
    public var hasElo: Bool
    public var proficiency: Double     // 0-100 (never shown raw; drives the bar)
    public var questionsAnswered: Int
    public var mastered: Bool
    public var level: String
    public var memory: Double
    public var hasMemory: Bool
    public var reasoningElo: Double
    public var hasReasoning: Bool
    public var rung: Int               // 1..5 skill-ladder rung (0 => no data)
    public var id: String { bucket }

    public init(bucket: String, name: String, elo: Double = 0, hasElo: Bool = false,
                proficiency: Double = 0, questionsAnswered: Int = 0, mastered: Bool = false,
                level: String = "", memory: Double = 0, hasMemory: Bool = false,
                reasoningElo: Double = 0, hasReasoning: Bool = false, rung: Int = 0) {
        self.bucket = bucket; self.name = name; self.elo = elo; self.hasElo = hasElo
        self.proficiency = proficiency; self.questionsAnswered = questionsAnswered
        self.mastered = mastered; self.level = level; self.memory = memory
        self.hasMemory = hasMemory; self.reasoningElo = reasoningElo
        self.hasReasoning = hasReasoning; self.rung = rung
    }
}

public struct ConceptStat: Codable, Identifiable, Hashable {
    public var bucket: String
    public var subject: String
    public var topic: String
    public var cardCount: Int
    public var reviewCount: Int
    public var proficiency: Double
    public var hasProficiency: Bool
    public var questionsAnswered: Int
    public var mastered: Bool
    public var elo: Double             // TOTAL proficiency P for the topic
    public var level: String
    public var rung: Int
    public var subconcepts: [SubconceptStat]
    public var id: String { bucket }

    public init(bucket: String, subject: String, topic: String, cardCount: Int = 0,
                reviewCount: Int = 0, proficiency: Double = 0, hasProficiency: Bool = false,
                questionsAnswered: Int = 0, mastered: Bool = false, elo: Double = 0,
                level: String = "", rung: Int = 0, subconcepts: [SubconceptStat] = []) {
        self.bucket = bucket; self.subject = subject; self.topic = topic
        self.cardCount = cardCount; self.reviewCount = reviewCount
        self.proficiency = proficiency; self.hasProficiency = hasProficiency
        self.questionsAnswered = questionsAnswered; self.mastered = mastered
        self.elo = elo; self.level = level; self.rung = rung; self.subconcepts = subconcepts
    }
}

public struct ScoreEstimate: Codable, Hashable {
    public var hasValue: Bool
    public var point: Double
    public var low: Double
    public var high: Double
    public var coverage: Double
    public var sureness: Double
    public var reason: String
    public init(hasValue: Bool = false, point: Double = 0, low: Double = 0, high: Double = 0,
                coverage: Double = 0, sureness: Double = 0, reason: String = "") {
        self.hasValue = hasValue; self.point = point; self.low = low; self.high = high
        self.coverage = coverage; self.sureness = sureness; self.reason = reason
    }
    /// Plain-language confidence for the "how sure" indicator (honesty rule).
    public var surenessLabel: String {
        sureness < 0.5 ? "low" : (sureness < 0.8 ? "medium" : "high")
    }
}

/// Adaptive study-plan + readiness state (mirrors the desktop). Absent profile
/// (`hasProfile == false`) => the app shows onboarding. Everything is computed by
/// the shared Rust engine so mobile and desktop behave identically.
public struct StudyPlanState: Codable, Hashable {
    public var hasProfile: Bool
    public var examDate: String
    public var desiredScore: Int
    public var currentScore: Int
    public var daysLeft: Int        // -1 when unknown
    public var recommendedElo: Int
    public var currentElo: Int
    public var projectedScore: Int
    public var dayIndex: Int
    public var stage: String        // "flashcards" | "test" | "done"
    public var focusSubjects: [String]
    public var flashcards: Int
    public var reviewCards: Int
    public var testLen: Int
    public var weakSubtopics: [String]
    // Near-exam days split into several flashcards -> mini-test cycles; these
    // describe the CURRENT cycle.
    public var currentFocus: String
    public var focusIndex: Int
    public var focusTotal: Int
    public init(hasProfile: Bool = false, examDate: String = "", desiredScore: Int = 0,
                currentScore: Int = 0, daysLeft: Int = -1, recommendedElo: Int = 0,
                currentElo: Int = 0, projectedScore: Int = 0, dayIndex: Int = 0,
                stage: String = "flashcards", focusSubjects: [String] = [], flashcards: Int = 0,
                reviewCards: Int = 0, testLen: Int = 10, weakSubtopics: [String] = [],
                currentFocus: String = "", focusIndex: Int = 0, focusTotal: Int = 1) {
        self.hasProfile = hasProfile; self.examDate = examDate; self.desiredScore = desiredScore
        self.currentScore = currentScore; self.daysLeft = daysLeft; self.recommendedElo = recommendedElo
        self.currentElo = currentElo; self.projectedScore = projectedScore; self.dayIndex = dayIndex
        self.stage = stage; self.focusSubjects = focusSubjects; self.flashcards = flashcards
        self.reviewCards = reviewCards; self.testLen = testLen; self.weakSubtopics = weakSubtopics
        self.currentFocus = currentFocus; self.focusIndex = focusIndex; self.focusTotal = focusTotal
    }
    /// The current cycle's focus subject, humanized (falls back to the first).
    public var currentFocusLabel: String {
        let f = currentFocus.isEmpty ? (focusSubjects.first ?? "") : currentFocus
        return f.replacingOccurrences(of: "_", with: " ")
    }
}

public struct Overview: Codable {
    public var concepts: [ConceptStat]
    public var memory: ScoreEstimate        // recall of studied cards (FSRS)
    public var performance: ScoreEstimate   // the headline Proficiency Elo
    public var readiness: ScoreEstimate
    public var totalCards: Int
    public var reviewsToday: Int
    public var reviewsTotal: Int
    public var conceptsStudied: Int
    /// The main overarching topics as the backend derives them from the deck
    /// tree (empty for mock/preview data — see `Overview.mainTopics`).
    public var providedTopics: [SubjectStat]
    /// Onboarding + today's plan + readiness (from the shared Rust engine).
    public var plan: StudyPlanState
    public init(concepts: [ConceptStat] = [], memory: ScoreEstimate = .init(),
                performance: ScoreEstimate = .init(),
                readiness: ScoreEstimate = .init(), totalCards: Int = 0, reviewsToday: Int = 0,
                reviewsTotal: Int = 0, conceptsStudied: Int = 0, providedTopics: [SubjectStat] = [],
                plan: StudyPlanState = .init()) {
        self.concepts = concepts; self.memory = memory; self.performance = performance
        self.readiness = readiness
        self.totalCards = totalCards; self.reviewsToday = reviewsToday
        self.reviewsTotal = reviewsTotal; self.conceptsStudied = conceptsStudied
        self.providedTopics = providedTopics; self.plan = plan
    }
}

/// A main overarching topic — a study-deck topic ("General Chemistry", "Physics
/// and Math", …) or CARS — with the `Subject::Topic` concepts under it. This is
/// the top level shown in "My Topics". The device backend fills these from the
/// deck tree (`Overview.providedTopics`) so mobile matches the desktop exactly;
/// previews fall back to a client-side rollup (`Overview.subjects`).
public struct SubjectStat: Identifiable, Hashable, Codable {
    public var name: String
    public var concepts: [ConceptStat]   // the Subject::Topic concepts under it
    public var elo: Double               // mean of its rated concept Elos
    public var hasProficiency: Bool
    public var id: String { name }
    public init(name: String, concepts: [ConceptStat], elo: Double, hasProficiency: Bool) {
        self.name = name; self.concepts = concepts; self.elo = elo; self.hasProficiency = hasProficiency
    }
}

public extension Overview {
    /// The main overarching topics to show in "My Topics": the backend's
    /// deck-derived list when present (authoritative, matches desktop), else a
    /// client-side by-subject rollup for previews/mocks.
    var mainTopics: [SubjectStat] { providedTopics.isEmpty ? subjects : providedTopics }

    /// Client-side fallback rollup: group concepts by subject (first-seen order),
    /// each subject's Elo the questions-weighted mean of its rated topics.
    var subjects: [SubjectStat] {
        var order: [String] = []
        var groups: [String: [ConceptStat]] = [:]
        for c in concepts {
            let key = c.subject.isEmpty ? c.topic : c.subject
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(c)
        }
        return order.map { name in
            let cs = groups[name] ?? []
            var num = 0.0, den = 0.0
            for t in cs where t.hasProficiency {
                let w = Double(max(1, t.questionsAnswered))
                num += t.elo * w; den += w
            }
            return SubjectStat(name: name, concepts: cs,
                               elo: den > 0 ? num / den : 0, hasProficiency: den > 0)
        }
    }
}

/// A fully-rendered flashcard (question/answer HTML + note-type CSS) for the
/// mobile reviewer. Rendering is done by the Rust core, exactly like desktop.
public struct Flashcard: Codable, Identifiable, Hashable {
    public var cardId: Int64
    public var question: String
    public var answer: String
    public var css: String
    public var id: Int64 { cardId }
    public init(cardId: Int64, question: String, answer: String, css: String) {
        self.cardId = cardId; self.question = question; self.answer = answer; self.css = css
    }
}

public struct Choice: Codable, Hashable {
    public var text: String
    public init(text: String) { self.text = text }
}

public struct Question: Codable, Identifiable, Hashable {
    public var id: Int64
    public var bucket: String
    public var subject: String
    public var topic: String
    public var subconcept: String
    public var difficulty: Int
    public var stem: String
    public var choices: [Choice]
    public var correctIndex: Int
    public var skill: String
    public var targetElo: Double
    public var buckets: [String]       // all concepts the item is tagged with
    public var kOptions: Int
    public init(id: Int64, bucket: String, subject: String = "", topic: String = "",
                subconcept: String = "", difficulty: Int = 1, stem: String, choices: [Choice],
                correctIndex: Int, skill: String = "S2", targetElo: Double = 0,
                buckets: [String] = [], kOptions: Int = 0) {
        self.id = id; self.bucket = bucket; self.subject = subject; self.topic = topic
        self.subconcept = subconcept; self.difficulty = difficulty; self.stem = stem
        self.choices = choices; self.correctIndex = correctIndex; self.skill = skill
        self.targetElo = targetElo; self.buckets = buckets.isEmpty ? [bucket] : buckets
        self.kOptions = kOptions == 0 ? choices.count : kOptions
    }
}

public struct GeneratedTest: Codable {
    public var questions: [Question]
    public var reason: String
    public init(questions: [Question] = [], reason: String = "") {
        self.questions = questions; self.reason = reason
    }
}

public struct QuestionOutcome: Codable {
    public var bucket: String
    public var proficiency: Double
    public var questionsAnswered: Int
    public var totalElo: Double
    public var updatedAxis: String
    public var rung: Int
    public init(bucket: String, proficiency: Double = 0, questionsAnswered: Int = 0,
                totalElo: Double = 0, updatedAxis: String = "", rung: Int = 0) {
        self.bucket = bucket; self.proficiency = proficiency
        self.questionsAnswered = questionsAnswered; self.totalElo = totalElo
        self.updatedAxis = updatedAxis; self.rung = rung
    }
}
