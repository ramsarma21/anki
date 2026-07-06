import SwiftUI

// Visual language mirrored from the desktop dashboard: a GOLD progress fill on a
// neutral track, and a MUTED red→green background tint driven by the topic's Elo
// (never garish at the extremes). No data => neutral background + half, faded bar.
public enum Theme {
    public static let gold = Color(red: 0.79, green: 0.60, blue: 0.12)   // #c99a1f

    /// Map an Elo (1000–3000) to 0…1 for the bar fill.
    public static func eloFraction(_ elo: Double) -> Double {
        max(0.0, min(1.0, (elo - 1000.0) / 2000.0))
    }

    /// Piecewise-linear map from an aggregate Elo back onto the 472–528 MCAT
    /// scale (mirrors `study_plan.projected_score` on desktop). Elo stays the
    /// engine under the hood; this is only for display.
    public static func projectedScore(_ elo: Double) -> Int {
        let anchors: [(Double, Double)] = [
            (472, 1500), (500, 2000), (510, 2300), (515, 2450), (520, 2650), (528, 2900),
        ]
        if elo <= anchors[0].1 { return Int(anchors[0].0) }
        if elo >= anchors[anchors.count - 1].1 { return Int(anchors[anchors.count - 1].0) }
        for i in 0 ..< (anchors.count - 1) {
            let (s0, e0) = anchors[i]
            let (s1, e1) = anchors[i + 1]
            if elo <= e1 {
                let t = e1 != e0 ? (elo - e0) / (e1 - e0) : 0
                return Int((s0 + t * (s1 - s0)).rounded())
            }
        }
        return Int(anchors[anchors.count - 1].0)
    }

    /// Muted red→green by fraction (0=red-ish, 1=green-ish); neutral when no data.
    public static func scaleColor(fraction: Double, hasData: Bool) -> Color {
        guard hasData else { return Color.gray.opacity(0.10) }
        let hueDeg = 10.0 + max(0, min(1, fraction)) * 100.0   // 10°..110°, never pure red/green
        return Color(hue: hueDeg / 360.0, saturation: 0.42, brightness: 0.90).opacity(0.55)
    }
}

/// The proficiency bar: gold fill = proficiency; empty/half + faded when no data.
public struct ProficiencyBar: View {
    public let fraction: Double
    public let hasData: Bool
    public init(fraction: Double, hasData: Bool) {
        self.fraction = fraction; self.hasData = hasData
    }
    public var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                RoundedRectangle(cornerRadius: 6).fill(Color.gray.opacity(0.18))
                RoundedRectangle(cornerRadius: 6)
                    .fill(Theme.gold)
                    .frame(width: geo.size.width * (hasData ? fraction : 0.5))
                    .opacity(hasData ? 1.0 : 0.30)
            }
        }
        .frame(height: 12)
        .accessibilityLabel(hasData ? "Proficiency \(Int(fraction * 100)) percent" : "Not enough data")
    }
}
