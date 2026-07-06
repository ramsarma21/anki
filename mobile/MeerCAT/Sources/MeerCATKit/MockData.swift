import Foundation

// Realistic, same-shaped sample data (mirrors what the Rust ConceptOverview
// returns for a real collection). Some concepts have proficiency data (colored
// bar), some don't yet (neutral/half bar) — exactly the desktop behavior.
public enum MockData {
    public static let overview = Overview(
        concepts: [
            ConceptStat(
                bucket: "tag:MileDown::General_Chemistry::Acids_and_Bases",
                subject: "General Chemistry", topic: "Acids and Bases",
                cardCount: 42, reviewCount: 210, proficiency: 71, hasProficiency: true,
                questionsAnswered: 18, elo: 2180, level: "Analysis", rung: 3,
                subconcepts: [
                    SubconceptStat(bucket: "tag:MileDown::General_Chemistry::Acids_and_Bases::Buffers_and_Titrations",
                                   name: "Buffers and Titrations", elo: 2260, hasElo: true,
                                   proficiency: 78, questionsAnswered: 11, level: "Analysis",
                                   memory: 9.1, hasMemory: true, reasoningElo: 2260, hasReasoning: true, rung: 3),
                    SubconceptStat(bucket: "tag:MileDown::General_Chemistry::Acids_and_Bases::pH_and_pKa",
                                   name: "pH and pKa", elo: 2020, hasElo: true, proficiency: 64,
                                   questionsAnswered: 7, level: "Application", memory: 8.4,
                                   hasMemory: true, reasoningElo: 2020, hasReasoning: true, rung: 2),
                ]),
            ConceptStat(
                bucket: "tag:MileDown::Biochemistry::Enzymes",
                subject: "Biochemistry", topic: "Enzymes",
                cardCount: 55, reviewCount: 180, proficiency: 58, hasProficiency: true,
                questionsAnswered: 9, elo: 1890, level: "Application", rung: 2,
                subconcepts: [
                    SubconceptStat(bucket: "tag:MileDown::Biochemistry::Enzymes::Kinetics",
                                   name: "Kinetics", elo: 1950, hasElo: true, proficiency: 61,
                                   questionsAnswered: 6, level: "Application", memory: 7.8,
                                   hasMemory: true, reasoningElo: 1950, hasReasoning: true, rung: 2),
                    SubconceptStat(bucket: "tag:MileDown::Biochemistry::Enzymes::Regulation",
                                   name: "Regulation", elo: 0, hasElo: false, proficiency: 0,
                                   questionsAnswered: 0, memory: 6.5, hasMemory: true, rung: 0),
                ]),
            ConceptStat(
                bucket: "tag:MileDown::Behavioral::Learning",
                subject: "Behavioral", topic: "Learning",
                cardCount: 30, reviewCount: 96, proficiency: 0, hasProficiency: false,
                questionsAnswered: 0, elo: 0, level: "", rung: 0,
                subconcepts: [
                    SubconceptStat(bucket: "tag:MileDown::Behavioral::Learning::Conditioning",
                                   name: "Conditioning", memory: 7.2, hasMemory: true),
                ]),
        ],
        memory: ScoreEstimate(hasValue: true, point: 82, low: 74, high: 90, coverage: 0.62,
                              sureness: 0.62),
        performance: ScoreEstimate(hasValue: true, point: 2065, low: 1890, high: 2240,
                                   coverage: 0.62, sureness: 0.62,
                                   reason: "Proficiency Elo across rated topics"),
        readiness: ScoreEstimate(hasValue: true, point: 63, low: 54, high: 72, coverage: 0.42,
                                 sureness: 0.42,
                                 reason: "Blend of memory and performance"),
        totalCards: 2885, reviewsToday: 74, reviewsTotal: 4120, conceptsStudied: 96,
        plan: StudyPlanState(hasProfile: true, examDate: "2026-09-12", desiredScore: 515,
                             currentScore: 505, daysLeft: 69, recommendedElo: 2450,
                             currentElo: 2065, projectedScore: 508, dayIndex: 4, stage: "test",
                             focusSubjects: ["Biochemistry"], flashcards: 20, reviewCards: 8,
                             testLen: 10, weakSubtopics: ["Enzymes", "Amino_Acids"]))

    public static let questions: [Question] = [
        Question(id: 1, bucket: "tag:MileDown::General_Chemistry::Acids_and_Bases::Buffers_and_Titrations",
                 subject: "General Chemistry", topic: "Acids and Bases", subconcept: "Buffers and Titrations",
                 difficulty: 2,
                 stem: "A buffer is prepared with 0.20 M acetic acid and 0.10 M sodium acetate (pKa 4.76). What is the pH?",
                 choices: [Choice(text: "pH = 4.46"), Choice(text: "pH = 5.06"),
                           Choice(text: "pH = 5.26"), Choice(text: "pH = 8.94")],
                 correctIndex: 0, skill: "S2", targetElo: 1850),
        Question(id: 2, bucket: "tag:MileDown::Biochemistry::Enzymes::Kinetics",
                 subject: "Biochemistry", topic: "Enzymes", subconcept: "Kinetics", difficulty: 2,
                 stem: "A competitive inhibitor is added to an enzyme assay. How do Km and Vmax change?",
                 choices: [Choice(text: "Km increases, Vmax unchanged"),
                           Choice(text: "Km unchanged, Vmax decreases"),
                           Choice(text: "Km decreases, Vmax increases"),
                           Choice(text: "Both unchanged")],
                 correctIndex: 0, skill: "S2", targetElo: 1900),
    ]

    public static let flashcards: [Flashcard] = [
        Flashcard(cardId: 1,
                  question: "<b>Michaelis–Menten:</b> what does K<sub>m</sub> represent?",
                  answer: "The substrate concentration at half V<sub>max</sub>.", css: ""),
        Flashcard(cardId: 2, question: "Define <i>competitive inhibition</i>.",
                  answer: "An inhibitor competes with substrate for the active site: apparent "
                        + "K<sub>m</sub> rises, V<sub>max</sub> is unchanged.", css: ""),
    ]
}
