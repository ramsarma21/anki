import SwiftUI

/// "My Topics" hub — mirrors the desktop web app: the top level is the main
/// overarching topics (the MileDown subjects + CARS), each a row whose
/// background is a muted red→green tint by its rolled-up Elo, with a gold
/// proficiency bar and no raw numbers. Expand a subject to see its topics
/// (lowest-Elo first), each with its own bar. Neutral + half bar where there's
/// no data yet.
public struct TopicsHubView: View {
    @EnvironmentObject var model: AppModel
    public init() {}

    public var body: some View {
        NavigationStack {
            List {
                ForEach(sortedSubjects) { subject in
                    SubjectRow(subject: subject)
                }
            }
            .navigationTitle("My Topics")
            .overlay {
                if (model.overview?.mainTopics.isEmpty ?? true) && !model.loading {
                    Text("No topics yet").foregroundStyle(.secondary)
                }
            }
        }
    }

    // Most-red / lowest-Elo first (per design); topics with no data sink to the bottom.
    private var sortedSubjects: [SubjectStat] {
        (model.overview?.mainTopics ?? []).sorted { a, b in
            if a.hasProficiency != b.hasProficiency { return a.hasProficiency && !b.hasProficiency }
            return a.elo < b.elo
        }
    }
}

struct SubjectRow: View {
    let subject: SubjectStat

    var body: some View {
        DisclosureGroup {
            ForEach(subject.concepts.sorted { $0.elo < $1.elo }) { t in
                VStack(alignment: .leading, spacing: 6) {
                    Text(t.topic).font(.subheadline)
                    ProficiencyBar(fraction: Theme.eloFraction(t.elo), hasData: t.hasProficiency)
                }
                .padding(.vertical, 4)
                .listRowBackground(Theme.scaleColor(fraction: Theme.eloFraction(t.elo),
                                                    hasData: t.hasProficiency))
            }
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                Text(subject.name).font(.headline)
                ProficiencyBar(fraction: Theme.eloFraction(subject.elo), hasData: subject.hasProficiency)
            }
            .padding(.vertical, 4)
        }
        .listRowBackground(Theme.scaleColor(fraction: Theme.eloFraction(subject.elo),
                                            hasData: subject.hasProficiency))
    }
}
