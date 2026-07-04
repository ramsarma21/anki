import SwiftUI
import MeerCATKit

/// MeerCAT iOS app entry. Runs the SAME Rust core as desktop via ankiffi:
/// opens a collection in the app's Documents dir and drives the `confidence`
/// service (dashboard + practice + Elo). Falls back to MockBackend only if the
/// native backend can't open, so the UI is always visible while iterating.
@main
struct MeerCATMobileApp: App {
    @State private var backend: MeerCATBackend = MeerCATMobileApp.makeBackend()

    var body: some Scene {
        WindowGroup { RootView(backend: backend) }
    }

    static func makeBackend() -> MeerCATBackend {
        let fm = FileManager.default
        let docs = fm.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let colPath = docs.appendingPathComponent("collection.anki2")
        let mediaPath = docs.appendingPathComponent("collection.media")

        // Seed from a bundled collection on first launch (mirrors desktop data).
        if !fm.fileExists(atPath: colPath.path),
           let seed = Bundle.main.url(forResource: "collection", withExtension: "anki2") {
            try? fm.copyItem(at: seed, to: colPath)
        }
        try? fm.createDirectory(at: mediaPath, withIntermediateDirectories: true)

        do {
            return try AnkiBackend(collectionPath: colPath.path, mediaFolder: mediaPath.path)
        } catch {
            print("[MeerCAT] native backend unavailable (\(error)); using mock data")
            return MockBackend()
        }
    }
}
