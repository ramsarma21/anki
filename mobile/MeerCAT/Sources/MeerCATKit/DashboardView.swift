import SwiftUI

/// Headline dashboard: the projected MCAT score (front-page number) + study tiles.
public struct DashboardView: View {
    @EnvironmentObject var model: AppModel
    @EnvironmentObject var sync: SyncManager
    @State private var confirmingReset = false
    @State private var showingDailyTest = false
    @State private var showingFlashcards = false
    @State private var showingEloInfo = false

    public init() {}

    public var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    SyncBanner()
                    if let ov = model.overview {
                        if ov.plan.hasProfile { todaysPlanCard(ov.plan) }
                        // One headline box: projected MCAT score + the test-day
                        // readiness it implies. (Memory recall is a per-topic
                        // detail on the hub, not a front-page score.)
                        eloHeadline(ov)
                        HStack(spacing: 12) {
                            tile("Studied today", "\(ov.reviewsToday)", "\(ov.reviewsTotal) all-time")
                            tile("Concepts studied", "\(ov.conceptsStudied)", "of \(ov.concepts.count)")
                        }
                        rated(ov)
                        resetButton
                    } else if model.loading {
                        ProgressView("Loading…").padding(40)
                    } else if let e = model.errorText {
                        Text(e).font(.footnote).foregroundStyle(.secondary).padding()
                    }
                }
                .padding()
            }
            .navigationTitle("MeerCAT")
            .toolbar { ToolbarItem(placement: .primaryAction) { SyncStatusButton() } }
            .sheet(isPresented: $showingDailyTest) {
                PracticeView(daily: true)
                    .environmentObject(model)
                    .environmentObject(sync)
            }
            .sheet(isPresented: $showingFlashcards) {
                FlashcardReviewView(
                    plan: model.overview?.plan ?? StudyPlanState(),
                    onFinish: { await model.setStage("test") })
                    .environmentObject(model)
                    .environmentObject(sync)
            }
            .confirmationDialog("Reset all progress?", isPresented: $confirmingReset,
                                titleVisibility: .visible) {
                Button("Reset Elo & stats", role: .destructive) {
                    Task { await model.reset(); await sync.sync() }
                }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("Sets your Elo, projected score, and activity counters back to zero "
                     + "here and on every device you sync with. Flashcards and the question "
                     + "bank are kept.")
            }
        }
    }

    private func todaysPlanCard(_ p: StudyPlanState) -> some View {
        let focusName = p.currentFocusLabel.isEmpty ? "review" : p.currentFocusLabel
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Today's plan · Day \(max(1, p.dayIndex))").font(.headline)
                Spacer()
                if p.daysLeft >= 0 {
                    Text("\(p.daysLeft)d to exam").font(.caption).foregroundStyle(.secondary)
                }
            }
            if p.focusTotal > 1 {
                Text("Subject \(p.focusIndex + 1) of \(p.focusTotal) today")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if p.stage == "done" {
                Text("Today complete — nice work. A fresh focus unlocks tomorrow.")
                    .font(.subheadline).foregroundStyle(.secondary)
            } else if p.stage == "flashcards" {
                Text("Focus: \(focusName)").font(.subheadline).bold()
                Text("~\(p.flashcards) flashcards on your weakest subtopics, then a "
                     + "\(p.testLen)-question mini-test.")
                    .font(.caption).foregroundStyle(.secondary)
                Button { showingFlashcards = true } label: {
                    HStack { Spacer(); Text("Start flashcards").bold(); Spacer() }
                }
                .buttonStyle(.borderedProminent).tint(Theme.gold)
            } else {
                Text("Focus: \(focusName)").font(.subheadline).bold()
                Text("Flashcards done. A \(p.testLen)-question mini-test on your weakest "
                     + "\(focusName) subtopics, matched to your level.")
                    .font(.caption).foregroundStyle(.secondary)
                Button { showingDailyTest = true } label: {
                    HStack { Spacer(); Text("Take mini-test").bold(); Spacer() }
                }
                .buttonStyle(.borderedProminent).tint(Theme.gold)
            }
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 16).fill(Color.gray.opacity(0.08)))
    }

    /// Test-day readiness, rendered INSIDE the projected-score box. Obeys the
    /// give-up rule: shows the backend's reason when it abstains, else the point,
    /// likely range, coverage, and confidence.
    @ViewBuilder private func readinessBlock(_ s: ScoreEstimate) -> some View {
        Divider().padding(.vertical, 6)
        Text("Test-day readiness").font(.caption).foregroundStyle(.secondary)
        if s.hasValue {
            Text("\(Int(s.point.rounded()))%").font(.title2.bold()).foregroundStyle(Theme.gold)
            Text("likely \(Int(s.low.rounded()))–\(Int(s.high.rounded()))%")
                .font(.caption2).foregroundStyle(.secondary)
            ProficiencyBar(fraction: max(0, min(1, s.point / 100)), hasData: true)
            Text("\(Int((s.coverage * 100).rounded()))% covered · \(s.surenessLabel) confidence")
                .font(.caption2).foregroundStyle(.secondary)
        } else {
            Text(s.reason.isEmpty ? "Study + take a mini-test to unlock readiness." : s.reason)
                .font(.caption2).foregroundStyle(.secondary)
        }
    }

    private var resetButton: some View {
        Button(role: .destructive) { confirmingReset = true } label: {
            Label("Reset progress", systemImage: "arrow.counterclockwise")
                .font(.footnote)
        }
        .padding(.top, 4)
    }

    @ViewBuilder private func eloHeadline(_ ov: Overview) -> some View {
        VStack(spacing: 6) {
            HStack(spacing: 5) {
                Text("Projected MCAT").font(.subheadline).foregroundStyle(.secondary)
                Button { showingEloInfo = true } label: {
                    Image(systemName: "info.circle").font(.caption).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }
            if ov.performance.hasValue {
                // The band comes straight from the backend's ScoreEstimate
                // (low/high Elo -> projected score), not a locally invented
                // spread — so the number and its range share one named source.
                let mid = Theme.projectedScore(ov.performance.point)
                let lo = Theme.projectedScore(ov.performance.low)
                let hi = Theme.projectedScore(ov.performance.high)
                Text(lo == hi ? "\(mid)" : "\(lo)–\(hi)")
                    .font(.system(size: 46, weight: .bold, design: .rounded))
                    .foregroundStyle(Theme.gold)
                ProficiencyBar(fraction: Theme.eloFraction(ov.performance.point), hasData: true)
                Text(ov.performance.sureness < 0.8
                    ? "Provisional — answer more to sharpen it"
                    : "Likely score range · out of 472–528")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Text("—").font(.system(size: 46, weight: .bold, design: .rounded))
                    .foregroundStyle(.secondary)
                Text("Answer practice questions to project your score")
                    .font(.caption).foregroundStyle(.secondary)
            }
            readinessBlock(ov.readiness)
        }
        .frame(maxWidth: .infinity)
        .padding(20)
        .background(RoundedRectangle(cornerRadius: 16).fill(Color.gray.opacity(0.08)))
        .alert("How Elo maps to your MCAT score", isPresented: $showingEloInfo) {
            Button("Got it", role: .cancel) {}
        } message: {
            Text("Your projected score is your overall Proficiency Elo placed on the "
                 + "472–528 scale:\n\nMCAT 500 ≈ 2000\nMCAT 505 ≈ 2150\nMCAT 510 ≈ 2300\n"
                 + "MCAT 515 ≈ 2450\nMCAT 520 ≈ 2650\nMCAT 528 ≈ 2900\n\n"
                 + "Roughly every ~30 Elo is one scaled point; the exam-ready ~2400 "
                 + "mark is about a 513–514.")
        }
    }

    private func tile(_ label: String, _ value: String, _ sub: String) -> some View {
        VStack(spacing: 4) {
            Text(value).font(.title2.bold())
            Text(label).font(.caption).foregroundStyle(.secondary)
            Text(sub).font(.caption2).foregroundStyle(.tertiary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 14)
        .background(RoundedRectangle(cornerRadius: 14).fill(Color.gray.opacity(0.08)))
    }

    @ViewBuilder private func rated(_ ov: Overview) -> some View {
        let rated = ov.concepts.filter { $0.hasProficiency }.sorted { $0.elo < $1.elo }
        if !rated.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                Text("Topics by proficiency").font(.headline)
                ForEach(rated) { c in
                    HStack {
                        Text(c.topic).font(.subheadline)
                        Spacer()
                        Text("Level \(c.rung)/5").font(.caption).foregroundStyle(.secondary)
                    }
                    ProficiencyBar(fraction: Theme.eloFraction(c.elo), hasData: true)
                }
            }
            .padding().background(RoundedRectangle(cornerRadius: 14).fill(Color.gray.opacity(0.06)))
        }
    }
}
