import SwiftUI

/// Headline dashboard: the Proficiency Elo (front-page number) + study tiles.
public struct DashboardView: View {
    @EnvironmentObject var model: AppModel

    public init() {}

    public var body: some View {
        NavigationStack {
            ScrollView {
                if let ov = model.overview {
                    VStack(spacing: 16) {
                        eloHeadline(ov)
                        HStack(spacing: 12) {
                            tile("Studied today", "\(ov.reviewsToday)", "\(ov.reviewsTotal) all-time")
                            tile("Concepts studied", "\(ov.conceptsStudied)", "of 182")
                        }
                        rated(ov)
                    }
                    .padding()
                } else if model.loading {
                    ProgressView("Loading…").padding(40)
                } else if let e = model.errorText {
                    Text(e).font(.footnote).foregroundStyle(.secondary).padding()
                }
            }
            .navigationTitle("MeerCAT")
        }
    }

    @ViewBuilder private func eloHeadline(_ ov: Overview) -> some View {
        VStack(spacing: 6) {
            Text("Proficiency Elo").font(.subheadline).foregroundStyle(.secondary)
            if ov.performance.hasValue {
                Text("\(Int(ov.performance.point))")
                    .font(.system(size: 46, weight: .bold, design: .rounded))
                    .foregroundStyle(Theme.gold)
                ProficiencyBar(fraction: Theme.eloFraction(ov.performance.point), hasData: true)
                Text("\(Int(ov.performance.coverage * 100))% of concepts have data")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Text("—").font(.system(size: 46, weight: .bold, design: .rounded))
                    .foregroundStyle(.secondary)
                Text(ov.performance.reason).font(.caption).foregroundStyle(.secondary)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(20)
        .background(RoundedRectangle(cornerRadius: 16).fill(Color.gray.opacity(0.08)))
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
