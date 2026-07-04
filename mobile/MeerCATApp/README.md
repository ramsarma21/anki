# MeerCAT — iOS app (live backend)

A native SwiftUI app that runs the **same Anki Rust core as desktop** (via the
`ankiffi` C-ABI shim) and drives the MeerCAT `confidence` service: dashboard,
"My Topics", and objective practice tests off the embedded 293-question bank.

`MeerCATKit` (in `../MeerCAT`) is the shared UI + models + backend protocol.
This project wraps it in an iOS app target and swaps `MockBackend` for
`AnkiBackend`, which opens a real collection and talks to `rslib`.

## Build & run (simulator)

Prereqs: Xcode (not just CLT), `xcodegen`, `protoc-gen-swift`, and the iOS rust
targets (`rustup target add aarch64-apple-ios-sim aarch64-apple-ios`).

```bash
# 1. Build the Rust core into Ankiffi.xcframework (gitignored; regenerate here)
./mobile/MeerCATApp/make_xcframework.sh

# 2. (Only if protos changed) regenerate the Swift protobufs
protoc --proto_path=proto --swift_out=mobile/MeerCATApp/Sources/Generated proto/anki/*.proto

# 3. Generate + open the Xcode project (or build from CLI)
cd mobile/MeerCATApp
xcodegen generate
open MeerCAT.xcodeproj      # pick an iOS Simulator, press Cmd-R
```

## Synced data

`App.swift` opens `Documents/collection.anki2` in the app sandbox. To mirror
desktop, copy your collection in (this is what "synced" means today — a
snapshot, not live two-way sync):

```bash
UDID=<booted sim udid>            # xcrun simctl list devices | grep Booted
C=$(xcrun simctl get_app_container "$UDID" com.meercat.mobile data)
cp "$HOME/Library/Application Support/Anki2/User 1/collection.anki2" "$C/Documents/collection.anki2"
xcrun simctl launch --terminate-running-process "$UDID" com.meercat.mobile
```

For **live** two-way sync, wire the AnkiWeb sync RPCs (sync protos are already
generated in `Sources/Generated/anki/sync.pb.swift`) behind a Sync button.

## Layout

- `project.yml` — XcodeGen spec (source of truth; the `.xcodeproj` is generated)
- `Sources/App.swift` — `@main`; injects `AnkiBackend` (falls back to mock)
- `Sources/AnkiBackend.swift` — RPCs over `ankiffi` (mirrors `../MeerCAT/AnkiBridge`)
- `Sources/Generated/anki/*.pb.swift` — SwiftProtobuf types for the anki protos
- `Ankiffi.xcframework` — built by `make_xcframework.sh` (gitignored)
