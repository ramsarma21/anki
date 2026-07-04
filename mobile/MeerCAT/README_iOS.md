# MeerCAT mobile (iOS) — same app, SwiftUI

A native SwiftUI frontend that shows the **same MeerCAT data and screens** as the
desktop dashboard, over the **same backend** (the Rust `confidence` service in
`rslib`). This package (`MeerCATKit`) is the UI + models + backend contract. It
**compiles today** (`swift build`) with a `MockBackend` that renders real-shaped
data. Connecting the live backend + shipping to a device is the wiring below.

## What's here
- `Models.swift` — Swift mirror of `proto/anki/confidence.proto` (ConceptStat, SubconceptStat, Question, …).
- `Backend.swift` — `MeerCATBackend` protocol + `MockBackend` (renders now) + `AnkiBackend` (rslib stub).
- `Theme.swift` — gold proficiency bar + muted red→green Elo scale (mirrors desktop).
- `DashboardView` / `TopicsHubView` / `PracticeTestView` / `RootView` — the three screens.

## Run the UI now (mock data)
Open `Package.swift` in Xcode → it builds `MeerCATKit`. Add a tiny iOS **App target**
whose entry is:
```swift
import SwiftUI
import MeerCATKit
@main struct MeerCATiOS: App { var body: some Scene { WindowGroup { RootView(backend: MockBackend()) } } }
```
Run on the simulator — Dashboard / My Topics / Practice all work against `MockData`.

## Wire the REAL backend — concrete recipe
The bridge is already built: **`mobile/ankiffi`** is a C-ABI shim around the Anki
backend (mirrors `pylib/rsbridge`, `cargo check`-verified), and
`AnkiBridge/{ankiffi.h, module.modulemap, AnkiBackend.swift}` is the Swift side.
Remaining steps run on your Mac (you have Xcode + the simulator):

1. **Build `ankiffi` → `Ankiffi.xcframework`:**
   ```sh
   rustup target add aarch64-apple-ios aarch64-apple-ios-sim
   cargo build -p ankiffi --release --target aarch64-apple-ios
   cargo build -p ankiffi --release --target aarch64-apple-ios-sim
   xcodebuild -create-xcframework \
     -library target/aarch64-apple-ios/release/libankiffi.a     -headers mobile/MeerCAT/AnkiBridge \
     -library target/aarch64-apple-ios-sim/release/libankiffi.a -headers mobile/MeerCAT/AnkiBridge \
     -output mobile/MeerCAT/Ankiffi.xcframework
   ```
   (The embedded question bank `rslib/src/confidence/mcat_questions.json` ships inside it automatically.)
2. **Generate SwiftProtobuf types** for the messages `AnkiBackend.swift` uses:
   ```sh
   brew install swift-protobuf   # provides protoc-gen-swift
   protoc -I proto --swift_out=mobile/MeerCAT/Generated \
     proto/anki/generic.proto proto/anki/backend.proto \
     proto/anki/collection.proto proto/anki/confidence.proto
   ```
   Add `apple/swift-protobuf` (SPM) + the generated `*.swift` to the app target.
3. **Fill the RPC indices** in `AnkiBackend.swift` (`enum RPC`): after a desktop build,
   grep the generated `out/pylib/anki/_backend_generated.py` for the ConfidenceService
   methods — they call `self._run_command(SERVICE, METHOD, …)`; copy those integers.
4. **Xcode app target**: add `MeerCATKit` (this package), `Ankiffi.xcframework`, the
   `AnkiBridge/` files, and the generated protobuf; entry:
   ```swift
   @main struct MeerCATiOS: App {
     var body: some Scene { WindowGroup {
       RootView(backend: try! AnkiBackend(collectionPath: colPath, mediaFolder: mediaPath))
     } }
   }
   ```
5. **Sync**: MeerCAT state lives in the synced collection (revlog for memory; proficiency/
   test state in synced config), so Anki's built-in sync (also in the core) propagates it —
   call the sync RPCs (or reuse Anki sync) pointed at AnkiWeb or a self-hosted sync server.
   Desktop ↔ iOS stay in lockstep with **no separate server**.

## Notes
- `itemgen/` stays offline; it only produces `mcat_questions.json`, which is compiled into `rslib`.
- Anki is AGPL-3 — fine for personal use; note it if distributing.
- Keep MeerCAT *logic* in `rslib` and the UI thin (SwiftUI here, Qt/Python on desktop) so both platforms stay in sync automatically.
