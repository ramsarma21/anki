# MeerCAT architecture — two apps, one engine

MeerCAT is an MCAT study app built on a fork of Anki. The **desktop app** (PyQt)
and the **iOS companion** are not two projects: they share one engine (Anki's
Rust core, `rslib`) and one data model (the Anki collection), and they sync.

```
            ┌───────────────────────────────────────────────┐
            │                Anki Rust core (rslib)          │
            │  FSRS scheduler · collection · sync ·          │
            │  ConfidenceService (MeerCAT scoring engine)    │
            └───────────────┬───────────────┬───────────────┘
       protobuf over        │               │  protobuf over
       PyO3 (rsbridge)      │               │  C FFI (ankiffi)
            ┌───────────────┴───┐       ┌───┴────────────────┐
            │  Desktop (PyQt)   │       │  iOS (SwiftUI)      │
            │  qt/aqt/*.py      │       │  mobile/MeerCAT*    │
            └───────────────────┘       └────────────────────┘
                     │                            │
                     └────────── AnkiWeb sync ────┘
```

- **Desktop** embeds the Rust core through `pylib/rsbridge` (PyO3). The
  MeerCAT screens (`qt/aqt/dashboard.py`, `practice_test.py`, `study_plan.py`,
  and the confidence reviewer) call the `ConfidenceService` RPCs via
  `col._backend`.
- **iOS** runs the *same* Rust core through a plain C FFI shim
  (`mobile/ankiffi`, exposed to Swift as the `Ankiffi` module). `AnkiBackend`
  (`mobile/MeerCATApp`) serializes the same protobuf messages and calls
  `ankiffi_command`. The scheduler is **not** re-implemented in Swift.
- **Shared scoring.** Memory, performance, and readiness are computed once in
  Rust (`ConfidenceService::ConceptOverview`) and rendered identically on both
  surfaces, each with a range and each obeying the same give-up rule.
- **Sync.** All MeerCAT state (per-concept Elo, test history, study profile)
  lives in the standard Anki collection/config, so it replicates over AnkiWeb
  sync exactly like cards and reviews. See `docs/meercat/models.md` for the
  scores and `evals/sync_test.py` for the offline-merge + conflict rule.

## Repository map

| Area | Path |
|---|---|
| Scoring engine (Rust) | `rslib/src/confidence/` |
| Protobuf contract | `proto/anki/confidence.proto` |
| Desktop screens (Python/Qt) | `qt/aqt/{dashboard,practice_test,study_plan}.py` |
| iOS app | `mobile/MeerCAT` (UI kit), `mobile/MeerCATApp` (app + FFI), `mobile/ankiffi` (Rust FFI) |
| Offline item pipeline (AI) | `itemgen/` |
| Evals & proofs | `evals/` (`just evals`, `just bench`) |
| Rust-change note | `docs/meercat/rust-change.md` |
| Model descriptions | `docs/meercat/models.md` |

## Building both apps

### Desktop

```bash
just run                 # build pylib + qt and launch (debug)
just build               # build only (pylib + qt)
just wheels              # build installable wheels
```

A packaged desktop installer is produced by the release workflow
(`.github/workflows/release.yml`, macOS/Windows/Linux via Briefcase; see
`docs/releasing.md`).

### iOS companion

The SwiftUI UI kit builds and previews on macOS with mock data:

```bash
swift build --package-path mobile/MeerCAT --disable-sandbox
```

The on-device app links the Rust engine via an xcframework:

```bash
cd mobile/MeerCATApp
./make_xcframework.sh    # builds Ankiffi.xcframework from mobile/ankiffi
xcodegen                 # generate the .xcodeproj from project.yml
# open MeerCATApp.xcodeproj and run on a simulator/device
```

See `mobile/MeerCAT/README_iOS.md` and `mobile/MeerCATApp/README.md` for detail.

## AI off

Both apps run with AI switched off and still produce a score. Set the synced
config key `meercatAiEnabled = false` (helper: `aqt.study_plan.ai_enabled`); the
shared engine then serves only human-curated items. Scores are computed from the
engine and recorded outcomes, never from AI, so nothing about the score depends
on AI being on. Runtime AI *generation* is disabled by default — all AI content
is authored and vetted offline in `itemgen/`.
