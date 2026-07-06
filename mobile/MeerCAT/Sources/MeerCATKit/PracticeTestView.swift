import SwiftUI

/// Practice test flow — the same objective MCQs the backend serves, one at a
/// time; on submit it records the outcome (which updates Elo in the backend)
/// and shows the resulting Elo/level, exactly like desktop.
public struct PracticeView: View {
    @EnvironmentObject var model: AppModel
    @EnvironmentObject var sync: SyncManager
    @Environment(\.dismiss) private var dismiss
    /// A daily-plan mini-test (focus-weighted, presented from the dashboard) vs.
    /// the standalone Practice tab.
    let daily: Bool
    @State private var test: GeneratedTest?
    @State private var index = 0
    @State private var chosen: Int?
    @State private var answered = false
    @State private var correctCount = 0
    @State private var loading = false
    @State private var lastOutcome: QuestionOutcome?

    public init(daily: Bool = false) { self.daily = daily }

    public var body: some View {
        NavigationStack {
            Group {
                if let t = test, index < t.questions.count {
                    questionView(t.questions[index], total: t.questions.count)
                } else if let t = test {
                    summaryView(t)
                } else {
                    startView
                }
            }
            .navigationTitle(daily ? "Today's mini-test" : "Practice")
            .toolbar {
                if daily {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Close") { dismiss() }
                    }
                }
            }
            .task { if daily && test == nil { await start() } }
        }
    }

    private var startView: some View {
        VStack(spacing: 16) {
            Image(systemName: "checklist").font(.system(size: 44)).foregroundStyle(Theme.gold)
            Text(daily ? "Today's mini-test" : "Practice test").font(.title2.bold())
            Text("Objective questions matched to your level. Correctness moves your Proficiency Elo.")
                .multilineTextAlignment(.center).foregroundStyle(.secondary).padding(.horizontal)
            Button(loading ? "Loading…" : "Start test") { Task { await start() } }
                .buttonStyle(.borderedProminent).disabled(loading)
        }.padding()
    }

    private func questionView(_ q: Question, total: Int) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("\(q.topic) · \(q.subconcept)").font(.caption).foregroundStyle(.secondary)
                Text("Question \(index + 1) of \(total)").font(.caption).foregroundStyle(.tertiary)
                Text(q.stem).font(.body)
                ForEach(Array(q.choices.enumerated()), id: \.offset) { i, ch in
                    Button { if !answered { chosen = i } } label: {
                        HStack {
                            Text(ch.text); Spacer()
                            if answered && i == q.correctIndex { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green) }
                            else if answered && i == chosen { Image(systemName: "xmark.circle.fill").foregroundStyle(.red) }
                            else if !answered && i == chosen { Image(systemName: "largecircle.fill.circle") }
                        }
                        .padding()
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: 10).fill(choiceColor(i, q)))
                    }
                    .buttonStyle(.plain).disabled(answered)
                }
                if answered {
                    if let o = lastOutcome {
                        Text("Elo now \(Int(o.totalElo)) · Level \(o.rung)/5 · updated \(o.updatedAxis)")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Button(index + 1 < total ? "Next" : "Finish") { next() }.buttonStyle(.bordered)
                } else {
                    Button("Submit") { Task { await submit(q) } }
                        .buttonStyle(.borderedProminent).disabled(chosen == nil)
                }
            }.padding()
        }
    }

    private func summaryView(_ t: GeneratedTest) -> some View {
        VStack(spacing: 14) {
            Text("Test complete").font(.title2.bold())
            Text("\(correctCount) / \(t.questions.count) correct")
                .font(.title3).foregroundStyle(Theme.gold)
            Button("Done") { Task { await finish() } }.buttonStyle(.borderedProminent)
        }.padding()
    }

    private func finish() async {
        if daily {
            // Advance the daily cycle: to the next focus subject's flashcards, or
            // done if this was the last. Then sync and return to the dashboard.
            await model.setStage("advance")
            await sync.sync()
            dismiss()
        } else {
            reset()
        }
    }

    private func choiceColor(_ i: Int, _ q: Question) -> Color {
        if answered && i == q.correctIndex { return .green.opacity(0.20) }
        if answered && i == chosen { return .red.opacity(0.18) }
        if !answered && i == chosen { return Theme.gold.opacity(0.18) }
        return Color.gray.opacity(0.10)
    }

    private func start() async {
        loading = true
        do {
            if daily, let plan = model.overview?.plan, plan.hasProfile {
                // Focus-weighted on this cycle's subject's weakest subtopics.
                let focus = plan.currentFocus.isEmpty
                    ? (plan.focusSubjects.first ?? "") : plan.currentFocus
                test = try await model.backend.generateTest(
                    max: max(1, plan.testLen), focusSubject: focus, focusRatio: 0.7)
            } else {
                test = try await model.backend.generateTest(
                    max: 5, focusSubject: "", focusRatio: 0)
            }
        } catch {
            test = GeneratedTest(reason: String(describing: error))
        }
        index = 0; chosen = nil; answered = false; correctCount = 0; loading = false
    }

    private func submit(_ q: Question) async {
        guard let c = chosen else { return }
        let isCorrect = c == q.correctIndex
        if isCorrect { correctCount += 1 }
        lastOutcome = try? await model.backend.recordOutcome(
            questionId: q.id, correct: isCorrect, bucket: q.bucket, buckets: q.buckets,
            skill: q.skill, targetElo: q.targetElo, kOptions: q.kOptions)
        answered = true
        // Push the new Elo/revlog out so desktop reflects it (coalesced).
        Task { await sync.sync() }
    }

    private func next() { index += 1; chosen = nil; answered = false; lastOutcome = nil }
    private func reset() { test = nil; index = 0; chosen = nil; answered = false; correctCount = 0 }
}
