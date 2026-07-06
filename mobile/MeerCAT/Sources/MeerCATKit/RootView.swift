import SwiftUI

/// App-wide store; loads the overview from whichever backend is injected
/// (MockBackend for previews, the native AnkiBackend on device).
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

    /// Wipe MeerCAT progress (Elo, projected score, activity counters) to zero,
    /// then reload. Callers should sync afterwards so it propagates to other
    /// devices. Flashcards and the question bank are kept.
    public func reset() async {
        loading = true; errorText = nil
        do {
            try await backend.resetMeercatState()
            overview = try await backend.conceptOverview()
        } catch { errorText = String(describing: error) }
        loading = false
    }

    /// Save the onboarding profile (a first-ever save clears prior progress) and
    /// reload so the plan appears.
    public func saveProfile(examDate: String, desired: Int, current: Int) async {
        loading = true; errorText = nil
        do {
            try await backend.saveStudyProfile(examDate: examDate, desiredScore: desired,
                                               currentScore: current)
            overview = try await backend.conceptOverview()
        } catch { errorText = String(describing: error) }
        loading = false
    }

    /// Advance the daily plan stage ("flashcards" | "test" | "done"), then reload.
    public func setStage(_ stage: String) async {
        do {
            try await backend.setPlanStage(stage)
            overview = try await backend.conceptOverview()
        } catch { errorText = String(describing: error) }
    }
}

public struct RootView: View {
    @StateObject private var model: AppModel
    @StateObject private var sync: SyncManager
    @Environment(\.scenePhase) private var scenePhase

    public init(backend: MeerCATBackend = MockBackend(), sync: SyncManager? = nil) {
        _model = StateObject(wrappedValue: AppModel(backend: backend))
        _sync = StateObject(wrappedValue: sync ?? SyncManager(backend: backend))
    }

    private var mainTabs: some View {
        TabView {
            DashboardView().tabItem { Label("Dashboard", systemImage: "chart.bar.fill") }
            TopicsHubView().tabItem { Label("My Topics", systemImage: "square.grid.2x2.fill") }
            PracticeView().tabItem { Label("Practice", systemImage: "checklist") }
        }
    }

    public var body: some View {
        Group {
            // First run (no profile yet) => onboarding, exactly like the web.
            if let ov = model.overview, !ov.plan.hasProfile {
                OnboardingView()
            } else {
                mainTabs
            }
        }
        .environmentObject(model)
        .environmentObject(sync)
        .task {
            // Pull the latest from AnkiWeb before first paint, then keep polling
            // so changes made elsewhere (desktop/web) appear within seconds.
            if sync.isLoggedIn { await sync.sync() }
            if model.overview == nil { await model.load() }
            sync.startAutoSync()
        }
        // Each completed sync (incl. a background poll) refreshes the visible
        // data. The overview stays on screen while it reloads, so no flicker.
        .onChange(of: sync.syncGeneration) { _ in Task { await model.load() } }
        // Only poll while the app is in the foreground.
        .onChange(of: scenePhase) { phase in
            switch phase {
            case .active: sync.startAutoSync()
            case .background, .inactive: sync.stopAutoSync()
            @unknown default: break
            }
        }
        // A sheet is a separate presentation context and does NOT inherit the
        // ancestor's environmentObjects, so re-inject them here.
        .sheet(isPresented: $sync.presentingLogin) {
            SyncLoginView()
                .environmentObject(sync)
                .environmentObject(model)
        }
        .alert("Sync conflict", isPresented: $sync.conflictPending) {
            Button("Upload this device") { sync.resolveConflict(.uploadLocal) }
            Button("Download from AnkiWeb") { sync.resolveConflict(.downloadRemote) }
            Button("Cancel", role: .cancel) { sync.resolveConflict(.cancel) }
        } message: {
            Text("This device and AnkiWeb have diverged and can't be merged automatically. "
                 + "Choose which copy to keep — the other is overwritten.")
        }
    }
}

/// Conforms to `App`; add `@main` on this in your Xcode iOS app target's entry.
public struct MeerCATApp: App {
    public init() {}
    public var body: some Scene {
        WindowGroup { RootView(backend: MockBackend()) }
    }
}
