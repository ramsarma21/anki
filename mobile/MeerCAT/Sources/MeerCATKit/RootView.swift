import SwiftUI

/// App-wide store; loads the overview from whichever backend is injected
/// (MockBackend now, AnkiBackend once rslib is linked).
@MainActor public final class AppModel: ObservableObject {
    public let backend: MeerCATBackend
    @Published public var overview: Overview?
    @Published public var loading = false
    @Published public var errorText: String?

    public init(backend: MeerCATBackend) { self.backend = backend }

    public func load() async {
        loading = true; errorText = nil
        do { overview = try await backend.conceptOverview() }
        catch { errorText = String(describing: error) }
        loading = false
    }
}

public struct RootView: View {
    @StateObject private var model: AppModel

    public init(backend: MeerCATBackend = MockBackend()) {
        _model = StateObject(wrappedValue: AppModel(backend: backend))
    }

    public var body: some View {
        TabView {
            DashboardView().tabItem { Label("Dashboard", systemImage: "chart.bar.fill") }
            TopicsHubView().tabItem { Label("My Topics", systemImage: "square.grid.2x2.fill") }
            PracticeView().tabItem { Label("Practice", systemImage: "checklist") }
        }
        .environmentObject(model)
        .task { if model.overview == nil { await model.load() } }
    }
}

/// Conforms to `App`; add `@main` on this in your Xcode iOS app target's entry.
public struct MeerCATApp: App {
    public init() {}
    public var body: some Scene {
        WindowGroup { RootView(backend: MockBackend()) }
    }
}
