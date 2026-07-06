import SwiftUI
import MeerCATKit

/// MeerCAT iOS app entry. Runs the SAME Rust core as desktop via ankiffi: opens
/// a collection in the app's Documents dir, drives the `confidence` service
/// (dashboard + practice + Elo), and syncs two-way with AnkiWeb through the same
/// sync engine desktop uses. The collection starts empty and is populated by the
/// first sync (a full download) — no bundled snapshot, no mock fallback, so any
/// failure to open the real core is shown rather than silently masked.
@main
struct MeerCATMobileApp: App {
    private let backend: AnkiBackend?
    private let openError: String?

    init() {
        do {
            backend = try Self.openBackend()
            openError = nil
        } catch {
            backend = nil
            openError = String(describing: error)
        }
    }

    var body: some Scene {
        WindowGroup {
            if let backend {
                RootView(backend: backend)
            } else {
                BackendUnavailableView(message: openError ?? "Unknown error")
            }
        }
    }

    private static func openBackend() throws -> AnkiBackend {
        let fm = FileManager.default
        let docs = fm.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let colPath = docs.appendingPathComponent("collection.anki2")
        let mediaFolder = docs.appendingPathComponent("collection.media")
        let mediaDB = docs.appendingPathComponent("collection.media.db2")
        try fm.createDirectory(at: mediaFolder, withIntermediateDirectories: true)
        return try AnkiBackend(collectionPath: colPath.path,
                               mediaFolder: mediaFolder.path,
                               mediaDB: mediaDB.path)
    }
}

private struct BackendUnavailableView: View {
    let message: String
    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.largeTitle).foregroundStyle(.orange)
            Text("Couldn't open the Anki core").font(.headline)
            Text(message).font(.footnote).foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .padding()
    }
}
