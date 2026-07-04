import SwiftUI

/// "My Topics" hub — mirrors desktop: each topic is a row whose background is a
/// muted red→green tint by its Elo, with a gold proficiency bar and no raw
/// numbers; expand to see subtopics (lowest first) each with its own bar and a
/// "Start studying" action. Neutral + half bar where there's no data yet.
public struct TopicsHubView: View {
    @EnvironmentObject var model: AppModel
    public init() {}

    public var body: some View {
        NavigationStack {
            List {
                ForEach(sortedTopics) { concept in
                    TopicRow(concept: concept)
                }
            }
            .navigationTitle("My Topics")
            .overlay {
                if (model.overview?.concepts.isEmpty ?? true) && !model.loading {
                    Text("No topics yet").foregroundStyle(.secondary)
                }
            }
        }
    }

    // Most-red / lowest-Elo first (per design); topics with no data sink to the bottom.
    private var sortedTopics: [ConceptStat] {
        (model.overview?.concepts ?? []).sorted { a, b in
            if a.hasProficiency != b.hasProficiency { return a.hasProficiency && !b.hasProficiency }
            return a.elo < b.elo
        }
    }
}

struct TopicRow: View {
    let concept: ConceptStat

    var body: some View {
        DisclosureGroup {
            ForEach(concept.subconcepts.sorted { $0.elo < $1.elo }) { s in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text(s.name).font(.subheadline)
                        Spacer()
                        Button("Start studying") { /* route to reviewer for s.bucket */ }
                            .font(.caption).buttonStyle(.bordered)
                    }
                    ProficiencyBar(fraction: Theme.eloFraction(s.elo), hasData: s.hasElo)
                }
                .padding(.vertical, 4)
                .listRowBackground(Theme.scaleColor(fraction: Theme.eloFraction(s.elo), hasData: s.hasElo))
            }
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                Text(concept.topic).font(.headline)
                ProficiencyBar(fraction: Theme.eloFraction(concept.elo), hasData: concept.hasProficiency)
            }
            .padding(.vertical, 4)
        }
        .listRowBackground(Theme.scaleColor(fraction: Theme.eloFraction(concept.elo),
                                            hasData: concept.hasProficiency))
    }
}
