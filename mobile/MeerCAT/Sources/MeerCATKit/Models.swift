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
    public var coverage: Double
    public var reason: String
    public init(hasValue: Bool = false, point: Double = 0, coverage: Double = 0, reason: String = "") {
        self.hasValue = hasValue; self.point = point; self.coverage = coverage; self.reason = reason
    }
}

public struct Overview: Codable {
    public var concepts: [ConceptStat]
    public var performance: ScoreEstimate   // the headline Proficiency Elo
    public var readiness: ScoreEstimate
    public var totalCards: Int
    public var reviewsToday: Int
    public var reviewsTotal: Int
    public var conceptsStudied: Int
    public init(concepts: [ConceptStat] = [], performance: ScoreEstimate = .init(),
                readiness: ScoreEstimate = .init(), totalCards: Int = 0, reviewsToday: Int = 0,
                reviewsTotal: Int = 0, conceptsStudied: Int = 0) {
        self.concepts = concepts; self.performance = performance; self.readiness = readiness
        self.totalCards = totalCards; self.reviewsToday = reviewsToday
        self.reviewsTotal = reviewsTotal; self.conceptsStudied = conceptsStudied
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
