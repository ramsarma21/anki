# MeerCAT — MCAT prep, built on Anki

MeerCAT is a study app for the **MCAT** (Medical College Admission Test). It is
the "False Confidence Fix" fork of [Anki](https://apps.ankiweb.net): it keeps
Anki's proven spaced-repetition engine and adds an objective-performance layer
on top, so you find out where you're actually MCAT-ready instead of just where
you *feel* ready.

## About

Flashcards tell you what you can recall; they don't tell you whether you can
*apply* it under exam conditions. MeerCAT closes that gap with two independent
channels:

- **Memory** — self-report / recall, driven by Anki's native FSRS scheduling.
- **Proficiency** — objective performance on MCAT-style application questions.

Where the two disagree — you feel you know a concept but can't apply it — that's
the false-confidence signal MeerCAT is built to surface.

On top of Anki, this fork adds:

- **A Command Center dashboard** — per-concept memory vs. proficiency side by
  side, areas of struggle, coverage across the MCAT subjects, and a projected
  score band (472–528).
- **Practice tests** — weak-first batteries of application questions that score
  a per-concept Elo (Knowledge + Reasoning) on a shared 1000–3000 scale.
- **An offline item-generation pipeline** (`itemgen/`) that authors,
  adversarially verifies, and calibrates a vetted MCQ bank.

All state lives in the standard Anki collection, so your progress syncs across
devices via AnkiWeb like the rest of your data.

## Getting Started

Two apps, one engine (Anki's Rust core): a desktop app and an iOS companion that
share the same cards, scores, and sync. See the
[architecture overview](./docs/meercat/architecture.md) for the full picture.

**Desktop:**

```bash
just run       # build pylib + qt and launch
just build     # build only
just wheels    # build installable wheels
```

**iOS companion:**

```bash
swift build --package-path mobile/MeerCAT --disable-sandbox   # UI kit (macOS preview)
cd mobile/MeerCATApp && ./make_xcframework.sh && xcodegen     # on-device app
```

For general Anki development see [Development](./docs/development.md).

## How MeerCAT works (and how it's proven)

- **The engine change** (a new Rust `ConfidenceService` + scoring): see the
  [one-page Rust-change note](./docs/meercat/rust-change.md).
- **The three scores** (memory · performance · readiness, each with a range and
  a give-up rule): see [model descriptions](./docs/meercat/models.md).
- **Proof it works** — a re-runnable, deterministic eval suite (leakage,
  paraphrase, calibration, AI card check, AI-vs-baseline, crash, offline sync,
  ablation) and a speed benchmark:

```bash
just evals     # runs every proof and prints a pass/fail table (see evals/README.md)
just bench     # p50/p95/worst on a 50,000-card deck
```

- **AI off:** both apps run with AI switched off and still give a score — set the
  synced config `meercatAiEnabled = false`; scores come from the engine, never
  from AI. All AI content is authored and vetted offline in [`itemgen/`](./itemgen).

MeerCAT is built on Anki. Upstream Anki source, contribution guidelines, and
betas live at the [Anki repository](https://github.com/ankitects/anki) and
[website](https://apps.ankiweb.net).

## License

MeerCAT inherits Anki's license: [LICENSE](./LICENSE) (GNU AGPL v3 or later).
