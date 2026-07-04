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

For building and developing, see [Development](./docs/development.md) and the
project `justfile` (`just run` to build and launch).

MeerCAT is built on Anki. Upstream Anki source, contribution guidelines, and
betas live at the [Anki repository](https://github.com/ankitects/anki) and
[website](https://apps.ankiweb.net).

## License

MeerCAT inherits Anki's license: [LICENSE](./LICENSE) (GNU AGPL v3 or later).
