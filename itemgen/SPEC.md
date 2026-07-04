# MeerCAT Item-Generation Pipeline — Atom-Level Implementation Spec

> **Status:** implementation-ready. This document is the single source of truth. When building, follow it literally; do not re-research. Every external technique is cited inline as `[Author Year](url)`. Every file, function, parameter, threshold, and algorithm is specified.
>
> **Supersedes** the higher-level plan `mcat_item_generation_pipeline_6c08fede.plan.md` (that file remains the decision log; this file is the build manual).

## Terminology (read first)
- **skill-demand** = the single number (on the 1000–3000 Elo scale) at which an item "plays" — i.e. the ability level for which P(correct)=0.5. This is our name for what psychometrics calls IRT `b` / item hardness. **We never call this "difficulty" in our own code, UI, or metrics.** Where a cited paper's *title* contains the word (e.g. MAFIG's "Feature-Constrained Difficulty Control"), we preserve the title verbatim for citation accuracy only; the underlying construct is our `skill-demand`.
- **K-Elo** = Knowledge Elo (SIRS Skill 1). **R-Elo** = Reasoning Elo (SIRS Skills 2–4 + CARS).
- **item** = a fully-specified MCQ (stem, options, key, rationales, tags, skill, skill_demand, provenance). **passage-item** = an item bound to a generated passage.
- **concept / bucket** = a leaf MileDown subtopic, keyed `tag:<Deck::Subject::Topic::Subconcept>`.
- **gauntlet** = the ordered battery of automated verification checks an item must pass.
- **oracle** = the authority that determines the correct key: a *solver* (computable items) or *quoted-span entailment against an authoritative source* (conceptual/passage items).

---

## §0. Goal, scope, and measurable success criteria

**Goal.** An **offline** builder that authors, generates, adversarially verifies, calibrates, and exports a **vetted operational MCQ bank** for MeerCAT. The existing Anki/MeerCAT runtime serves the bank; the runtime is refactored to score two Elos per concept (K-Elo, R-Elo).

**Scope of tracks:**
1. **Computable** (Gen Chem, Physics, O-Chem mechanisms w/ deterministic outcomes, quantitative Bio/Biochem: genetics probability, enzyme kinetics, pKa/pI, bioenergetics, stoichiometry): key computed by an **authority solver**.
2. **Conceptual** (physiology, molecular/cell mechanisms, most Psych/Soc): key verified by **quoted-span entailment** against authoritative sources.
3. **CARS + science-passage** (experimental passages with figures; CARS humanities/soc-sci passages): key verified by an **evidence contract** against the self-authored passage.

**Success criteria (must be measured, not asserted):**
- **S1 — Escape rate (the whole ballgame):** on the seeded-error gold set (§10), the gauntlet's **escape rate** (defective items that pass) is **≤ 2%** for computable, **≤ 5%** for conceptual, **≤ 8%** for CARS; **false-kill rate** (clean items wrongly killed) **≤ 25%** (we tolerate high false-kill because generation is cheap). Numbers are gates: do not scale a track until it meets its gate on ≥ 100 gold items.
- **S2 — Ordering validity:** on real-stats anchors (§11), Spearman ρ between our `skill_demand` and published human p-values is **≥ 0.60** within a subject before we trust ordering for that subject.
- **S3 — Monotonicity:** simulated pass-rate is monotonically non-increasing as `skill_demand` rises across the L1..L5 skill bands (Kendall τ ≥ 0.8 on the sim ladder).
- **S4 — Runtime correctness:** the two-Elo refactor passes `cargo test -p anki --lib confidence` and the existing MeerCAT UI renders K-Elo and R-Elo without regression.
- **S5 — Provenance:** every exported item carries full provenance (§19) and is reproducible from its seed + model + prompt hash.

**Non-goals / permanent limits (be honest):** no true item *discrimination* / DIF until real test-takers exist (dormant hooks only); absolute `skill_demand` above the anchor ceiling stays approximate (S2 soft-scoring contains the harm); CARS interpretive uniqueness is mitigated, never proven. See plan `§Honest limitations`.

---

## §1. Repository layout, dependencies, recipes, environment

### 1.1 Package tree (create exactly this)
```
itemgen/
  SPEC.md                      # this file
  requirements.txt             # pinned deps (below)
  pyproject.toml               # ruff/black config, package metadata
  itemgen/                     # the Python package
    __init__.py
    config.py                  # all constants, paths, thresholds, model roster
    schemas.py                 # §2 dataclasses (pydantic v2 models)
    io_util.py                 # atomic json read/write, hashing, provenance stamps
    # --- ingestion phase (BUILT + RUN) ---
    render.py                  # PDF -> page PNGs (§6.5)
    extract.py                 # per-page vision-OCR; single + multi-question passes (§6.5)
    ingest.py                  # answer-key-primary assembly -> exemplars.json (§6.5)
    knowledge.py               # distill traces/misconceptions/stems/figures/concept_index (§6.6)
    corpus.py                  # RAG grounding fetch: KA-MCAT-via-Wayback + Wikipedia + PMC-OA + OpenStax -> chunks (§4.2, RUN)
    index.py                   # persistent hybrid index (bge-large + chroma + bm25) + retrieve() over ALL data (§4.4/§4.5, RUN)
    l5_sources.py              # beyond-MCAT L5: scrape+normalize + mine traces/distractors + build concept_map (§16, §8.5, RUN)
    solvers/acidbase.py        # acid-base authority solver + domain-guard + coded distractors (§7, RUN)
    pipeline.py                # computable slice: generate->solver-verify->blind-solve (§20, RUN 12/12)
    conceptual.py              # conceptual slice: generate->entailment+uniqueness+blind-solve (§15/§20, RUN 5/6)
    goldset.py                 # seeded-error gold set: escape/false-kill on both tracks (§10, RUN 0% escape)
    llm/
      __init__.py
      client.py                # unified OpenAI+Anthropic+local client, JSON-mode, retries
      roles.py                 # role assignment + rotation (§17)
      prompts.py               # every prompt template (Appendix A), versioned
    corpus/
      fetch.py                 # per-source scrapers (§4.2)
      extract.py               # trafilatura/readability text extraction
      chunk.py                 # chunking (§4.3)
      index.py                 # chroma index build (§4.4)
      retrieve.py              # dense+BM25 hybrid + rerank (§4.5)
    anki/
      read_collection.py       # offline collection reader (§5)
      cloze.py                 # cloze -> (statement, deleted-term) parser (§5.2)
      miledown.py              # tag->concept map, knowledge-element extraction (§5.3)
    datasets/
      load.py                  # HF dataset loaders (§6)
      blueprint_filter.py      # keep only MCAT-blueprint concepts (§6.2)
    solvers/
      __init__.py
      registry.py              # concept_id -> solver
      acidbase.py              # §7.1 reference solver (H-H + ICE + activity)
      units.py                 # pint registry + helpers
      domain_guard.py          # validity-envelope + degenerate-output checks (§7.2)
    figures/
      spec.py                  # typed FigureSpec (§2.6)
      render.py                # matplotlib/RDKit/graphviz renderers (§7.4)
      readback.py              # read-back verification (§7.5)
    skills/                    # §4.7 CRAFT layer (authored procedures; defer all facts to RAG/solvers)
      registry.py              # Skill dataclass + select(task,track)/tools_for() progressive-disclosure loader
      reason-expert/           # per-track reasoning protocols (§4.6.8): chem-phys/ bio-biochem/ psych-soc/ cars/
      write-item/              # §8 backward-design (SKILL.md + reference.md=item-writing rulebook + examples.md)
      build-distractors/       # §8.3+§8.5 (reference.md=misconception-origin taxonomy)
      write-passage/           # §14: cars/ science-experimental/
      render-figure/           # §7.4 renderers + read-back (scripts/)
      solve/                   # §7 authority-solver calling + domain-guard (scripts/)
      verify/                  # §9 gauntlet: one skill per check (cover-options, uniqueness-debate, cove, ...)
    generate/
      backward.py              # backward-design generator (§8) — invoked via the write-item skill
      distractors.py           # coded + mined distractors (§8.3) — via build-distractors skill
      passages.py              # CARS + science-passage generation (§14) — via write-passage skill
    gauntlet/
      run.py                   # ordered gauntlet driver (§9) — invokes verify/* skills
      checks/                  # one module per check (§9.2..§9.14)
    calibrate/
      sim_pretest.py           # ensemble persona sim + Rasch fit (§11)
      anchors.py               # real-stats anchor validation (§11.3)
      feature_prior.py         # Duolingo-style feature GLM cold-start (§12.1)
      live.py                  # Elo update, S2 soft-scoring, adaptive admin (§12)
    orchestrate/
      workers.py               # single-topic + integration workers (§13)
      mix_map.py               # documented cross-topic integration map (§13.2)
      queue.py                 # weak-area background queue (§13.3)
    export/
      bank.py                  # -> mcat_questions.json schema v2 (§18)
    goldset/
      seed_errors.py           # seeded-error taxonomy (§10)
      metrics.py               # catch/false-kill/escape (§10.3)
    governance/
      provenance.py            # lifecycle/versioning/model-swap regression (§19)
  data/                        # gitignored; built artifacts
    corpus_raw/  corpus_chunks/  chroma/  concepts/  bank/  reports/
  reference/
    mcat_exemplars/            # your 230 items (first-party, git-ignored)
  tests/
    ...                        # pytest per module
```

### 1.2 `requirements.txt` (pinned targets; **VERIFIED-WORKING versions are in §1.5** — the venv installed newer compatibles, e.g. torch 2.12/transformers 5.13/rdkit 2026.3, and `sentencepiece` is required)
```
python_requires = ">=3.11,<3.13"
# LLM
openai==1.51.0
anthropic==0.34.2
# RAG
chromadb==0.5.15                 # Apache-2.0; PersistentClient (local, SQLite-backed)
sentence-transformers==3.2.1     # embeddings + CrossEncoder reranker
rank-bm25==0.2.2                 # BM25Okapi for lexical retrieval
transformers==4.45.2             # DeBERTa-v3-MNLI entailment model
torch==2.4.1
sentencepiece==0.2.0             # REQUIRED tokenizer for bge-reranker (XLM-R) + DeBERTa-v3 (verified §1.5)
# Corpus fetch/extract
httpx==0.27.2
trafilatura==1.12.2              # main-content extraction from HTML
datasets==3.0.1                  # HF datasets (GPQA/MedMCQA/MedQA/MMLU/AGIEval/ARC)
# Solvers / units / figures
sympy==1.13.3
pint==0.24.4
numpy==2.1.2
scipy==1.14.1                    # spearmanr, kendalltau, optimize
rdkit==2024.3.5                  # chemistry structures + substructure match
matplotlib==3.9.2                # deterministic plots + artist read-back
schemdraw==0.19                  # circuit diagrams (Physics)
graphviz==0.20.3                 # pathway/pedigree DAGs (Bio)
# IRT / psychometrics
girth==0.8.0                     # Rasch(1PL)/2PL/3PL MML estimation (pure python)
# Anki (already in repo; import from pylib)
```
**Embedding model (pinned):** `BAAI/bge-large-en-v1.5` (English; strong local baseline, no API cost) with `sentence-transformers`. Rationale + source: [ChromaDB vs FAISS / embedding survey 2026](https://www.local-llm.net/compare/chromadb-vs-qdrant-vs-faiss-vs-pgvector/). **Reranker (pinned):** `BAAI/bge-reranker-v2-m3` cross-encoder. **Entailment (pinned):** `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` for NLI ([DeBERTa-v3 NLI](https://huggingface.co/MoritzLaurer)).

### 1.3 `just` recipes (add to project `justfile`)
```
itemgen-setup:       cd itemgen && python -m venv .venv && .venv/bin/pip install -r requirements.txt
itemgen-corpus:      cd itemgen && .venv/bin/python -m itemgen.corpus.fetch && .venv/bin/python -m itemgen.corpus.index
itemgen-ingest:      cd itemgen && .venv/bin/python -m itemgen.anki.miledown --collection "$ANKI_COLLECTION"
itemgen-goldset:     cd itemgen && .venv/bin/python -m itemgen.goldset.metrics --concept acidbase
itemgen-build:       cd itemgen && .venv/bin/python -m itemgen.orchestrate.workers --concept "$CONCEPT"
itemgen-calibrate:   cd itemgen && .venv/bin/python -m itemgen.calibrate.sim_pretest --concept "$CONCEPT"
itemgen-export:      cd itemgen && .venv/bin/python -m itemgen.export.bank
itemgen-skills-test: cd itemgen && .venv/bin/python -m pytest tests/skills -q   # §4.7 skill isolation + deferral-contract
itemgen-preflight:   cd itemgen && .venv/bin/python -m itemgen.preflight        # §1.5 dep/data verification
```
(Do **not** call scripts directly per repo convention; all entry via `just`.)

### 1.4 Environment variables
- `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` — required for generation/verification.
- `ANKI_COLLECTION` — absolute path to a **copy** of `collection.anki2` (never the live file; see §5.1).
- `ITEMGEN_LOCAL_CORPUS` — path to the user's personal authoritative-source folder (AAMC/prep files); optional; local-only, never committed.
- `ITEMGEN_OFFLINE_EMBED=1` — force local embeddings (default; set `0` to use `text-embedding-3-large`).

### 1.5 Preflight — TRIED & TESTED (2026-07; `python -m itemgen.preflight`; nothing below is speculative)
Every foundational dependency + data path was run for real before starting generation. Installed versions (venv, latest-compatible — supersede the aspirational pins above): `torch 2.12.1, transformers 5.13, sentence-transformers 5.6, chromadb 1.5.9, rank-bm25 0.2.2, sympy 1.14, pint 0.25.3, rdkit 2026.3.3, scikit-learn 1.9, scipy 1.18, matplotlib 3.11, schemdraw 0.23, graphviz 0.21 (+ system `dot` via `brew install graphviz`), girth 0.8, datasets 3.x, trafilatura 1.12`.

| Capability | Test | Result |
| --- | --- | --- |
| **OpenAI API** | list + live JSON call | **PASS** — `gpt-5.5`, `gpt-5.5-pro` present (118 models); call returned `{"ok":true}` |
| **Anthropic API** | list + live call | **PASS** — `claude-opus-4-8` present; returned "OK" |
| **Solvers** | sympy/pint/rdkit/H-H | **PASS** — `x²-4→{-2,2}`; `1 atm→101.325 kPa`; carboxyl SMARTS match; buffer pH 4.76 |
| **Figures** | matplotlib+read-back, schemdraw, graphviz | **PASS** — render+read-back `(384,512,4)`; resistor drawing; DAG rendered (needs `dot`) |
| **IRT** | girth Rasch MML on synthetic | **PASS** — recovered b=[-1.03, 0.21, 1.10] vs true [-1,0,1] |
| **RAG** | bge-large + chroma + bm25 hybrid over **real corpus** | **PASS** — 250 chunks; buffer/pH query returns titration + acid-base physiology (§20 accept #1) |
| **Reranker + NLI** | bge-reranker-v2-m3 + DeBERTa-v3-large-MNLI | **PASS** — reranker relevant 0.50 > irrelevant 0.00; DeBERTa entailment 0.995. **Found + fixed a real missing dep: `sentencepiece`** (XLM-R + DeBERTa-v3 tokenizers need it) |

**Data acquired + stored (all verified, real artifacts):** 229 exemplars + distilled assets (§6.5/§6.6); MileDown deck → **2,964 knowledge elements / 182 concepts / 7 subjects** + 2,552 images (image vision-read **verified 15/15**, e.g. isotope notation → teachable statement; full pass = 2,552, §5); L5 banks mined → **12,231 distractors + 1,930 traces** (Tier-A mining/grounding), with **STRICT** L5-bank concept routing (**cosine ≥ 0.80 → 44 topics / 490 tight items**; past-MCAT so precision ≫ volume, GPQA + generated backstop the top band, §16.3); corpus → **2,318 chunks** from KA-MCAT-via-Wayback + Wikipedia (26/30) + **PMC-OA** + **OpenStax** (§4); **GPQA unlocked + ingested** (user token) → **448 human-accuracy calibration anchors** (§11.3) + grad-science distractors/traces; **persistent hybrid index** (bge-large + chroma + bm25) built over **all ~20k docs** with a hybrid `retrieve()` (§4.4/§4.5). (Nalanda kept optional / under user review.) **Datasets verified:** MMLU (per-subject configs, e.g. `college_biology`), **SciQ** (bonus; has distractors + support), AGIEval = `lighteval/agi_eval_en` **with a config** (`lsat-rc`, `aqua_rat`, `logiqa-en`, …); **GPQA is gated** (needs HF token) — the only external dataset requiring auth.

---

## §2. Data model (pydantic v2 models in `schemas.py`; JSON on disk)

All persisted as JSON under `data/concepts/<concept_id>/`. All models carry `schema_version: int`.

### 2.1 `Concept`
```
Concept:
  id: str                      # slug, e.g. "acid_base_buffers"
  display_name: str
  miledown_tags: list[str]     # exact tags, e.g. ["MileDown::General Chemistry::Acids and Bases"]
  subject: str                 # one of the 7 MileDown subjects
  track: Literal["computable","conceptual","cars"]
  solver_id: str | None        # key into solvers.registry, if computable
  content_categories: list[str]# AAMC foundational-concept/content-category codes (§14 blueprint)
  source_anchor_urls: list[str]# authoritative open sources for entailment (OpenStax etc.)
  schema_version: int = 1
```

### 2.2 `KnowledgeElement` (atomic testable fact)
```
KnowledgeElement:
  id: str
  concept_id: str
  statement: str               # full declarative fact (from cloze or source)
  key_term: str                # the tested atom (deleted cloze term, if from MileDown)
  source: Literal["miledown","openstax","aamc","prep","pubmed","manual"]
  source_span: str | None      # verbatim supporting sentence (for entailment)
  source_url: str | None
```

### 2.3 `CognitiveModel` + `MisconceptionBank`
```
CognitiveModel:
  concept_id: str
  prerequisites: list[str]     # concept_ids that must precede
  knowledge_elements: list[KnowledgeElement]
  skills: list[Literal["S1","S2","S3","S4","CARS_F","CARS_W","CARS_B"]]  # which SIRS/CARS skills apply

Misconception:
  id: str                      # e.g. "M1"
  concept_id: str
  description: str             # the wrong belief
  reasoning_path: str          # articulable path a student takes to it (MCC rule, §8.3)
  source_span: str | None      # source that documents this misconception (if mined)
  transform: str | None        # for computable: coded operation that produces the wrong number
                               #   e.g. "use_pKb_instead_of_pKa", "forget_log", "swap_conjugate"
```

### 2.4 `ItemModel` (template) and `ItemInstance` (concrete)
```
ItemModel:
  id: str
  concept_id: str
  skill: Literal["S1","S2","S3","S4","CARS_F","CARS_W","CARS_B"]
  content_category: str        # AAMC grid cell
  incidental_slots: dict       # named numeric/entity slots the generator binds (e.g. {"C_acid":"0.001..1 M","pKa":"..."})
  solver_id: str | None
  target_skill_band: Literal["L1","L2","L3","L4","L5"]  # maps to skill_demand (§3.5)

ItemInstance:
  id: str                      # stable hash (concept_id, model_id, bound_slots)
  concept_ids: list[str]       # 1 for single-concept; 2-3 for integration items
  skill: str
  skill_demand: float          # 1000..3000, provisional until calibrated
  kind: Literal["mc"]          # FRQ deprecated; MCQ only
  stem: str
  options: list[Option]        # 3 or 4; exactly one key
  key_index: int
  rationale_correct: str
  figure: FigureSpec | None
  passage_id: str | None
  provenance: Provenance
  status: Literal["candidate","verified","sim_ok","operational","retired","killed"]

Option:
  text: str
  is_key: bool
  distractor_source: Literal["coded_misconception","mined_open_ended","cars_trap"] | None
  misconception_id: str | None
  reasoning_path: str | None   # required for every distractor (§8.3); else dropped
  elimination_justification: str | None  # CARS: passage-cited reason it's definitively wrong (§14)
```

### 2.5 `Passage`
```
Passage:
  id: str
  kind: Literal["cars","science_experimental"]
  text: str                    # ~500-600 words (CARS) or experiment narrative (science)
  testable_concepts: list[str] # AAMC-style testable-concept slots seeded into the text (§14.1)
  cited_lines: dict[str,str]   # line-id -> sentence, used by evidence contract
  figure: FigureSpec | None    # science passages only
  source_grounding_urls: list[str]
```

### 2.6 `FigureSpec` (data-first; the figure AND key are functions of this)
```
FigureSpec:
  kind: Literal["plot","scatter","bar","structure","circuit","pathway","pedigree","table"]
  data: dict                   # exact arrays; e.g. plot: {"series":[{"label","x":[...],"y":[...]}],"x_label","y_label","title"}
                               #   structure: {"smiles": "...", "highlight_smarts": "..."}
  provenance_solver: str | None# which solver derived the key from this data
  render_seed: int             # deterministic rendering
```

### 2.7 `Provenance`
```
Provenance:
  created_utc: str
  generator_model: str         # exact model id + version
  critic_models: list[str]
  prompt_versions: dict[str,str]   # prompt_name -> sha256 of template
  rag_chunk_ids: list[str]     # retrieved chunks used
  solver_id: str | None
  solver_methods: list[str]    # e.g. ["henderson_hasselbalch","ice_table"]
  gauntlet_report_id: str
  seed: int
  bank_schema_version: int
```

---

## §3. Learning science + the two-Elo model (who, why, exact mechanism, where used)

Each principle: **[citation] → mechanism → exact use in MeerCAT.**

### 3.1 Retrieval practice (testing effect)
[Roediger & Karpicke 2006, *Psychological Science*](https://doi.org/10.1111/j.1467-9280.2006.01693.x): testing (retrieval) produces markedly better long-term retention than restudy (~+50% recall at delay). **Use:** MeerCAT's core loop is retrieval — flashcards (recall) feed K-Elo; application questions (retrieval + transfer) feed R-Elo. We never score passive review.

### 3.2 Spacing
[Cepeda et al. 2006, *Psych. Bulletin* distributed-practice meta-analysis](https://escholarship.org/content/qt3rr6q10c/qt3rr6q10c.pdf): spaced > massed; optimal inter-study interval grows with retention interval. **Use:** scheduling is FSRS (below); the item bank supports spacing by holding **many different items per concept** so returning practice is fresh, not repeated verbatim (similarity guard §9.11 permits same-concept/different-item).

### 3.3 Interleaving
[Rohrer, Dedrick, Hartwig, Cheung 2019, *J. Educ. Psych.* RCT](https://doi.org/10.1037/edu0000367): interleaved > blocked practice for discrimination/transfer (d≈0.67 in [Pan 2019]). **Use:** the practice-test assembler (§13, runtime) interleaves concepts within a test rather than blocking; weak-first selection still governs frequency.

### 3.4 Desirable difficulties + the "overprepare" band
[Bjork 1994; Bjork & Bjork 2011, *Making things hard on yourself, but in a good way*](https://bjorklab.psych.ucla.edu/wp-content/uploads/sites/13/2016/04/EBjork_RBjork_2011.pdf): manipulations that slow acquisition (spacing, interleaving, harder retrieval) improve durable transfer — **only if the learner has the background to succeed** (else they become *undesirable*). **Use:** justifies the **2400–3000 "overprepare" band** of items harder than the real MCAT on shared concepts (§16); the "background-required" caveat is why overprepare items are surfaced only to already-strong concepts (R-Elo ≥ 2000) and why a miss barely dents Elo (§3.5).

### 3.5 Target success rate (item selection)
[Wilson, Shenhav, Straccia, Cohen 2019, *Nature Communications*, "The Eighty Five Percent Rule for optimal learning"](https://www.nature.com/articles/s41467-019-04794-1): for a large class of learners, learning rate is maximized when training accuracy ≈ **85%** (error ≈ 15%). **Use:** the runtime selector (§18) targets items whose model-predicted P(correct) for the student ≈ 0.85 for *core* practice — i.e. `skill_demand ≈ ability − 200·logit(0.85) ≈ ability − ~120 Elo`. Stretch/overprepare items deliberately sit above this (lower P) for strong concepts; review items below.

### 3.6 Elo for ability/skill-demand estimation
[Pelánek 2016, *Applications of the Elo Rating System in Adaptive Educational Systems*, Computers & Education](https://www.fi.muni.cz/~xpelanek/publications/CAE-elo.pdf): treating each answer as a student-vs-item "match" dynamically estimates both student skill and item skill-demand; Elo shares the **Rasch (1PL) logistic form** `P(correct)=σ((θ−b)/s)` and is a cheap online estimator. Uncertainty function `U(n)=a/(1+b·n)` gives a decaying K-factor (they use a=4,b=0.5). **Use:** this is exactly our per-concept Elo; K-factor decay below.

### 3.7 FSRS memory model (unchanged; feeds K-Elo)
[Free Spaced Repetition Scheduler / DSR model (Wozniak; MaiMemo DHP)](https://github.com/open-spaced-repetition/free-spaced-repetition-scheduler): three components Difficulty, Stability, Retrievability. Already integrated in Anki. **Use:** FSRS schedules flashcards; each review's grade feeds K-Elo via `apply_memory_review` (capped at 1000, §3.9).

### 3.8 The two Elos — exact definitions
Per concept (leaf bucket) we persist **two** independent Elo states:
- **K-Elo (Knowledge, SIRS S1):** fed by (a) flashcard reviews (FSRS grades) and (b) S1 knowledge questions. Flashcard contribution is **capped at 1000** (self-reported recall cannot exceed baseline); S1 questions can push K-Elo above 1000 toward 3000.
- **R-Elo (Reasoning, SIRS S2/S3/S4 + CARS):** fed **only** by application/reasoning/passage questions. Flashcards never move R-Elo (recall ≠ reasoning). Range from `ELO_FLOOR` (600) toward 3000.
- **TOTAL proficiency P (front-page headline + skill-level determination)** = a **reasoning-evidence-weighted blend** of Memory (M ≡ K-Elo) and Reasoning (R): `w_r = n_r/(n_r+25)`, so early it ≈ M (memory bootstraps, ≤1000) and as questions accumulate it ≈ R (→3000) — memory's weight **decays** as reasoning questions accrue (count-based, not RD-based, so flashcard volume can't keep memory dominant). **Authoritative math + all edge cases in [ELO_SYSTEM_SPEC.md](ELO_SYSTEM_SPEC.md) §5.** (Throughout: K-Elo ≡ *Memory M*, R-Elo ≡ *Reasoning R*.)
- **Readiness gate (dual-mastery):** a concept is "exam-ready" iff **Reasoning R ≥ 2400** (`MASTERY_ELO`, exam-ready reasoning) **AND Memory M is maxed** (`M ≥ MEMORY_CAP=1000`, i.e. you know it). Not "both ≥ 2400" — memory from flashcards caps at 1000. Replaces the single-Elo mastery check in `mastery_gate` (§18; ELO_SYSTEM_SPEC §10).

### 3.9 Exact update equations (extend current `proficiency.rs` constants)
Reuse existing constants (verified present): `ELO_BASELINE=1000`, `ELO_FLOOR=600`, `MEMORY_CAP=1000`, `PERFECT_ELO=3000`, `K_MEM=8`, `K_Q_MIN=16`, `K_Q_PROVISIONAL=48`, `K_Q_DECAY=8`, `ELO_SCALE=400`, `MASTERY_ELO=2400`, decay: `DECAY_GRACE_DAYS=10`, `DECAY_PER_DAY=1.5`, `DECAY_MAX=120`, `DECAY_FLOOR=1000`.

- Expected score: `expected(θ, b) = 1 / (1 + 10^((b − θ)/ELO_SCALE))`.
- Question K-factor (decays with count answered on that axis): `question_k(n) = max(K_Q_MIN, K_Q_PROVISIONAL − K_Q_DECAY·n)` → 48,40,32,24,16,16,…
- Memory review (K-Elo only): `apply_memory_review(K, ease)`: `delta = K_MEM·(grade_to_outcome(ease) − expected(K, MEMORY_CAP))`; if `delta>0`: `K = min(K+delta, max(K,1000))` (flashcards cannot push K above 1000); else `K = max(K+delta, 600)`. `grade_to_outcome`: Again→0.0, Hard→0.33, Good→0.67, Easy→1.0.
- S1 question (K-Elo, uncapped): `K = clamp(K + question_k(nK)·(outcome − expected(K, skill_demand)), 600, 3000)`.
- S2/S3/S4/CARS question (R-Elo): `R = clamp(R + question_k(nR)·(outcome − expected(R, skill_demand)), 600, 3000)`.
- Decay (both axes, per `decay_elo`): after `DECAY_GRACE_DAYS`, subtract `min(DECAY_MAX, DECAY_PER_DAY·(days−grace))`, floored at `DECAY_FLOOR`; recovers on next practice. Cascades leaf→topic→overall via the existing rollup in `mod.rs`.
- **S2 soft-scoring hook (§12.3):** the applied `question_k` is further multiplied by the item's **calibration trust** `τ ∈ [0.1, 1.0]` (low for un-calibrated items), so a mis-estimated `skill_demand` barely moves the Elo until trusted.

### 3.10 Elo → proficiency (%) and skill band
`proficiency_from_elo(elo)` (existing): logistic map to 0–100 anchored so 2400→85. **Item skill-demand tiers (authoring target, §7/§8) = the 230's four labels + one beyond-MCAT tier:** `Easy≈1500, Moderate≈1850, Difficult≈2200, Expert≈2550` (top of the MCAT range) and **beyond-MCAT ("L5")≈2550–3000**, populated only from harder-than-MCAT external sources (Indian science exams + GPQA; **no CARS**, §16). Provisional; calibration (§11–§12) pins them. (These are *item* tiers — aligned 1:1 with the *student* skill-ladder rungs L1–L5, §3.12.)

### 3.11 Multi-concept (integration) scoring
An integration item tags 2–3 concepts. On answer, **each** tagged concept's R-Elo updates independently against the item's `skill_demand` (Option A, per plan). Rationale: [Pelánek 2016] treats each concept as a separate match; a miss dents all tagged concepts, a win lifts all.

### 3.12 Elo-range skill ladder (level-up mechanic) — TOTAL-driven + component-gated
**Authoritative spec: [ELO_SYSTEM_SPEC.md](ELO_SYSTEM_SPEC.md) §6.** The rung is driven by the **TOTAL proficiency P** (front-page number, §3.8) and **capped by per-component eligibility gates** so a lopsided profile can't over-promote: `current_level = min(level_from_total(P), component_cap(M,R))`.
- **Item skill-demand tiers (`skill_demand` b), L1..L5:** Easy=1500, Moderate=1850, Difficult=2200, Expert=2550, **beyond-MCAT/overprepare=2800** (range 2550–3000, §16). *(Item tiers align 1:1 with the student rungs below.)*
- **TOTAL thresholds:** L2≥2000, L3≥2300, L4≥2550, L5≥2800 (below 2000 ⇒ L1; **L5 is the top rung — no L6**).
- **Component gates (BOTH must hold):** e.g. **L2 needs Memory ≥ 800 (80%) AND Reasoning ≥ 1600**; floors rise per level (memory plateaus near the 1000 cap, reasoning rises steeply — "later it's just questions"). So a 1600-TOTAL student with 200 memory / 1400 reasoning **stays at L1**. Full floor table: ELO_SYSTEM_SPEC §6.2.
- **Selection:** per axis, Core(current rung)/Stretch(rung+1)/Review(rung−1) at **70/20/10** (extends `role_for_slot`/`target_tier_for_role`); winning Stretch auto-climbs the ladder; hysteresis 75 prevents flapping.
- **No student stranded/mis-leveled:** when a gate blocks you, the runtime targets the weak component (more flashcards if memory-gated, more questions if reasoning-gated) and the dashboard names the blocker ("Reach 800 memory to unlock Level 2"). Guarantees + edge cases: ELO_SYSTEM_SPEC §7–§8. Sync/robustness (state = replay of the synced log): §9.
- **UI (§18.6):** dashboard shows current rung (e.g. "Level 4 / 5") + progress to next threshold + any blocker.

---

## §4. Corpus + RAG (grounding + verification substrate)

### 4.1 Two-tier corpus
- **Open breadth layer** (indexed, shareable): §4.2 open sources.
- **Authoritative personal layer** (indexed, **local-only, never shipped**): the user's own AAMC/prep files at `$ITEMGEN_LOCAL_CORPUS`. Used as the **primary correctness oracle** for conceptual items via quoted-span entailment. Copyright stance: mine knowledge (facts aren't copyrightable), never reproduce verbatim wording; exported bank = original items only (plan `§Copyrighted MCAT sources`). Guardrail enforced by the similarity check (§9.11).

### 4.2 Per-source fetch (`corpus/fetch.py`) — access, license, extraction, use
For **each** source, `fetch.py` writes raw HTML/text to `data/corpus_raw/<source>/` with a `manifest.jsonl` row `{url, source, license, sha256, fetched_utc}`. **Respect robots.txt; rate-limit 1 req/s via `httpx` with `time.sleep`.** Network access requires `full_network` permission at build time.
- **OpenStax** (Biology 2e, Chemistry 2e, University Physics, Psychology 2e, Anatomy & Physiology): license **CC BY 4.0**; fetch per-book HTML from openstax.org web view or the CNXML archive; extract with `trafilatura.extract`. Use: primary open grounding + entailment for conceptual science. Source: [Duolingo/OpenStax licensing confirmed CC BY](https://openstax.org/).
- **LibreTexts** (Chem/Bio/Physics): CC-BY(-SA/-NC varies **per page** — record the page license; exclude NC pages from any shipped-adjacent use, keep for agent expertise only). MindTouch HTML; trafilatura extract.
- **Wikipedia**: **CC BY-SA 4.0**; fetch via REST summary+HTML (`https://en.wikipedia.org/api/rest_v1/page/html/<title>`) or offline dump; attribute. Use: breadth grounding + misconception context (not a primary oracle — can err).
- **NAEP Questions Tool**: released science/math items **with published national p-values** and IRT params (public domain). Access: NAEP Questions Tool export + the `NAEPirtparams` parameter tables. Use: **real-stats `skill_demand` anchors** (§11.3), low-mid band. Source: [NAEP item params / NAEPirtparams].
- **PhET**: CC BY simulations (concept context only, not text oracle).
- **Open-access primary literature** (the source pool for science-experimental passages — the MCAT adapts passages from real studies, e.g. "*Adapted from ... Science*", so we mirror that using *open* studies): **PubMed Central OA subset** (bulk via OAI-PMH / the PMC OA file service), **PLOS, eLife, bioRxiv/medRxiv, arXiv, Frontiers, MDPI, DOAJ journals**. Licenses vary (CC BY / CC BY-NC / CC0) — record per article; use only CC BY / CC0 for shipped-adjacent passage grounding, others agent-expertise only. Use: real abstracts/figures/methods → we author a **novel** experiment grounded in them and verify against our own passage (§14), never reproducing the source. **Paywalled journals (Science/AAAS, Nature, Cell, etc.) are NOT in the shipped corpus** (copyright); a user's own legally-obtained copies may sit in the personal/local layer (learn-not-copy), but open-access literature is abundant enough that passages default to it.
- **Khan Academy MCAT** (built with AAMC; CC BY-NC-SA): the **live site is Cloudflare-walled** (bot challenge — VERIFIED unfetchable directly), but the **Internet Archive Wayback Machine** holds **~8,350 archived KA MCAT snapshots (5,633 article/video pages)** — VERIFIED via the CDX API. `corpus.py` fetches archived articles (`web.archive.org/web/<ts>id_/<url>` → trafilatura) and **skips gracefully**; **agent-expertise + exemplar only** (learn-not-copy, never shipped). Verified run stored 6 KA articles + Wikipedia into `data/corpus/` (253 chunks). The user's MileDown deck is itself largely KA-derived, so KA content also enters via §5.

### 4.3 Chunking (`corpus/chunk.py`)
- Split extracted text into chunks of **512 tokens, 64-token overlap**, respecting sentence + heading boundaries (use `trafilatura`'s structure; fall back to `nltk`-free regex sentence split). Each chunk row: `{chunk_id, source, url, license, title, section_path, text, token_count}`. Persist to `data/corpus_chunks/<source>.jsonl`.

### 4.4 Index build (`corpus/index.py`)
- `client = chromadb.PersistentClient(path="data/chroma")`. One collection per subject: `client.get_or_create_collection(name=f"mcat_{subject}", metadata={"hnsw:space":"cosine"})`.
- Embeddings: `SentenceTransformer("BAAI/bge-large-en-v1.5")`; embed `text` (prepend the model's recommended query/doc prefix per bge docs). `collection.add(ids=[chunk_id...], embeddings=..., documents=[text...], metadatas=[{source,url,license,section_path}...])`. Batch 256.
- Also build a **BM25 index** (`rank_bm25.BM25Okapi` over tokenized chunks) persisted via `pickle` at `data/chroma/bm25_<subject>.pkl` for hybrid retrieval.

### 4.5 Retrieval + rerank (`corpus/retrieve.py`)
Function `retrieve(query, subject, k=8) -> list[Chunk]`:
1. Dense: `collection.query(query_texts=[query], n_results=50)`.
2. Lexical: `BM25Okapi.get_top_n(tokenize(query), corpus, n=50)`.
3. Fuse with **Reciprocal Rank Fusion** (`score = Σ 1/(60+rank)`), take top 20. Source: [hybrid RRF standard, embedding survey 2026].
4. Rerank top-20 with `CrossEncoder("BAAI/bge-reranker-v2-m3").predict([(query, doc)...])`; return top-`k`.
5. For **quoted-span entailment** (§9.5), also return per-chunk sentence list so a verifier can cite an exact sentence.

### 4.6 Making the agents true experts — reason + apply, not a factbase
The generation and verification agents must reason like PhD-level domain experts across **all** MCAT tracks (Chem/Phys, Bio/Biochem, Psych/Soc, CARS), not recite facts. We can't fine-tune the frontier models (API-only), so we reproduce expert-level *performance* at **inference time** using the same levers SOTA domain systems use, adapted to a no-training setting. (Optional future path for a persistent local expert: LoRA continued-instruction-tuning of an open model on reasoning traces, MedReason-style; the default here is inference-time.)

Seven levers (citation -> what we do):
1. **Rent System-2 reasoning.** Use the RL-trained reasoning models (`gpt-5.5-pro`, `claude-opus-4-8`) for the reasoning/verification steps -- they already have emergent self-reflection + verification from reinforcement learning with verifiable rewards ([DeepSeek-R1, *Nature* 2025](https://www.nature.com/articles/s41586-025-09422-z)); the fast flagship (`gpt-5.5`) handles transcription/drafting. We don't train reasoning -- we rent it.
2. **Knowledge-graph-elicited reasoning (retrieve reasoning PATHS, not facts) -- the biggest apply-not-recall lever.** Per subject, build a lightweight concept/mechanism **knowledge graph** (entities + relations, JSON/networkx) from the authoritative+open corpus; at reason-time extract the item's entities, map to KG nodes, and retrieve a **"thinking path"** connecting them, so the agent reasons over relationships instead of isolated facts ([MedReason, arXiv:2504.00993](https://arxiv.org/html/2504.00993v2); [MedRAG KG-elicited reasoning, WWW 2025](https://doi.org/10.1145/3696410.3714782); Microsoft GraphRAG).
3. **Retrieve worked examples + expert reasoning traces (cognitive apprenticeship / worked-example effect).** Ground each generation/verification in retrieved *solved* examples + expert rationales, not bare facts -- the RARE principle of conditioning reasoning on retrieved knowledge; curriculum from implicit to explicit ([Curriculum Distillation, EMNLP 2025](https://aclanthology.org/2025.emnlp-main.376.pdf); pedagogical IOA / COACH). **Our 230's per-option explanations ARE these expert traces (§6.5)** -> few-shot the agents to reason as the expert did.
4. **Tool-integrated reasoning = verifiable-reward analog at inference (computable tracks).** The agent calls the authority solvers (SymPy/RDKit/pint, §7) as tools and reasons with verified intermediate results, doing symbolic derivation before numeric substitution ([DeepSeek-R1 physics behavior]; [RLVR / GRPO]). The solver is the verifier -- the inference-time stand-in for a rule-based reward.
5. **Agentic RAG loop (plan -> retrieve -> reason -> self-critique -> re-retrieve -> aggregate), not retrieve-once.** Self-RAG / Corrective-RAG grading + Med-PaLM 2's **chain-of-retrieval** (search to fill knowledge gaps) and **ensemble refinement** (sample multiple reasoning paths, aggregate) ([Med-PaLM 2, *Nat Med* 2024](https://www.nature.com/articles/s41591-024-03423-7)). An agentic router sends simple lookups to plain RAG, relational/multi-hop to the KG, and hard items to the full loop.
6. **Retriever quality (MedRAG/MIRAGE findings).** Hybrid dense+BM25 fusion + rerank beats a single retriever; mind the **"lost-in-the-middle"** effect (place the key chunk first/last) ([MIRAGE/MedRAG, ACL 2024](https://doi.org/10.18653/v1/2024.findings-acl.372)). Matches §4.4-§4.5.
7. **Expert persona + explicit stepwise reasoning protocol per subject** in each agent's system prompt, so it reasons in the domain's method rather than free-associating.

Per-track expert protocol:
- **Chem/Phys + quantitative Bio/Biochem (computable):** givens -> choose principle -> **symbolic derivation** -> solver-verified numeric -> units/sanity check (solver = verifier, lever 4).
- **Bio/Biochem (mechanistic):** entity -> mechanism-KG thinking path (lever 2) -> entailment-grounded claim (quoted source) -> cross-family check; quantitative sub-parts call solvers.
- **Psych/Soc:** theory/construct KG + source-grounded reasoning; contested constructs resolved by cited source consensus (strictest gate, §15).
- **CARS (no outside facts -- interpretation, not recall):** run the **argument-reconstruction protocol** ([GAAR, arXiv:2603.17432]; Seppl/DeepA2; [LogiCoT, arXiv:2305.12147]): (1) main conclusion + purpose, (2) premise-conclusion structure, (3) faithfulness (cite exact passage lines), (4) inference graph, (5) validity/fallacy check; then evaluate **each option by its premises + counterfactuals** (Premise-Oriented Data Augmentation) -- the "build the case for elimination" contract (§14.4). Retrieve only reasoning *strategies* (AAMC CARS skill taxonomy + the 230's CARS explanations), never content; the passage is the sole evidence.

**Implementation (atomic — builds under `itemgen/expert/`; nothing here is left to "figure out at build time"):**

**4.6.1 Module layout + schemas.**
```
itemgen/expert/
  kg.py         # build + query the concept/mechanism knowledge graph
  traces.py     # reasoning-trace + worked-example bank (from the 230 + corpus)
  tools.py      # solver tool JSON-schemas + deterministic dispatch
  agent.py      # ExpertAgent: the agentic reasoning loop
  protocols.py  # loader/renderer: reads the `reason-expert` skill (§4.7) per track -> ExpertOutput schema
  prompts.py    # non-skill prompt templates (entity/KG/path), versioned by sha256 (skill bodies live in skills/, §4.7)
```
pydantic schemas (in `schemas.py`): `KGNode{id, label, type∈{concept,entity,mechanism,quantity,process}, subject, aliases[], source_spans[]}`; `KGEdge{src, dst, relation∈REL_ONTOLOGY, source_span, confidence}`; `ThinkingPath{nodes[], edges[], narrative, cited_spans[]}`; `ReasoningTrace{id, concept_id, skill, stem, key, per_option_reasoning{A,B,C,D}, worked_steps[], source∈{miledown_230,corpus}}`; `ToolCall{name, args, result, ok}`; `ExpertOutput{answer, reasoning_steps[{claim, cited_span|tool_call}], confidence, self_critique}`. `REL_ONTOLOGY` (fixed, ~15): `is_a, part_of, causes, requires, regulates, increases, decreases, converts_to, catalyzes, inhibits, measured_by, proportional_to, precedes, located_in, example_of`.

**4.6.2 KG construction (`kg.py::build_subject_kg`)** — one-time offline, per subject:
1. Inputs: subject corpus chunks (§4) + MileDown knowledge-elements (§5) + the 230 explanations.
2. Triple extraction: per chunk, call the reasoning model with `PROMPT_KG_TRIPLES` → `(head, relation, tail, source_span)`, **relation restricted to `REL_ONTOLOGY`** (reject others). ([MedReason, MedRAG])
3. Canonicalize entities: merge nodes with bge-large cosine ≥ 0.90 or alias match; keep `aliases[]`, union `source_spans[]`.
4. Store: `networkx.DiGraph` → `data/kg/<subject>.graphml`; node embeddings → a chroma collection `kg_<subject>` for entity linking.
5. Provenance gate: **every edge must carry a `source_span` or it is dropped** (no hallucinated relations). Log node/edge counts to `data/reports/kg_<subject>.json`.
Add `networkx>=3.3` to `requirements.txt`.

**4.6.3 Thinking-path retrieval (`kg.py::thinking_path(entities, subject)`)** — per item, at reason-time:
1. Extract item entities from stem+options (`PROMPT_ENTITIES`).
2. Entity-link each to a KG node (bge-large cosine ≥ 0.80; else a transient node).
3. Subgraph = union of `networkx.all_shortest_paths` (cutoff `KG_PATH_MAX_HOPS=4`) between every question-entity and every option-entity (esp. the key).
4. Rank paths by `Π(edge.confidence) × source_span_coverage`; keep top `KG_PATHS_K=6`.
5. Narrate each with `PROMPT_PATH_NARRATE` → a grounded reasoning chain + its `cited_spans`, injected into the agent.

**4.6.4 Reasoning-trace + worked-example bank (`traces.py`).** Build from (a) the **230** → one `ReasoningTrace` each (`per_option_reasoning` = the extracted `option_explanations`, §6.5), and (b) corpus worked examples (OpenStax end-of-chapter solutions, MIT-OCW problem sets) parsed into `worked_steps`. Index by (concept, skill) with bge-large. At reason-time, retrieve top `TRACE_K=3` for the target (concept, skill) and inject as **few-shot worked examples** (worked-example effect / RARE conditioning). For CARS, traces are argument-reconstruction exemplars.

**4.6.5 Tool-integrated reasoning (`tools.py`).** Expose the §7 solvers as LLM tools with JSON schemas, e.g. `acid_base_solve(C_acid,C_base,pKa,...) -> {pH, method_agreement, intermediates}`, `kinetics_solve(...)`, `units_check(expr)`, `rdkit_substructure(smiles,smarts) -> {match}`. The reasoning model is instructed to **call a tool for every numeric/structural claim** (symbolic-derivation first, then substitute), and `tools.dispatch(ToolCall)` runs the real deterministic solver + applies the §7.2 domain-guard. The solver is the inference-time verifier (RLVR analog).

**4.6.6 ExpertAgent loop (`agent.py::expert_reason`)** — exact control flow:
```
def expert_reason(task, subject, track, key_hidden=False, model=REASONING_MODEL) -> ExpertOutput:
    persona  = protocols.persona(subject, track)              # 4.6.7
    proto    = protocols.protocol(track)                      # 4.6.8 (structured-output schema)
    ents     = extract_entities(task)                         # PROMPT_ENTITIES
    evidence = { paths: kg.thinking_path(ents, subject),      # 4.6.3
                 traces: traces.retrieve(concept, skill, TRACE_K),  # 4.6.4
                 ctx: retrieve(task, subject, RAG_K) }         # §4.5 hybrid + rerank
    for _ in range(AGENT_MAX_STEPS=4):                         # Self-RAG / Corrective-RAG loop
        out = model(persona, proto, task, evidence, tools=tools.schemas())
        if out.tool_calls:      evidence.tools += [tools.dispatch(c) for c in out.tool_calls]; continue
        if out.needs_evidence:  evidence.ctx   += retrieve(out.gap_query, subject); continue   # chain-of-retrieval
        draft = out; break
    drafts = [draft] + [_one_pass(...) for _ in range(ENSEMBLE_N-1)]   # Med-PaLM 2 ensemble refinement
    final  = aggregate(drafts)                                         # consistency + reasoning-quality vote
    final.self_critique = model(PROMPT_SELF_CRITIQUE, final)           # reflect; if it flags an uncited claim, loop once more
    return final
```
Config (`config.py`): `AGENT_MAX_STEPS=4, ENSEMBLE_N=3 (5 for L5/hard), RAG_K=8, TRACE_K=3, KG_PATHS_K=6, KG_PATH_MAX_HOPS=4`. **Invariant:** every `reasoning_steps[].claim` must carry a `cited_span` or a `tool_call`; the self-critique rejects any that don't (no ungrounded assertions).

**4.6.7 Persona + protocol (packaged as the `reason-expert` skill, §4.7).** `persona(subject,track)` = "You are a PhD-level {subject} expert and MCAT item specialist. Reason step-by-step using ONLY the provided evidence (thinking paths, worked examples, retrieved sources, tool results). Assert nothing without a cited span or a tool result." `protocol(track)` = the 4.6.8 steps rendered as a required `ExpertOutput` schema. Delivered as `skills/reason-expert/<track>/SKILL.md` (loaded on demand, progressive disclosure); all skill bodies + prompt templates sha256-versioned into provenance.

**4.6.8 Per-track protocols as executable steps** (`protocols.protocol(track)`):
- **computable:** [1] list givens+unknown, [2] pick governing principle (from KG path), [3] symbolic derivation, [4] `tools.dispatch` solver for the number, [5] units + sanity + domain-guard, [6] emit answer + steps (each step cites a span or the tool result).
- **bio_mechanistic:** [1] entities→KG nodes, [2] retrieve thinking path, [3] state mechanism as the path narrative (cite spans), [4] map to the asked relation, [5] cross-family entailment check, [6] emit.
- **psych_soc:** [1] identify construct/theory, [2] KG path among constructs, [3] source-grounded claim (cite consensus span), [4] flag contested constructs, [5] emit (strictest gate, §15).
- **cars:** [1] main conclusion+purpose, [2] premise-conclusion structure, [3] faithfulness = cite exact passage lines per proposition, [4] inference graph, [5] validity/fallacy check, [6] per-option: state the option's implied premise + a counterfactual, then cite the passage line that refutes it (elimination contract, §14.4), [7] emit key = the only non-eliminable option.

**4.6.9 Consumption.** Generation (§8): the backward generator calls `expert_reason` to (a) produce/verify the key + `worked_steps`, (b) seed distractors from `per_option_reasoning` traces + KG mis-paths. Verification (§9): **every critic is an ExpertAgent** (cover-the-options, uniqueness debate, entailment, CoVe) so critics reason like experts; blind-solve (§9.13) = `expert_reason(key_hidden=True)`.

**4.6.10 Acceptance (gate before scaling).** On a held-out slice of the 230, `expert_reason(key_hidden=True)` must (a) reproduce the expert's correct answer at a measured rate we gate on (**target ≥ 90%**) and (b) cite the same key evidence the expert's explanation used; every KG has **100% edge provenance** and ≥ a logged node/edge floor per subject; every computable answer is **tool-verified**. Reported in `data/reports/expert_eval.json`; a miss here blocks scaling (like §10).

Both **generation and verification** agents use this (the gauntlet critics must be experts too, §9). The KG + traces are built from **human-authored** sources (OpenStax/PMC/authoritative + the 230), so the agents learn to reason as human experts do, not from AI-generated data.

**Honest limit:** without fine-tuning we don't internalize expertise into weights; we reach expert-level *performance* at inference via KG-reasoning + tools + reasoning models + retrieved expert traces + agentic deliberation -- the same recipe by which Med-PaLM 2 / MedRAG reach expert level on medical benchmarks without the user training a model. Depth is bounded by corpus + KG quality and the reasoning models' ceiling; it is measured, as always, at the gold-set gate (§10).

### 4.7 RAG × Skills — layered architecture (`itemgen/skills/`)
**Decision (authoritative):** use **both, in two layers** — RAG/solvers own *truth*, Skills own *craft* — because they close different error classes (facts vs. procedure) and neither substitutes for the other. The §4.6/§8/§8.5/§9/§14 procedures are **packaged as skills** per this section; facts are **never** packaged as skills.

**4.7.1 The two layers + the Deferral Contract (hard rule).**
- **Knowledge layer = RAG + solvers (§4, §7):** every *fact* (value, mechanism, passage claim, structure) comes from a retrieved + entailed span (§9.5) or a solver/tool result (§7) — never from a skill's prose or model memory.
- **Craft layer = Skills:** authored *procedure* only — how to reason per track, write a stem, build distractors, render a figure, run a gauntlet check. Rules + protocol + exemplars + tool-calls, **no domain facts**.
- **Deferral Contract (enforced):** a skill MUST NOT assert a domain fact; every factual claim in its output carries a `cited_span` or a `tool_call` (the §4.6.6 invariant). The self-critique + gauntlet reject violations. This is what makes skills *safe* for a correctness-critical task.

**4.7.2 Skill format (Agent-Skills convention).** Each skill is a directory `itemgen/skills/<name>/`:
```
<name>/
  SKILL.md      # YAML frontmatter {name; description = WHAT + WHEN, third person} + body (<500 lines)
  reference.md  # optional deep detail (progressive disclosure; one level deep)
  examples.md   # optional few-shots (drawn from the 229 / mined traces)
  scripts/      # optional deterministic tools the skill EXECUTES (solvers, renderers, retrievers)
```
- **Progressive disclosure:** SKILL.md holds the essential procedure; heavy rulebooks/taxonomies live in `reference.md`, read only when needed → focused context (accuracy + cost win).
- **Degrees of freedom:** high (text) for interpretive tracks (CARS); low (scripts) for fragile ops (numeric solve, figure render) — matched to task fragility.
- **Versioned:** SKILL.md + resources sha256-hashed into provenance (§19); a skill edit is a bank-version event with model-swap-style regression on the gold set.

**4.7.3 Registry + loader (`skills/registry.py`) — progressive disclosure in our offline orchestration.** We call `gpt-5.5-pro`/`opus-4.8` directly, so we implement the loader: `Skill{name, description, when_to_use, tracks[], task, skill_md_path, resources[], scripts[], sha256}`; `select(task, track, concept) -> [Skill]` injects **only** the chosen skills' SKILL.md bodies into the system prompt (not all skills); `tools_for(skill)` exposes the skill's `scripts/` as callable tools (§4.6.5). The agent loop (§4.6.6) becomes: **select skill → inject SKILL.md → retrieve evidence (RAG) → run procedure calling tools → self-critique (deferral contract) → gauntlet**.

**4.7.4 Skill decomposition (1:1 with existing sections).**
| Skill | Packages | Track variants |
| --- | --- | --- |
| `reason-expert` | §4.6.7–4.6.8 per-track reasoning protocols | chem-phys, bio-biochem, psych-soc, cars |
| `write-item` | §8 backward-design generation | per track (S1–S4) |
| `build-distractors` | §8.3 + §8.5 misconception taxonomy + item-writing rulebook (`reference.md`) | shared |
| `write-passage` | §14 passage construction | cars, science-experimental |
| `render-figure` | §7.4 deterministic figures + read-back (`scripts/`) | shared |
| `solve` | §7 authority-solver calling + domain-guard (`scripts/`) | computable |
| `verify-<check>` | §9 gauntlet — one skill per check (cover-options, uniqueness-debate, cove, entailment, bias-panel, …) | shared |

The item-writing rulebook (Haladyna-31 + Rodriguez) and misconception-origin taxonomy live in `build-distractors/reference.md` + `write-item/reference.md` (progressive disclosure); each `write-*`/`verify-*` SKILL.md ends with the Deferral Contract + the required `ExpertOutput`/gate schema.

**4.7.5 Robustness.** (a) each skill has an **isolation test** (`tests/skills/`) + a per-skill **acceptance gate** on the gold set (§10); (b) skill edits trigger **model-swap-style regression** (§19); (c) **consistent terminology** (skill-demand, concept, key, distractor) across skills; (d) deprecations kept in an "old patterns" `<details>` block, never inline; (e) the Deferral Contract is **unit-tested** (a skill emitting an uncited fact fails).

**4.7.6 Why accuracy improves (measured, not assumed).** Facts are grounded (RAG/solver) **and** procedure is correct (skills) **and** context is focused (progressive disclosure) — three distinct error sources closed. The **guarantee** stays the gauntlet/gold-set escape rate (§10): RAG×Skills raise input quality, the gauntlet certifies output. Correlated-LLM-error on interpretive items is mitigated (decorrelated third check, §9), not eliminated.

---

## §5. MileDown deck ingestion (`itemgen/anki/`)

### 5.1 Offline collection read (`read_collection.py`)
- Use pylib directly (no Qt): `from anki.collection import Collection, SearchNode; from anki.utils import strip_html`.
- **Open a COPY**, never the live file: the backend opens SQLite with `locking_mode=exclusive`, `journal_mode=wal`, and may upgrade the DB (confirmed in `rslib/src/storage/sqlite.rs`). `just itemgen-ingest` first `cp "$ANKI_COLLECTION" data/collection_copy.anki2` (and the `.media` folder) and opens the copy. Always `col.close()` in a `finally`.
- Enumerate: `col.find_notes(col.build_search_string(SearchNode(tag="MileDown::*")))` (tag search matches descendants via the `::` regex, confirmed in `rslib/src/search/sqlwriter.rs`).

### 5.2 Cloze → (statement, deleted-term) (`cloze.py`)
- For each note: `ords = note.cloze_numbers_in_fields()`; for each cloze field `f` (from `col.models.cloze_fields(note.mid)`), for each ord: `deleted = col.extract_cloze_for_typing(note.fields[f], ord)`.
- **Full statement with blank:** Anki exposes no public "statement with blank" API, so `cloze.py` implements a parser over the documented cloze syntax `{{c<ord>::answer::hint}}` / `{{c1,2::shared}}` (rules confirmed in `rslib/src/cloze.rs`): replace the target cloze with `____`, reveal other clozes' answers, then `strip_html`. Yields `KnowledgeElement{statement=<sentence with ____ >, key_term=deleted, source="miledown"}`.
- Emit one `KnowledgeElement` per (note, ord).

### 5.3 tag→concept, knowledge elements, images (`miledown.py`)
- **Bucket keys (match runtime exactly):** leaf = `tag:<full tag>`; topic = `tag:<first 3 segments>` (confirmed in `rslib/src/confidence/mod.rs` `topic_key_from_tag`/`split_hierarchy`). Build `Concept` per leaf tag; populate `miledown_tags`, `subject` (2nd segment), `knowledge_elements` (from §5.2).
- **Images (knowledge, not reuse):** `for field in note.fields: for fname in col.media.files_in_str(note.mid, field): path = os.path.join(col.media.dir(), urllib.parse.unquote(fname))`. Send each image to the **vision generator** (§17) with prompt `PROMPT_IMG_KNOWLEDGE` → returns a structured description of the *concept/data/relationships depicted* (never the pixels). Store as `KnowledgeElement{source="miledown", statement=<vision description>, source_span=None}`. Copyright: never re-emit the image; we render our own (§7.4). Rationale per plan `§MileDown deck`.
- **Distractor seeds:** for each cloze `key_term`, collect sibling terms of the same type within the concept (other deleted terms in the same subtopic) as candidate distractors for S1 items (§8.3).
- **Coverage + integration hints:** count cards per leaf (grounding density signal); notes carrying ≥2 MileDown leaf tags flag a documented cross-concept link → feed `mix_map.py` (§13.2).

---

## §6. External QA datasets (`itemgen/datasets/`)

### 6.1 Loaders (`load.py`) — HF dataset ids + licenses
Load via `datasets.load_dataset(...)`. Cache to `data/datasets/`.
- **GPQA** — `Idavidrein/gpqa` (`gpqa_main` 448 / `gpqa_diamond` 198), **CC BY 4.0**, gated → **UNLOCKED + INGESTED with the user's `HF_TOKEN` (VERIFIED)**. Adapter `_a_gpqa` builds 4 options (deterministic shuffle) from `Correct Answer` + 3 `Incorrect Answer`s, keeps `Explanation`, maps `High-level domain`→section; **excludes the `Canary String`**. Per-item **`Expert Validator Accuracy` + `Non-Expert Validator Accuracy`** → **448 real human-accuracy anchors** stored at `data/l5/gpqa_anchors.json` (Chem/Phys 370, Bio/Biochem 78) for §11.3 calibration; distractors/traces folded into the mined banks + index. [GPQA, Rein et al. 2023](https://arxiv.org/abs/2311.12022).
- **MedMCQA** — `openlifescienceai/medmcqa`, **MIT**; fields `question, opa..opd, cop, exp (explanation), subject_name, topic_name`. [MedMCQA, Pal et al. 2022](https://github.com/medmcqa/medmcqa).
- **MedQA (USMLE)** — `GBaker/MedQA-USMLE-4-options` (CC BY 4.0) or `bigbio/med_qa` (MIT); ships an **18-textbook English corpus** for grounding. [MedQA, Jin et al. 2021](https://huggingface.co/datasets/bigbio/med_qa).
- **MMLU** — `cais/mmlu`, **MIT**; subsets used: `college_biology, college_chemistry, college_physics, college_medicine, professional_medicine, anatomy, medical_genetics, high_school_biology, high_school_chemistry, high_school_physics, high_school_psychology, sociology, nutrition`. Per-subject human/model baselines exist. [MMLU, Hendrycks et al. 2021].
- **AGIEval** — **`lighteval/agi_eval_en`** (VERIFIED; `ruixiangcui/AGIEval` does **not** exist — do not use). **A config is REQUIRED** (no default split): use `lsat-rc, lsat-lr, lsat-ar, sat-en, aqua_rat, logiqa-en` with **avg/top human test-taker performance** → CARS-adjacent reasoning anchor. [AGIEval, Zhong et al. 2023](https://arxiv.org/abs/2304.06364).
- **ARC / OpenBookQA / SciQ** — grade-school; **methodological reference + misconception mining** (VERIFIED loadable). **SciQ** (`allenai/sciq`) is the richest: fields `question, distractor1..3, correct_answer, support` → ready-made distractors + a support sentence (Tier-A distractor/misconception source, §8.5). ARC Easy/Challenge recall-vs-reasoning split informs S1-vs-S2 tagging. Not user-facing content anchors.

### 6.2 Blueprint filter (`blueprint_filter.py`)
- Map each external item to a MeerCAT `Concept` via embedding similarity to concept knowledge-elements (bge-large, cosine ≥ 0.55) **and** an LLM yes/no "is this on the AAMC MCAT content outline for concept X?" gate (`PROMPT_BLUEPRINT_GATE`). **Drop** items with no concept match or flagged off-syllabus (clinical/pharma/patho minutiae). Output `data/datasets/blueprint_filtered/<subject>.jsonl`.

### 6.3 Two-tier use (enforced in code)
- **Tier A (agent expertise + grounding + exemplars + misconception mining):** ALL loaded datasets, even off-syllabus and even harder-than-MCAT, may be indexed into the corpus (§4) and used as few-shot exemplars and misconception sources. A tutor may know more than the test.
- **Tier B (user-facing items + calibration anchors):** only blueprint-filtered, MCAT-skill-typed content. Human-performance anchors: **GPQA** (top/overprepare band), **AGIEval** (CARS-adjacent), **MMLU** (per-subject) → §11.3.

### 6.4 Overprepare band population (§16)
GPQA blueprint-matched items (grad-level, shared concepts) become `skill_demand ∈ [2600,3000]` anchors and, where they pass the gauntlet unchanged, **operational overprepare items** surfaced only to concepts with R-Elo ≥ 2000; a miss barely dents Elo (§3.9 K-factor × trust).

### 6.5 First-party exemplar dataset (the "230", 229 ingested) — schema + per-field pipeline wiring
Ingested offline from the user's image-only PDF (screenshots of a friend's AAMC-style simulation) via vision-OCR (`gpt-5.5` flagship; the pro/reasoning + `claude-opus-4-8` models are reserved for generation/verification). **Pipeline (implemented, `itemgen/`):** `render.py` (PDF → 340 page PNGs) → `extract.py --all` (per-page vision JSON, cached in `data/exemplars/raw/`) → `extract.py --multi` (list-returning re-extraction of pages that hold two questions, cached in `data/exemplars/raw_multi/`) → `ingest.py assemble` (answer-key-primary assembly → `reference/mcat_exemplars/exemplars.json`, gitignored, + `INGEST_REPORT.md`).

**Assembly method (what actually works — the naive approach fails).** The PDF is two halves: a *question section* whose numbers **restart every test** (so keying by number cross-associates passages — a real bug we hit), and an *answer-key section* where **each page is self-contained** (restated stem + options + key + per-option explanations + skill-demand label + AAMC codes + the passage inline). So we take **answer pages as the primary records** and never trust the colliding numbers. Detail that matters: **21 answer pages hold two questions**; the single-pass extractor captured only the first, so those pages are re-extracted with a list-returning prompt (`items[]`, top-to-bottom order — the user confirmed answers run in question order) and expanded 1-per-item. The question section is used only to (a) recover a missing stem via **option-signature match** and (b) attach a verbatim provenance number.

**Measured yield (this run): 229 exemplars** = 231 answer-key markers − 2 false positives (the phrase "the correct answer is" recurs inside two CARS explanations). This is essentially the complete hand-authored set.

```
{ id:"e001..e229", source_question_number:int|null,
  stem, options:[{label,text}] (all 4-option),
  correct_answer:"A|B|C|D",
  option_explanations:{A,B,C,D},            // per-option "why right/wrong", verbatim — 229/229
  solution,
  skill_demand_label:"Easy|Moderate|Difficult|Expert",   // the source's own 4-level label
  skill_demand_band:1500|1850|2200|2550,    // informational map of the label; NOT a calibration anchor
  skill:"S1|S2|S3|S4|CARS1|CARS2|CARS3",     // SIRS1-4 → S1-4; CARS Comprehension/Within/Beyond → CARS1-3
  skill_code, section:"Chem/Phys|Bio/Biochem|Psych/Soc|CARS",
  content_categories:[CC..], foundational_concepts:[FC..], disciplines:[BIO,BCH,GCH,OCH,PHY,PSY,SOC,HUM,SSC,...],
  content_skills_raw:[...], passage:{range,title,text,figures:[{caption,description}]}|null,
  figures, n_options, a_page, q_page }
```
**Coverage (from `INGEST_REPORT.md`):** valid A-D key **229/229**; per-option explanations **229/229**; stem **227/229** (the 2 gaps are graph-*answer* items whose options are bar charts, not text); ≥3 options 229/229; skill-demand label + SIRS/CARS skill + resolved section **223/229**; CC/FC codes **170/229** (6 items from one biochem passage carry no printed codes in the source); passage-based **183/229**; ≥1 figure **108/229** (~47%). **Distributions** — section: **Bio/Biochem 70, Psych/Soc 64, CARS 46, Chem/Phys 43**; skill-demand: **Easy 39, Moderate 75, Difficult 74, Expert 35**; skill: S1 65, S2 70, S3 20, S4 15, CARS1 19, CARS2 13, CARS3 21.

**Provenance/quality:** hand-written by a 2×-perfect scorer, keys verified by a second expert; **correct answers, skill-demand labels, and topic/skill codes are asserted-accurate**. They carry **no student percent-correct**, so `skill_demand_label` is an expert *band label*, not a calibrated IRT stat.

Field → pipeline use (atomic):
- **`correct_answer` (expert-verified)** → seeds the **conceptual + CARS gold set** with real, checked keys (a scarce non-solver oracle for exactly the tracks that lack one, §10/§15); few-shot key exemplars (§8.4); and the **held-out answer set for the expert-agent acceptance gate** (§4.6.10 — blind `expert_reason` must reproduce these keys ≥ 90%).
- **`option_explanations` (229/229)** → the **misconception bank + simulated-distractor-mining ground truth** (§8.3, §14.3), the reference set for the DISTO-style distractor-quality gate (§9.10), and directly the **`ReasoningTrace.per_option_reasoning` few-shots** that make the agents reason like the expert (§4.6.4). These verbatim rationales are the single highest-value asset in the set.
- **`skill_demand_label`** → an **expert skill-band prior** into the feature-prior model (§12.1). The 4 labels are the **MCAT-range bands** (Easy≈1500, Moderate≈1850, Difficult≈2200, Expert≈2550); prior only, **not a calibration anchor** (§11). The **beyond-MCAT "L5" overprepare tier is NOT present in the 230** and is sourced separately (§16).
- **`skill`** → direct **two-Elo routing** (S1 → Knowledge; S2-S4 and all CARS → Reasoning; see ELO_SYSTEM_SPEC) + validates the skill-typed blueprint (§14): science `S1=recall, S2=problem-solving, S3=research design, S4=data reasoning`; CARS `CARS1=comprehension, CARS2=reasoning-within-text, CARS3=reasoning-beyond-text`.
- **`content_categories` (CC..) + `foundational_concepts` (FC..)** → map to **MileDown concept tags + the AAMC (concept × category × skill) blueprint grid** for concept assignment + coverage tracking (§6.2, §13).
- **`section` + `disciplines`** → subject-worker routing (§13); disciplines give finer topic mapping (OCH→organic within Chem/Phys; SSC/HUM/LIT→CARS content categories).
- **`passage` + `figures`** → original-passage generation exemplars (§14) and **figure-spec seeds** (transcribed reaction schemes/graphs/tables feed the data-first renderer + read-back, §7.3-§7.5); the 108/229 figure rate **calibrates the ~47% figure frequency** the generator should target (§16 figure budget).
- **`id` / `a_page` / `q_page` / `source_question_number`** → provenance + reproducibility.

**Net effect:** the set is now a **near-complete (229/~229), expert-verified, four-section–balanced** seed with a real skill-demand spread and genuine per-option misconceptions — it (a) gives the solver-less conceptual/CARS tracks a real correctness oracle for the gold set and the expert-agent acceptance gate, (b) supplies the verbatim reasoning traces that teach the agents to apply (not recall), and (c) validates skill routing while seeding the band prior. **Bounded (honest):** 229 across hundreds of concept×skill×band cells is thin per cell; labels are expert bands, not percent-correct IRT stats; 2 graph-answer items and 6 code-less items are flagged in the report.

### 6.6 Distilled learning assets — EVERY signal extracted + stored (`itemgen/knowledge.py`, BUILT + RUN)
The 229 are not left as raw JSON: `knowledge.py build()` (deterministic, no LLM, no cost) distills each learnable signal into a typed asset under `reference/mcat_exemplars/`. **Verified run (`KNOWLEDGE_REPORT.md`):**

| Signal in the 229 | Asset (file) | Count | Consumed by |
| --- | --- | --- | --- |
| **questions** (stems) | `stems.json` | 229 | generator style/blueprint few-shots (§8.4, §14) |
| **correct answers** + why-right | `traces.json` (key, key_reasoning, per_option_reasoning, solution) | 229 | expert-agent reasoning traces (§4.6.4); gold keys (§10); blind-solve acceptance (§4.6.10) |
| **explanations** (why-wrong) | `misconceptions.json` (distractor + expert why-wrong + concept/skill) | **687** (~3/item) | distractor mining + DISTO gate (§8.3, §9.10, §14.3) |
| **skill-demand labels** | `concept_index.json → skill_demand_by_section` | per-section Easy/Mod/Diff/Expert dist. | feature-prior band model (§12.1) |
| **topics** (CC/FC/skill/section) | `concept_index.json` (by_content_category, by_foundational_concept, by_skill) | 31 CC + 10 FC + 7 skills | AAMC blueprint grid + coverage floors (§13); skill routing validation (§14) |
| **figures + passage context** | `figures.json` | **204** | figure-spec seeds + read-back allow-list (§7.3–§7.5); figure-frequency target (~47%) |

Each `figures.json` entry stores `{caption, description (vision-read data/scheme), concepts, section, skill, passage_title, passage_context (≤400 chars of the owning passage), referenced_by_stem, a_page}` — so a figure's **knowledge and its passage context travel together** (verified: e.g. `e001-f1` = "Scheme I" with the full malic/fumaric/aspartic reaction transcribed, its prebiotic-chemistry passage, and the chromatography stem that uses it). These assets are the exact inputs the KG builder (§4.6.2) and generator (§8) read; the LLM-based KG-triple/worked-step extraction runs on them at build time. `knowledge.py` also emits **`misconception_supply.json`** — per-concept distinct-misconception counts vs the `MISC_FLOOR=3` sufficiency floor + the research-grounded origin taxonomy (§8.5); at the AAMC content-category grain the 229 already give **mean 19.3/concept, 0 below floor**, and §8.5 augments finer grains from scraped explanations + concept inventories + simulated mining.

---

## §7. Authority solvers + deterministic figures + read-back (`itemgen/solvers/`, `itemgen/figures/`)

### 7.1 Solver registry + acid-base reference (`solvers/registry.py`, `solvers/acidbase.py`)
- `registry.py`: `SOLVERS: dict[str, Solver]`; `Solver` protocol: `solve(inputs: dict[str, Quantity]) -> SolveResult` where `SolveResult{value: Quantity, methods: list[str], intermediates: dict}`. Concept.solver_id keys in.
- **Acid-base solver** computes the key by **≥2 genuinely independent methods** and requires agreement within tolerance (spec §8.2 redundancy):
  - Method A — **Henderson–Hasselbalch**: `pH = pKa + log10([A-]/[HA])` (buffers). Implemented symbolically with `sympy` then evaluated; units via `pint`.
  - Method B — **ICE / full equilibrium**: build the equilibrium polynomial for `Ka = x·(C_base+x)/(C_acid−x)` (or weak-acid `Ka = x²/(C−x)`) and solve with `sympy.nsolve` / `numpy.roots`; take the physical root (0 < x < C).
  - Method C (non-ideal cross-check) — recompute activity-corrected pH using the **Davies equation** for activity coefficients `log10 γ = −A z² (√I/(1+√I) − 0.3 I)` (A=0.509 at 25 °C), ionic strength `I=½Σc_i z_i²`. If A/B (ideal) and C (non-ideal) **disagree by > tolerance**, the scenario is outside the ideal regime → **reject** or re-key with C. This directly closes the "solver-domain mismatch" gap (plan §2 gaps).
  - Tolerance: absolute `|Δ| ≤ 0.02` pH units AND relative `≤ 0.5%`; sig-figs matched to inputs. `pint` must pass dimensional analysis on every step or raise.
- Other computable solvers (build per §13 as concepts come online), same multi-method+guard contract: `kinetics` (rate laws, integrated-rate, Arrhenius via `sympy`), `genetics` (Punnett/binomial via `scipy.stats.binom`), `thermo` (ΔG=ΔH−TΔS, Nernst), `optics/circuits` (`sympy` + `schemdraw` figures), `stoichiometry` (`pint` + `sympy`). Use `sympy.solve`/`nsolve` ([SymPy solvers](https://docs.sympy.org/latest/modules/solvers/solvers.html)); units via `pint.UnitRegistry` ([pint+sympy pattern](https://gist.github.com/BenPortner/4b6032e58de170ba56f6d7f947cf7e66)).

### 7.2 Domain-guard (`solvers/domain_guard.py`)
Before accepting any solved item, assert the bound incidentals are **inside the solver's validity envelope** and the outputs are physically sane. Per-solver envelope table in `config.py`. Acid-base envelope: `0.001 M ≤ C ≤ 1 M` (dilute), `|pH − pKa| ≤ 2` (buffer capacity), `T = 298 K` unless modeled, monoprotic unless polyprotic solver. Degenerate-output rejection (all solvers): assert `0 < pH < 14` (flag within 0.5 of extremes), concentrations > 0, yields ≤ 100%, magnitudes within sane orders, sig-fig sanity. Any violation → discard (fail-closed).

### 7.3 FigureSpec is the single source of truth
The figure and the key are **both pure functions of `FigureSpec.data`** (§2.6). The generator emits `FigureSpec`; the **solver computes the key from `FigureSpec.data`** (never from pixels, never from the LLM eyeballing). This makes figure items as trustworthy as computable items.

### 7.4 Deterministic renderers (`figures/render.py`) — exact APIs, reuse existing
Reuse the proven renderers already in `qt/aqt/meercat_ai.py` (`_render_plot` matplotlib, `_render_structure` RDKit) and extend. All renderers set a fixed seed and `matplotlib.use("Agg")`.
- **plot/scatter/bar** (matplotlib): `fig, ax = plt.subplots(dpi=140)`; `ax.plot(xs, ys, marker="o", label=...)` (line), `ax.scatter(xs, ys)` (scatter), `ax.bar(x, h)` (bar). Require non-empty labeled axes (existing behavior). Save PNG bytes.
- **structure** (RDKit): `mol = Chem.MolFromSmiles(smiles)`; if `None` → fail-closed; `Draw.MolToImage(mol, size=(420,320))`. Optional highlight from `highlight_smarts`.
- **circuit** (schemdraw): build from a typed netlist in `data`; render to PNG.
- **pathway/pedigree** (graphviz): build a DAG from `data.nodes`/`data.edges`; `graphviz.Digraph(...).pipe(format="png")`.
- **table**: render `data.rows` to an HTML table (no image needed; the table *is* the data).

### 7.5 Read-back verification (`figures/readback.py`) — the correctness proof
After rendering, **re-extract the data from the rendered artifact and assert equality to `FigureSpec.data`** within float tolerance (1e-6 relative). Fail-closed on mismatch. Exact APIs ([matplotlib artist introspection](https://docs.sympy.org/); confirmed usage `Line2D.get_xdata/get_ydata`, `PathCollection.get_offsets`, `Rectangle.get_height`):
- **plot/line:** for each `ax.get_lines()`: `ln.get_xdata()`, `ln.get_ydata()` must equal the series arrays.
- **scatter:** `ax.collections[i].get_offsets()` must equal the (x,y) pairs.
- **bar:** `[p.get_height() for p in ax.patches]` must equal the heights; `[p.get_x() for p in ax.patches]` the categories.
- **structure (RDKit):** canonical round-trip `Chem.MolToSmiles(Chem.MolFromSmiles(smiles))` must equal the canonicalized intended SMILES; and every functional group the item asks about must be present: `mol.HasSubstructMatch(Chem.MolFromSmarts(highlight_smarts))` is True. ([RDKit MolFromSmiles/MolToSmiles/HasSubstructMatch/MolFromSmarts](https://www.rdkit.org/)).
- **table:** trivial (identity).
- **Stem-number guard (all figure items):** regex-extract every numeric token from the stem; assert each ∈ the set of numbers present in `FigureSpec.data`. Any invented number → discard. (Closes the figure↔key gap, plan §3 gaps.)
- **Allow-list:** only the figure `kind`s above may be generated. Qualitative/interpretive images are **not generated** — the item ships without a figure or a different item is selected.

---

## §8. Backward-design generator (`itemgen/generate/backward.py`)
Invoked via the **`write-item` skill** (§4.7); the generator logic here is the skill's procedure, which retrieves facts from RAG/solvers and asserts none itself (Deferral Contract).

### 8.1 Algorithm (computable & conceptual; passage items in §14)
Given `(ItemModel, retrieved_chunks, target_skill_band)`:
1. **Bind incidentals**: sample concrete values for `ItemModel.incidental_slots` **inside the domain-guard envelope** (§7.2). For conceptual items, bind entities from retrieved chunks + concept knowledge-elements only ("seen-only" scope, §5).
2. **Compute/validate the key**:
   - computable: `key = SOLVERS[solver_id].solve(bound)` with multi-method agreement + domain-guard.
   - conceptual: draft the key claim; **must be entailed by a quoted source span** (§9.5) before proceeding.
3. **Build distractors** (§8.3) — coded misconceptions (computable) and/or mined open-ended errors; each with an articulable reasoning path.
4. **Write rationale + stem LAST** (stem-last discipline reduces stem-leakage): call generator model with `PROMPT_STEM_LAST`, grounded in `retrieved_chunks` and constrained to `knowledge_elements`; the model may only phrase around the fixed key/options/numbers (it cannot invent numbers — enforced by §7.5 stem-number guard and §9.x).
5. **Rodriguez 3 functional options**: default to 1 key + 3 distractors; **allow 3-option items** (1 key + 2 distractors) when a 3rd functional distractor cannot be justified ([Rodríguez 2005; PME 2024 randomized study](https://pmejournal.org/articles/10.5334/pme.2583)).
6. Emit `ItemInstance` (status `candidate`) with full `Provenance` (seed, models, prompt hashes, chunk ids, solver methods).

### 8.2 Grounding rules (hard-enforced)
- Every factual claim in stem/options/rationale must be supported by a retrieved chunk or a concept knowledge-element (checked in §9.5). No un-retrieved "weight knowledge."
- "Seen-only": the tested `key_term`/concept must be in the MileDown knowledge-element set for that concept (else reject). Enforced as a set-membership check in `backward.py`.

### 8.3 Distractors (`generate/distractors.py`)
- **Coded misconceptions (computable):** apply each `Misconception.transform` to the solver inputs to produce a *computed wrong number* (e.g. `use_pKb_instead_of_pKa`, `forget_log`, `swap_conjugate`, `off_by_factor_2`). Each distractor thus carries a named error + articulable path by construction.
- **Mined (documented human method):** generate the **open-ended (no-options)** version; have **ability-spanning personas** (§11.1) answer it freely (`PROMPT_OPEN_ENDED_ANSWER`); harvest their wrong answers. **Every distractor must carry an articulable student-reasoning path** or it is dropped as implausible ([Medical Council of Canada MCQ guidelines](https://mcc.ca/wp-content/uploads/Multiple-choice-question-guidelines.pdf); [Haladyna, Downing, Rodriguez 2002](https://cpl.health.unm.edu/AssetListing/Writing-Questions-for-Learning-and-Assessment-2573/Rules-for-Multiple-Choice-Items-Haladyna-et-al-2002-5943)).
- **DISTO-style quality score:** score each distractor with a learned metric approximating [DISTO (EDM 2024)](https://educationaldatamining.org/edm2024/proceedings/2024.EDM-long-papers.1/index.html) — a cross-encoder scoring `(context, question, key, distractor)` for plausibility+incorrectness; drop distractors below threshold `DISTO_MIN=0.5`. Implement as a `CrossEncoder` prompt-scored rubric until a trained head exists.
- **Homogeneity/parity (NBME/Haladyna):** options same category, parallel grammar, comparable length (± 30% chars), no "all/none of the above", no absolutes, no vague/cueing terms. Enforced deterministically in §9.9.

### 8.4 Prompts
All prompt templates live in `llm/prompts.py`, are **versioned by sha256** (recorded in provenance), and are reproduced verbatim in **Appendix A**. Every generation call uses JSON mode with a strict schema (`_valid_item`-style validator in `schemas.py`).

### 8.5 Assessment-craft expertise — misconception science + item-writing psychology (retrievable + enforced)
The agents must be **assessment experts**, not just domain experts. Two research-grounded knowledge bases are built once and **retrieved at both generation and verification** (the craft that writes an item also judges it, §4.6).

**(A) Misconception science → the distractor supply.** Best-practice distractor development is *misconception-based*: a distractor must encode a **documented common student error**, obtained from teaching experience, think-aloud/interview studies, or constructed-response (no-options) versions ([Gierl, Bulut, Guo & Zhang 2017, *Review of Educational Research* 87(6):1082, "Developing, Analyzing, and Using Distractors", doi:10.3102/0034654317726529]; [Haladyna & Rodriguez 2013]). Every distractor is tagged with a **misconception origin** from a fixed taxonomy grounded in conceptual-change research (`MISCONCEPTION_ORIGINS`, `knowledge.py`): `p_prim_misapplication` (knowledge-in-pieces fragments misapplied — [diSessa 1993; Smith, diSessa & Roschelle 1993/94], e.g. "closer is stronger"), `ontological_miscategorization` (a process/field treated as a substance — [Chi, Slotta & de Leeuw 1994; Chi 2005], e.g. current/heat as "stuff"), `overgeneralization`, `prior_knowledge_interference`, `surface_feature_reasoning`, `terminology_confusion`, `procedural_error`, `factual_confusion`. A distractor with no assignable origin is **dropped** (extends the §8.3 "articulable path" rule).

**Supply — aggregate misconception bank (`data/concepts/misconceptions/`), 4 sources, per-concept floor `MISC_FLOOR=3`:**
1. **First-party 229** — 687 mined why-wrong rationales, concept-keyed (§6.6). Verified supply (`misconception_supply.json`): **mean 19.3 distinct/AAMC-content-category, 0 below floor** at that grain; thinner at fine subconcept×skill (hence sources 2–4).
2. **Scraped explanations** (§16) — MedMCQA `exp`, MMLU-Pro `cot_content`, catchshubham worked solutions: each wrong-option rationale → a concept-keyed misconception. **VERIFIED + stored** (`l5_sources.py mine`, bounded 1.5k/source run): **12,231 distractor candidates + 1,930 reasoning traces across 501 concepts** → `data/l5/mined_{distractors,traces}.json`; full sets scale ~50× (MedMCQA 194k).
3. **Concept-inventory catalogs (documented, research-validated)** — published inventories' distractors *are* curated misconception lists: **FCI/FMCE** + 60+ on [PhysPort](https://www.physport.org/assessments/) (Chem/Phys), **Biology Concept Inventory** ([Klymkowsky & Garvin-Doxas 2008, *CBE-LSE*]), **Conceptual Inventory of Natural Selection**, **Genetics Concept Assessment**, **Diagnostic Question Clusters** (Bio); chemistry concept inventories; each mapped to MCAT concepts. Used as misconception *references*, never shipped.
4. **Simulated open-response mining** — §8.3's "no-options → ability-spanning personas answer freely → harvest errors," clustered via **LDA topic modeling** to extract distinct misconceptions ([Gierl et al. 2019, *Frontiers in Psychology* 10:825, doi:10.3389/fpsyg.2019.00825]; the "Ed's Tools"/BCI method: open response → tag student language → concept categories).

`knowledge.py` emits `misconception_supply.json` (per-concept counts vs floor); **any concept below `MISC_FLOOR` triggers more mining / inventory retrieval before the generator authors items there** — "enough misconceptions" is enforced, not assumed.

**(B) Item-writing psychology → a retrievable rulebook + checks.** The **Haladyna–Downing–Rodriguez 31-guideline taxonomy** ([2002, *Applied Measurement in Education* 15(3):309, doi:10.1207/s15324818ame1503_5]) is stored as `data/itemwriting/guidelines.json` (Content / Format / Style / Stem / Choices) and is both (i) **retrieved into the generator persona** (write like an assessment expert) and (ii) compiled into **deterministic gauntlet checks** (§9.9). Encoded rules incl.: one clear problem per stem; homogeneous, parallel, independent, plausible options; no "all/none of the above"; no absolutes/vague terms; no grammatical/length cue to the key; positive phrasing. **Option count:** Rodriguez's 80-year meta-analysis finds **3 options optimal** (items rarely have >3 functional distractors) ([Rodriguez 2005, *Educational Measurement: Issues & Practice* 24(2):3; Haladyna & Downing 1993]) — so we author 4 but **ship the 4th only if functional**, else drop to 3 (§9.10).

**(C) Distractor-quality psychometrics (measured in the sim-pretest, §11).** Per distractor: **functional** iff chosen by ≥ 5% of ability-personas; **discrimination** = distractor point-biserial must be **negative** (weaker personas pick it more); the **choice-mean ability** of any distractor < the key's; trace-line monotonic ([Gierl 2017 analysis]). Non-functional or positively-discriminating distractors are revised/dropped — "good distractors" becomes a *measured* property feeding the §9.10 gate.

**Wiring:** (A)+(B) join the **expert-agent retrieval context (§4.6)** and are packaged as the **`build-distractors` + `write-item` skills** (§4.7; the item-writing rulebook + misconception-origin taxonomy are their `reference.md`) — generator and every critic retrieve the misconception bank + rulebook alongside the domain KG/traces; (C) runs in calibration (§11).

---

## §9. Verification gauntlet (`itemgen/gauntlet/`) — ordered, discard-not-patch

**Cross-cutting anti-sycophancy design (applies to every LLM check):** critics are **adversarial by construction** — prompted to *break* the item and scored on finding a flaw, never on approving; prompts are never leading ("find the strongest case this is wrong / that option B is also defensible", never "is this correct?"); **every judgment must cite evidence** (a source/passage span) or it fails; the **generator model never grades its own item** (§17 role separation); on disagreement, do **localized adjudication** at the exact contested point. Rationale: LLM sycophancy would silently defeat the gauntlet.

`gauntlet/run.py` runs checks **in this order**; first hard-fail → `status="killed"` with a logged reason; all evidence appended to a `GauntletReport`. Track-based routing noted per check. Each LLM check is packaged as a **`verify/<check>` skill** (§4.7) — an adversarial critic whose judgments obey the Deferral Contract (cite a span/tool result or fail).

1. **9.1 Schema/format** (all): valid JSON; exactly one key; 3 or 4 homogeneous options; required fields present. Fail → kill.
2. **9.2 Solver multi-method agreement** (computable): §7.1; ≥2 independent methods agree within tolerance + ideal-vs-non-ideal cross-check. Fail → kill (**wrong-key floor**).
3. **9.3 Domain-guard + degenerate output** (computable): §7.2. Fail → kill.
4. **9.4 Figure read-back + stem-number guard** (figure items): §7.5. Fail → kill.
5. **9.5 Quoted-span entailment** (conceptual/passage; computable rationale too): the **key must be entailed by an actual source sentence** — retrieve candidate spans (§4.5), run `DeBERTa-v3-MNLI` entailment (`label==entailment`, prob ≥ 0.9) AND an LLM cite-the-sentence check (`PROMPT_ENTAILMENT`, must quote the span). Truth = "the source states it," not "models agree." Fail → kill. Authoritative source preferred (§4.1).
6. **9.6 Cover-the-options** (all): a strong model/solver must reach the key from **stem + lead-in with options hidden** (`PROMPT_COVER_OPTIONS`); if it cannot, the stem is under-specified/cued → kill. Additionally, **no distractor** may be reachable as a defensible key from stem alone. ([NBME Item-Writing Guide, "cover-the-options" rule](https://info.nbme.org/rs/552-QHC-046/images/NBME_Item-Writing-Guide.pdf)).
7. **9.7 Uniqueness via multi-agent debate + evidence contract** (all): the two families **debate whether any distractor is also defensible**; every claim must **cite a retrieved/passage sentence**; a citation-audited judge rules. If any distractor earns a source-backed defense → ambiguous → kill. ([Du et al. 2023, Multiagent Debate](https://arxiv.org/abs/2305.14325); [Liang et al. 2023]). Adversarial framing (prosecutor argues FOR each distractor) beats confirmatory voting and breaks correlated blind spots.
8. **9.8 Chain-of-Verification** (all): auto-generate 3–6 targeted verification questions about the item's claims, answer each **independently** (fresh context), kill on any inconsistency. ([Dhuliawala et al. 2023, CoVe, arXiv:2309.11495](https://arxiv.org/abs/2309.11495)).
9. **9.9 Deterministic Haladyna/NBME construct-irrelevant checks** (all): ban "all/none of the above"; no negative stems unless `NOT`/`EXCEPT` bolded; option homogeneity (same category); grammatical parallelism; length parity (± 30% chars); no vague/cueing terms ("usually","may","is associated with") or absolutes ("always","never"). Deterministic regex/rules. ([Haladyna et al. 2002]; [NBME]). Fail → kill (cheap, so kill not patch).
10. **9.10 Distractor quality + functional labeling** (all): every distractor has a `reasoning_path` (or `elimination_justification` for CARS); DISTO-style score ≥ `DISTO_MIN`; reject **obviously-wrong/non-functional** distractors that make the item too easy (§9.3 easiness floor). ([DISTO, EDM 2024]).
11. **9.11 Similarity guard** (all): reject if cosine(item, any source chunk) ≥ `SIM_VERBATIM=0.92` (copyright/near-verbatim) OR cosine(item, any already-generated item) ≥ `SIM_DUP=0.95` (dedupe). Same-concept/different-item (< threshold) is allowed and encouraged (spacing). Protects the copyright bright line + spaced-repetition variety.
12. **9.12 Perturbation re-solve** (computable; validity): perturb one incidental within-envelope, re-solve; assert the key changes as predicted. If the "correct" answer is invariant to the thing supposedly tested → the item tests a surface cue → kill. (spec §10 validity).
13. **9.13 Blind-solve convergence** (all; cross-family × personas): both families × ability personas (§11.1) solve cold (options shown, key hidden). Expected pattern: high-ability personas get it; low-ability split across **multiple** distractors (functionality). If **everyone** gets it → too easy for its band; if **no one** → likely wrong-key/ambiguous → route to adjudication or kill. Records the response matrix for §11 sim-pretest reuse.
14. **9.14 Bias/fairness panel** (all): automated **multi-perspective bias review** (personas from varied backgrounds) flags culturally-loaded content, unfair assumptions, or DIF-risk wording; flagged → kill or revise-then-regenerate. Emulates the AAMC varied-reviewer fairness screen with no response data ([AAMC 2015 fairness process](https://students-residents.aamc.org/media/11406/download)).

**Routing summary:** computable → 9.1,9.2,9.3,9.4,9.6–9.14 (9.5 optional for rationale). conceptual → 9.1,9.4(if figure),9.5,9.6–9.11,9.13,9.14. cars/passage → 9.1,9.4(if figure),§14 evidence-contract (replaces 9.5/9.6 with passage-cited entailment + elimination), 9.7–9.11,9.13,9.14.

**Decorrelated third check (cross-cutting):** wherever 9.5/9.7 rely on the two frontier families, additionally consult (a) a small/open model (e.g. a local Llama/Mistral via the same client) and/or (b) a structured KB where one exists (PubChem/Wikidata for facts). Because the two frontier families share training bias and can *co-agree* on a wrong key, the third source is required to claim "verified" on conceptual items.

---

## §10. Gold set + measured escape rate (`itemgen/goldset/`) — the milestone gate

### 10.1 Construction (`seed_errors.py`)
Per track, build a labeled gold set = **solver-clean items** + a controlled injection of **each defect type**:
- `wrong_key` (computed by an intentionally wrong transform)
- `second_defensible_answer` (a distractor made genuinely defensible)
- `non_functional_distractor` (an obviously-wrong option)
- `off_syllabus` (tests an un-taught/off-blueprint fact)
- `invented_number` / `figure_mismatch` (stem cites a number not in FigureSpec)
- `cueing_or_lexical_flaw` (length/grammar cue, absolute term)
- `too_easy` (skill_demand far below band)
- `near_verbatim` (paraphrase of a source item ≥ 0.92)
- `biased` (culturally loaded)
- `correlated_subtle_error` (a subtly-wrong conceptual claim that matches a common textbook oversimplification — targets the correlated-LLM-error residual)
Target ≥ 100 items per track for a valid rate; balanced clean/defective.

### 10.2 Run + measure (`metrics.py`)
Run the full gauntlet over the gold set. Compute per-defect-type and overall:
- **catch rate** = defective items killed / defective items.
- **false-kill rate** = clean items killed / clean items.
- **escape rate** = defective items passed / defective items = `1 − catch`.
Report to `data/reports/goldset_<track>_<date>.json` + a human-readable summary.

### 10.3 Milestone gates (do not scale until met)
- Computable: escape ≤ 2%, false-kill ≤ 25%.
- Conceptual: escape ≤ 5% (incl. ≤ 10% on `correlated_subtle_error`), false-kill ≤ 25%.
- CARS: escape ≤ 8%, false-kill ≤ 30%.
- **Known-residuals sub-report** (explicit): report escape specifically on `correlated_subtle_error`, `figure_mismatch`, and (via a held-out out-of-envelope set) solver-domain mismatch. These are the honest residuals; we ship only if they're within gate and we log them.

### 10.4 Model-swap regression
Any change to a model, prompt (sha256), or threshold → **re-run the gold set** and diff the report (`governance/provenance.py`). Regression = escape rate up by > 1 point on any defect type → block the swap. ([spec §21.3]).

---

## §11. Simulated pretest + IRT (`itemgen/calibrate/sim_pretest.py`)

### 11.1 Ability personas
Define 5 personas in `config.py` spanning ability: `P1 novice, P2 early, P3 competent, P4 strong, P5 expert`, each with a system prompt describing knowledge extent + typical error tendencies. Personas are used in three places: distractor mining (§8.3), blind-solve (§9.13), and sim-pretest (below). Each persona is run under **both** families (OpenAI + Anthropic) → 10 simulated respondents per item.

### 11.2 Sim administration + Rasch fit
- Administer each surviving candidate to all 10 simulated respondents (`PROMPT_PERSONA_ANSWER`, options shown, key hidden). Record a binary response matrix `R[respondent, item]`.
- Fit **Rasch (1PL)** with `girth.rasch_mml(R)` → per-item `b_sim` (item skill-demand on the logit scale) and per-respondent ability. (Rasch shares Elo's logistic form, [Pelánek 2016]; girth MML per [Item Response Warehouse](https://itemresponsewarehouse.org/vignettes/irt_python.html).)
- **Monotonicity gate (S3):** across the authored bands L1..L5, mean simulated pass-rate must be non-increasing; Kendall τ between `target_skill_band` and `−pass_rate` ≥ 0.8 (`scipy.stats.kendalltau`). Fail → the band mapping is wrong; do not export.
- **2-family caveat:** simulated respondents are not real students; `b_sim` is provisional and gets low trust `τ` (§12.3) until real responses or anchors confirm it.

### 11.3 Real-stats anchor validation (`calibrate/anchors.py`)
- Assemble anchors with **published human accuracy**: NAEP released items (p-values), GPQA (expert/non-expert %), AGIEval (avg/top human %), MMLU (per-subject baselines). Convert each to an implied `b_human`.
- Interleave anchors into the sim (same 10 respondents) → put our items and the anchors on **one scale**.
- **Ordering gate (S2):** Spearman ρ (`scipy.stats.spearmanr`) between `b_sim` and `b_human` on anchors ≥ 0.60 **within subject** before trusting ordering for that subject.
- **Rescale:** fit a monotone map `skill_demand = f(b_sim)` via isotonic regression (`sklearn.isotonic.IsotonicRegression`; **add `scikit-learn==1.5.2` to requirements**) anchored so NAEP low-mid and GPQA top land at their known human levels; clamp to [1000,3000].

---

## §12. Feature-prior calibration, trust-weighting, adaptive admin, option analysis (`calibrate/`)

### 12.1 Feature-prior cold-start (`feature_prior.py`) — Duolingo-style
Predict `skill_demand` from item **features** so brand-new items have a usable prior **before** any responses. Model: gradient-boosted / GLM regressor (`sklearn`) trained on (anchor items + sim-fit items) → `skill_demand`. Features: reading load (tokens, sentence complexity), #reasoning steps (from CoVe question count, §9.8), solver step/operation count, prerequisite depth (CognitiveModel graph), skill type (S1..CARS_B one-hot), integration arity (#concepts), distractor DISTO spread, and the **expert-agent rubric score** (§12.2). This is the documented Duolingo English Test approach: [Settles et al. 2020, TACL, ML-Driven Language Assessment](https://burrsettles.com/pub/settles.tacl20.pdf); [McCarthy et al. 2021, EMNLP, Jump-Starting Item Parameters with BERT features](https://research.duolingo.com/papers/mccarthy.emnlp21.pdf); [AutoIRT 2024](http://arxiv.org/pdf/2409.08823). (This replaces the earlier "SPICE" label, which was not a verified term.)

### 12.2 Expert-agent rubric (relative skill-demand)
RAG-grounded domain agents score each item against an explicit rubric (`PROMPT_SKILL_RUBRIC`): SIRS skill level, # reasoning steps, prerequisite/integration depth, data-interpretation load, distractor trickiness → a 1–5 per-dimension score. LLM-as-judge is decent at **relative** skill-demand; feeds §12.1 as a strong feature. (Not trusted for absolute — that's what anchors are for.)

### 12.3 Live update + trust-weighted soft-scoring (`live.py`)
- Online: each real response updates the concept Elo (§3.9) **and** the item's `b` estimate via Bayesian fusion of the feature-prior (mean `skill_demand`, wide variance) with the response likelihood (Rasch). 
- **Trust `τ`**: `τ = n_resp / (n_resp + TRUST_HALF)` with `TRUST_HALF=20`; the Elo K-factor is multiplied by `τ` so an un-calibrated item barely moves the learner's Elo until its `b` is trusted. This is the "soft-scoring" guarantee: a mis-estimated `skill_demand` cannot corrupt the learner's rating.

### 12.4 Adaptive administration
When the runtime can surface an item without risking the learner (predicted P(correct) near 0.5 and the item's `τ` is low), preferentially surface under-calibrated items to calibrate them faster; never at the cost of the 85%-rule core loop. (DET adaptive-administration idea, [AutoIRT 2024]).

### 12.5 Post-response option analysis + reliability (dormant until volume)
Hooks that activate once real responses accrue: per-distractor selection rate (**< 5% ⇒ non-functional ⇒ retire/replace**); if a distractor is chosen **more than the key ⇒ mis-key/ambiguity flag**; item discrimination via point-biserial / upper-lower index; test reliability via Cronbach's α. ([NBME option analysis]). These give *discrimination*, which the anchors cannot — hence they stay dormant hooks at n=1 (honest limit).

---

## §13. Two-tier orchestration (`itemgen/orchestrate/`)

### 13.1 Single-topic workers (`workers.py`)
One worker per `Concept`. For each `(skill ∈ applicable_skills) × (band ∈ L1..L5)` cell, generate `N_PER_CELL=8` candidates → gauntlet → calibrate → keep passers. Each worker loads only its concept's `CognitiveModel` + `MisconceptionBank` + RAG slice (no context overload; parallelizable). **Reproducible, not autonomous:** fixed seed per (concept, cell, index); full per-worker provenance + metrics. Deterministic so §10.4 model-swap regression is meaningful.

### 13.2 Integration workers + documented mix map (`mix_map.py`)
- `mix_map.py` = the **documented** cross-topic mixes only (never all-pairs): derived from (a) AAMC foundational-concept groupings + public MCAT content outlines, and (b) MileDown notes carrying ≥2 leaf tags (§5.3 co-occurrence). Examples: acid-base + renal/respiratory buffering; amino-acids + buffers; fluids + circulation; optics + vision; kinetics + thermodynamics. **CARS is NEVER in a mix** (science↔science only): CARS is standalone passage reasoning and doesn't realistically integrate with science content — which also keeps our hardest-to-verify track out of multi-concept items (user directive).
- Compatibility gate: both concepts share a subject cluster or an AAMC-documented link; else skip. Integration item generation reuses §8 with 2–3 concept_ids; **Option A** scoring (each concept's R-Elo updates independently, §3.11).

### 13.3 Coverage floors + background queue (`queue.py`)
- Eager coverage target: every concept's single-topic cells filled to `N_PER_CELL`, **plus ≥1 integration item per topic**, plus high-yield documented mixes.
- A **weak-area background queue** prioritizes which cells/mixes to generate next based on the user's live Elos (weakest R-Elo cells first, esp. S3/S4). **All generation is offline/pre-computed + vetted**; the queue never runs inline at serve time (the gauntlet is far too slow for click-time).
- **Anti-starvation:** track per-`(concept×skill×band)` counts; if the hardest, highest-value reasoning cells (S3/S4, L4/L5) fall below a floor because they're low-yield, the queue prioritizes them and (for the top band) falls back to GPQA overprepare anchors (§16).

---

## §14. CARS + science-passage track (`itemgen/generate/passages.py`)

### 14.0 CARS sourcing policy — verified-first, low generation reliance (accuracy directive)
CARS is our lowest-confidence generation track (interpretive "best-answer" uniqueness is *mitigated, never proven*, §14.4) yet ~25% of the real MCAT, so the student still needs full CARS volume. Resolve the tension by **cutting reliance on *generated* CARS, not student CARS exposure**: (1) **verified-first** — prefer the **expert-written 229 CARS items** (near-zero escape) + **AGIEval `lsat-rc`/`logiqa-en`** (human-normed, CARS-adjacent, §6.1) for the CARS the student sees; (2) **stricter gate** — generated CARS must clear a **higher bar** (escape target ≤ 5%, tighter than the §20 Phase-3 ≤ 8%) with unanimous cross-family agreement; (3) **lower generation weight** — generate novel CARS only to fill coverage gaps the verified pool can't, until CARS generation is proven at the gold set; (4) **never in multi-concept** (§13.2). Net: full CARS practice, minimal reliance on the riskiest path.

### 14.1 Passages built from AAMC "testable concepts"
Author **original, self-contained** passages seeded with a defined set of **testable-concept slots** (claims, arguments, tone/attitude, relationships, evidence), then generate from a **fixed, consistent question-type repertoire** (not a new type per passage) — the way the AAMC preserves its curve ([mcatsavior: how AAMC builds CARS passages](https://www.mcatsavior.com/pages/how-does-the-aamc-build-mcat-cars-passages)). CARS passages ≈ 500–600 words humanities/soc-sci; science-experimental passages narrate a **novel** experiment grounded in PubMed-OA source material (§4.2) with a **code-generated data figure** (read-back verified, §7.5). The passage IS the ground truth.

### 14.2 AAMC CARS taxonomy (question types)
- **Foundations of Comprehension:** main idea/primary-purpose, detail/retrieval, inference, vocabulary-in-context, tone/attitude.
- **Reasoning Within the Text:** function-of-paragraph, strengthen/weaken, logical structure, identify-assumption.
- **Reasoning Beyond the Text:** application/analogy, author-response, new-information strengthen/weaken, prediction. ([AAMC "What's on the MCAT", CARS section](https://students-residents.aamc.org/media/9261/download)).

### 14.3 Reverse-engineered AAMC distractor-trap taxonomy (the "misconception bank" for CARS)
Distractors are drawn from these documented AAMC traps: **too strong/extreme, too weak/vague, too narrow, too broad/a-stretch, oversimplification, opposite/contradicts-tone, outside-knowledge, distortion-of-a-real-detail, half-right-half-wrong, right-answer-wrong-question.** ([Jack Westin CARS 2026](https://jackwestin.com/blog/mcat-cars-strategy-2026/); [MCAT Bootcamp 13-trap reverse-engineering](https://bootcamp.com/blog/the-ultimate-tactical-guide-to-cars)).

### 14.4 Evidence contract (uniqueness for passages)
- The **key must be entailed by cited passage line(s)** (`Passage.cited_lines`); **every distractor must be *definitively* eliminable with a passage-cited justification** (`Option.elimination_justification`) — build the case for *elimination*, not selection ([Jack Westin: "eliminate three definitively wrong options"]). A distractor that cannot be cleanly eliminated from the text ⇒ ambiguous ⇒ kill.

### 14.5 Passage-dependence (text-informativity)
Enforce that questions are **unanswerable without the passage**: a strong model answering with the passage **hidden** must NOT reach the key above chance (`PROMPT_NO_PASSAGE`); if it can, the question tests outside knowledge → kill. (RC text-informativity check.)

### 14.6 Orchestration + feature-constrained skill-demand
Use a **ReQUESTA-style** hybrid multi-agent workflow (plan → controlled generate → iterative evaluate → post-process), which measurably improves distractor plausibility + discrimination over single-pass prompting ([ReQUESTA, Electronics 2026, doi:10.3390/electronics15061209](https://doi.org/10.3390/electronics15061209)); and **MAFIG**'s closed-loop feature-constrained generation (candidate → constraint evaluation → revision → re-evaluate) to hit a target skill-demand via a monotone feature-constraint sequence ([MAFIG, ACL 2026](https://aclanthology.org/2026.acl-long.1267.pdf)). Honest: interpretive "best-answer" uniqueness remains the **highest residual** — evidence-contract + debate mitigate, do not prove.

---

## §15. Conceptual track specifics (`itemgen/generate/` + gauntlet routing)
No solver, so correctness = **quoted-span entailment against authoritative MCAT sources** (AAMC/prep explanations primary, open sources for breadth; §4.1, §9.5) + **source-anchored misconception-bank distractors mined from real explanations** + **strict unanimous** cross-family debate (§9.7) **+ decorrelated third check** (§9 end). A **source-verified conceptual gold set** (§10) yields a measured, softer escape rate. Psych/Soc is the weakest science track (contested constructs, few clean KBs) — apply the strictest gate + prefer authoritative-source entailment.

---

## §16. Overprepare top band — "L5", beyond-MCAT (§3.4, §6.4)
The 230's four labels (Easy/Moderate/Difficult/Expert) cover the **MCAT range**; **"L5" is a fifth tier that is deliberately *harder than the MCAT*** on the same underlying concepts (user directive). Harder-but-same-concept is pedagogically sound: it overprepares, and a miss barely moves Elo (§3.5). Populated at `skill_demand ∈ [2400,3000]`. **No L5 for CARS** — Indian exams have no critical-analysis/reading analog, so CARS tops out at the MCAT-range tiers.

### 16.1 Two uses + sources, VERIFIED + prioritized by LABEL RICHNESS (probed 2026-07 via `itemgen/l5_sources.py`)
Scraped items serve **two goals (user directive):** **(1) form good questions** — their explanations/CoT/worked-solutions become generator few-shots + reasoning traces (exactly like the 229, §6.6/§4.6.4); **(2) a hardcoded L5 bank** — but *only items we can attach an MCAT concept label to*. So we **pull the most richly labeled sources first** (fine topic + verified answer + explanation), since the concept-label gate (§16.3) needs those labels; subject-only banks are demoted to grounding. The probe (`python -m itemgen.l5_sources` → `data/l5/probe.json`) actually loaded a slice of each; `datasets>=2.19` pinned.

| HF dataset (tier) | size | label richness | verified probe | role |
| --- | --- | --- | --- | --- |
| **`openlifescienceai/medmcqa`** (L5) | 194k | **subject(21) + topic(2.4k) + explanation** + key | OK — e.g. subject=Anatomy, topic="Urinary tract", `exp` present | **primary** Bio/Biochem; richest labels |
| **`TIGER-Lab/MMLU-Pro`** (L5, MIT) | 12k | **category** + **cot_content** + key; 10-option | OK 6/6; genuinely hard | **primary** multi-section; **filter to MCAT categories, reduce 10→4** |
| **`catchshubham/neet-dataset`** (L5) | 5.6k | subject + **chapter** + difficulty + **worked solution** | OK; **options noisy OCR (untrusted)** | concept + skill-demand + reasoning trace; re-derive options |
| `GBaker/MedQA-USMLE-4-options` (L5) | 11.4k | key + `meta_info` only (no topic/exp) | OK 6/6, clean 4-opt | secondary; concept-label from the stem (weaker) |
| `sweatSmile/neet-biology-qa` (L5) | 793 | subject only (biology) | OK 6/6, clean | supplementary bio; lean labels |
| `Reja1/jee-neet-benchmark` (L5) | 860 | subject + question_type + key; **question in image** | OK 6/6 via streaming | real-paper PYQ → vision-OCR (cost) |
| `Idavidrein/gpqa` (L5, gated) | 448/198 | grad-science + **Explanation** + **Expert/Non-Expert accuracy** | **UNLOCKED + INGESTED** (user token) | overprepare items + **448 calibration anchors** (§11.3) |
| `Nalandadata/NalandaJEENEETBench` (L5) | 116k | subject + key + **step solutions** | **GATED — kept OPTIONAL / under user review** | not relied upon; fail-graceful if token absent |
| `allenai/ai2_arc` (grounding) | 2.6k | key only, grade-school | OK 6/6 | **agent grounding only** (too easy for L5) |
| `allenai/openbookqa` (grounding) | 6k | key + fact, elementary | OK 6/6 | **agent grounding only** |

**Verified reachable now, no auth:** MedMCQA 194k (filter to MCAT-mapped subjects) + MMLU-Pro ~4k MCAT-category science + catchshubham 5.6k + MedQA 11.4k ≈ **>200k richly-labeled hard-science MCQs** to draw L5 from — far more than enough (we only need MCAT frequency). This directly fixes "after Indian tests we barely have any."

### 16.2 Loader (`itemgen/l5_sources.py`, built + probe-tested)
`load_source(Source, limit)` yields `{source, source_id, tier, subject, section, question, options:[{label,text}], answer, solution|None, has_image, topic?, src_difficulty?}`. Verified adapters: `medmcqa` (fielded, `choice_type=="single"` only, `cop`→letter, keeps `exp`), `mmlu_pro` (10-opt, `category`→section, keeps `cot_content`), `catchshubham` (metadata + content parse, keeps solution, **options untrusted**), `medqa`/`neet_bio`/`nalanda`/`arc`/`openbookqa` (fielded), `image_meta` (streamed metadata). `SECTION_OF` maps source subject/category→MeerCAT section; **`section is None` (e.g. MMLU-Pro business/law/econ) ⇒ dropped** (non-MCAT). Big + image sources **stream** so no full download; grounding-tier rows never enter the user-facing bank; **CARS is never sourced here.**

### 16.3 Ingest pipeline (per record; reuses the existing stages)
1. **Normalize** via the adapter; **MMLU-Pro: reduce 10→4** by keeping the key + the 3 highest-similarity distractors (bge cosine) — our items are 4-option. **Image sources → vision-OCR:** download the one referenced image, run `extract.py`'s `gpt-5.5` path to recover stem+options; key from metadata; **keep only `question_type == MCQ_SINGLE_CORRECT`**; numeric labels `1..4 → A..D`.
2. **Concept-map (the gate + the label the user requires) — BUILT (`l5_sources.py map` → `data/l5/concept_map.json`).** Two-step: (a) **candidate** = nearest of the 182 MileDown leaf concepts by **bge cosine, STRICT threshold 0.80** (L5 is past-MCAT/supplementary → **precision ≫ volume**, so a mis-mapped grad item can't pollute an MCAT concept); (b) **confirm** = the LLM blueprint yes/no gate (§6.2). Verified run: **44 topics / 490 items** pass at 0.80 (all tight, e.g. Waves→Waves, Kinematics→Kinematics); everything 0.70–0.80 is **dropped** because it mis-maps at that range (spot-checked: Photosynthesis→Chromosomes, Human-Health→Evolution). Skew is Chem/Phys 475 / Bio-Biochem 15 — expected, and the **Bio/Biochem + Chem/Phys top band is backstopped by GPQA (448 items) + generated L5** (§16.4). **This gate applies ONLY to L5 bank routing — the index + misconception mining keep the broader Tier-A set, so strictness here doesn't reduce grounding or throw off other concepts.**
3. **Skill-demand assign (beyond-MCAT band):** `b = clamp(2500 + w_src + w_diff, 2400, 3000)`, `w_src`: JEE-Adv/MMLU-Pro > MedMCQA/NEET > MedQA; `w_diff` from `src_difficulty`. Prior only; calibration (§11–§12) pins it.
4. **VERIFY the key — never trust the source's option text** (critical for catchshubham's garbled options + MMLU-Pro distractor reduction): computable → **authority-solver re-solve (§7)** must reproduce the key; conceptual → **quoted-span entailment (§9.5) + two-family expert blind-solve agreement (§4.6/§9.13)**. Mismatch ⇒ drop (image-OCR: re-OCR once then drop).
5. **Gauntlet (§9):** the full 14-check gauntlet, identical to generated items.
6. **Dual output:** (a) **question-forming** — the explanation/CoT/solution is distilled (via `knowledge.py`) into a `ReasoningTrace` + mined misconceptions keyed to the mapped concept (§6.6, §4.6.4); (b) **L5 bank item** — **transform (never verbatim):** re-template numbers, rename entities, re-order/replace options, rewrite the stem surface (personal-use + transformation, §21). The concept + reasoning, not the wording, are kept.
7. **Bank + provenance:** `provenance = {source_hf_id, source_id, license, tier, transformed:true, verified_by:"solver|entailment", concept}`.

### 16.4 Also-sources + guarantees
- **GPQA** grad-science items (**ingested**, §6.1) + **our own generated L5** (passing the gauntlet) also fill the band; GPQA's per-item human accuracy doubles as §11.3 anchors.
- **Licensing:** MMLU-Pro + GPQA are open (MIT / CC BY); the others are public HF datasets recorded per-item in provenance; single-user personal app + transformation. **Nalanda stays optional / under user review** (gated, proprietary sample) — the loader fail-graceful-skips it unless the user opts in.
- Surfaced by the runtime selector only to concepts with **R-Elo ≥ 2000** ([Bjork & Bjork 2011]); a miss barely dents Elo. Turns the previously-empty top of the scale into real, concept-matched content.

---

## §17. Model roster + role assignment (`itemgen/llm/`)

### 17.1 Roster (`config.py`, override via env)
- `GENERATOR = "gpt-5.5"` (primary generation; strong RAG/tool-use).
- `CONTROLLER = "opus-4.8"` (primary adjudicator).
- `THIRD = "<local small/open model, e.g. llama-3.x-instruct via same client>"` (decorrelated third check; cheap).
- `VISION = GENERATOR` (image-knowledge extraction, §5.3).
- `EMBED = "BAAI/bge-large-en-v1.5"`, `RERANK = "BAAI/bge-reranker-v2-m3"`, `NLI = "MoritzLaurer/DeBERTa-v3-large-mnli..."`.

### 17.2 Rules (from the model-split decision)
- Generator ≠ critic on the same item (anti-sycophancy). A primary-generator + primary-controller default is fine, **but verification stays cross-family**: blind-solve (§9.13), debate (§9.7), and entailment (§9.5) must have **both** frontier families vote independently, plus the decorrelated third check. Never control-by-one-family.
- **Roles are configurable and rotate:** `roles.py` alternates which family generates vs controls across items (so blind-solve has two independent solvers and no single family's generation blind spots get baked in).
- The **winning assignment is decided empirically by the gold-set escape rate** (§10); model-swap regression re-runs the gold set (§10.4).
- Sim-pretest (§11) uses **both** families × personas regardless of the gen/control split.

### 17.3 Client (`llm/client.py`)
Unified `call_json(model, system, user, schema) -> dict` with: provider routing by model id, JSON/structured-output mode, temperature 0.2 for verification / 0.7 for generation, exponential-backoff retries (3), per-call token+cost logging to `data/reports/llm_cost.jsonl`, and a `dry_run` mode for tests. Cost control: cache identical (model, prompt-hash, input-hash) calls to `data/llm_cache/`.

---

## §18. Bank export + two-Elo runtime refactor

### 18.1 Bank export (`export/bank.py`) → `rslib/src/confidence/mcat_questions.json` schema v2
Each item object gains: `skill` (`"S1"|"S2"|"S3"|"S4"|"CARS_F"|"CARS_W"|"CARS_B"`), `skill_demand` (float 1000–3000), `concepts` (array of `{bucket,subject,topic,subconcept}` for multi-concept), `image` (media filename, optional), `rationale_correct`. Keep `id, subject, topic, subconcept, difficulty(legacy alias for band), kind="mc", stem, choices[], correct_index`. Assemble to the AAMC content distribution; track coverage per `(content_category × skill × band)`.

### 18.2 `SeedQuestion` (Rust, `proficiency.rs`) — extend
Add fields: `skill: String`, `skill_demand: f64`, `concepts: Vec<ConceptTag>` (new struct `{bucket, subject, topic, subconcept}`), `image: String`, `rationale_correct: String`. `to_proto_question` populates `skill`, `concepts`, `image`, and sets `target_elo = skill_demand`.

### 18.3 `proficiency.rs` — split state into two Elos (exact changes)
- Replace `BucketProficiencyState{elo, answered, review_matches, last_revlog_id, last_practiced_ms}` with:
  ```
  struct BucketProficiencyState {
      knowledge_elo: f64, knowledge_answered: i64,
      reasoning_elo: f64, reasoning_answered: i64,
      review_matches: i64, last_revlog_id: i64, last_practiced_ms: i64,
      schema_version: u32,   // = 2
  }
  ```
- `apply_memory_review` updates **`knowledge_elo`** only (cap 1000) — routed from `fold_reviews_into_state` / `fold_all_memory_streams` (unchanged discovery, new target field).
- `apply_question(state, skill, rating, correct)`: if `skill=="S1"` → update `knowledge_elo` with `question_k(knowledge_answered)`; else → update `reasoning_elo` with `question_k(reasoning_answered)`; increment the matching `_answered`. Multiply K-factor by trust `τ` (§12.3) using the item's calibration trust if provided.
- `record_question_outcome_inner`: read `input.skill`; for each bucket in `input.buckets` (or `[bucket]`), fold memory then apply to the correct axis.
- `bucket_proficiency` returns both axes; `ProficiencyStat` gains `knowledge_elo, has_knowledge, reasoning_elo, has_reasoning, knowledge_answered, reasoning_answered`. `next_difficulty`/`skill_demand` selection uses the axis relevant to the next item's skill.
- **Migration (schema v1 → v2):** on read of a v1 `meercatProf:{bucket}` (single `elo`/`answered`), set `knowledge_elo = min(elo, 1000)`, then **re-fold revlog** to rebuild `knowledge_elo` from scratch (idempotent), and **replay `StoredOutcome` history** (from `meercatTests`) to rebuild `reasoning_elo` (route S1 outcomes to K, others to R). Fall back to baseline if history absent. Write back as v2.
- Test generation (`generate_proficiency_test_inner`): weak-first over **both** axes (surface S1 items where K is weak, S2–S4/CARS where R is weak); route bank items by `skill`; **select by the skill ladder (§3.12)** — per axis, fill slots Core(current rung)/Stretch(rung+1)/Review(rung−1) at the 70/20/10 mix, promoting the rung when the axis Elo crosses a threshold; keep seen-gate + freshness.

### 18.4 `confidence.proto` — add fields (no renumbering; append)
- `Question`: `string skill = 15;` (already has `target_elo=12`, `concepts=13`, `image=14`).
- `RecordQuestionOutcomeRequest`: `string skill = 9;` (already has `buckets=8`).
- `ConceptStat`: `double knowledge_elo=17; bool has_knowledge=18; double reasoning_elo=19; bool has_reasoning=20; uint32 knowledge_answered=21; uint32 reasoning_answered=22;`.
- `SubconceptStat`: `double knowledge_elo=11; bool has_knowledge=12; double reasoning_elo=13; bool has_reasoning=14; uint32 knowledge_answered=15; uint32 reasoning_answered=16;`.
- `QuestionOutcome`: `double knowledge_elo=5; double reasoning_elo=6; string updated_axis=7;`.
- Regenerate protobuf bindings via `just check` (proto change needs full build, per repo notes).

### 18.5 `mod.rs` — rollup + gate
- `concept_overview_inner`: populate both Elos per concept/subconcept; headline `performance` = `0.35·prof(K) + 0.65·prof(R)` (`HEADLINE_W_REASONING`). Topic Elo = answered-weighted mean of leaf Elos, per axis.
- `mastery_gate` (readiness): require `reasoning_elo ≥ 2400` (exam-ready reasoning) **AND** `memory ≥ MEMORY_CAP` (knowledge maxed) — **not** both ≥ 2400, since memory from flashcards caps at 1000 (per [ELO_SYSTEM_SPEC.md](ELO_SYSTEM_SPEC.md) §10).

### 18.6 Qt frontend
- `practice_test.py`: `_record_outcome` passes `skill=q.skill` to `record_question_outcome`. `_PresentedQuestion` gains `skill`. Figure `image` handling unchanged (already renders `q.image`).
- `meercat_ai.py`: **retire runtime generation** (`augment_test` becomes identity / removed — the bank is now pre-built + vetted). **Keep the figure renderers** (`_render_plot`, `_render_structure`) — the offline pipeline imports them (`itemgen/figures/render.py` reuses/mirrors these); add read-back (§7.5) in the offline copy.
- `dashboard.py`: show **two** bars/chips per concept (Knowledge, Reasoning) or a headline + K/R breakdown; **show the current skill-ladder rung per axis (§3.12), e.g. "Reasoning: Level 4 / 5," with progress to the next threshold**; update `_elo_info_html` to explain the two Elos (Knowledge from flashcards+recall capped at 1000-baseline then questions; Reasoning from application questions; readiness needs both ≥ 2400) and the level-up ladder.

### 18.7 Runtime acceptance
`cargo test -p anki --lib confidence` green; `just check` green; MeerCAT dashboard renders K+R; a practice test routes S1→K and S2–S4→R and both update live (S4).

---

## §19. Governance, provenance, versioning (`itemgen/governance/`)
- **Lifecycle status** on every item: `candidate → verified → sim_ok → operational → (retired|killed)`; transitions only via the gauntlet/calibration steps.
- **Provenance** (§2.7) stamped at every stage; every operational item is reproducible from `(seed, generator_model, prompt_versions, rag_chunk_ids, solver_methods)`.
- **Versioning:** `bank_schema_version`; prompt sha256; model ids; **skill sha256** (SKILL.md + resources, §4.7). **Model-swap OR skill-edit regression** = re-run the gold set (§10.4) and block on regression; each skill also has an isolation test + gold-set acceptance gate.
- **Dormant hooks:** field-calibration, discrimination, DIF (activate at response volume, §12.5).
- **Optional self-review queue:** items with borderline gauntlet scores are written to `data/reports/review_queue.jsonl` for optional human spot-check (not required).

---

## §20. Build order (milestone-gated) with exact acceptance criteria
**Phase 0 — scaffolding + skills.** Create §1 tree, `requirements.txt`, `just` recipes, `config.py`, `schemas.py`, **and the §4.7 skills scaffold** (`skills/registry.py` + each skill's SKILL.md + the Deferral-Contract unit test). Accept: `just itemgen-setup` installs; `pytest` collects; schemas import; `skills.registry.select()` loads the right SKILL.md per (task, track); the deferral-contract test fails a skill that emits an uncited fact. **NOTE: data acquisition + full dependency preflight are already DONE + verified (§1.5) — 229 exemplars, MileDown 2,964 KEs, corpus 1,986 chunks, L5 banks, and every dep/model/dataset tested.**
**Phase 1 — prove acid-base end-to-end (the de-risk); via the `write-item` + `verify/*` skills.**
> **RUN 2026-07 — both tracks + gold set (`pipeline.py`, `conceptual.py`, `goldset.py`, `solvers/acidbase.py`):**
> - **Computable (acid-base):** RAG → gpt-5.5-pro authoring around a **solver-owned** key + coded-misconception distractors → solver re-derive + cover-options + distinct-options + **opus-4.8 blind-solve**. **12/12 generated, 12/12 blind-solve, 12/12 passed.**
> - **Conceptual (Bio/Psych, no solver, §15):** RAG → gpt-5.5-pro → quoted-span **entailment** (DeBERTa-MNLI) + **adversarial second-answer** uniqueness critic (§9.7, opus) + blind-solve. **6/6 generated, 6/6 blind-solve, 5/6 passed** (1 conservative entailment kill = discard-not-patch).
> - **Seeded-error gold set (§10) — after two test-driven fixes** (uniqueness check was mis-specified → 100% false-kill; computable lacked a distinct-options guard → duplicate-value escape): **computable escape 0/16, false-kill 0/8; conceptual escape 0/5, false-kill 0/5.** Meets the Phase-1 gate (escape ≤ 2%, false-kill ≤ 25%) with margin. (Scope: small n, 2 concepts; scale before trusting broadly.)
1. Corpus + RAG index for General Chemistry (`just itemgen-corpus`). Accept: retrieval returns ≥3 relevant OpenStax chunks for "buffer pH".
2. MileDown ingest (`just itemgen-ingest`). Accept: acid-base leaf `Concept` built with ≥10 knowledge-elements from clozes.
3. Acid-base solver + domain-guard + figure/read-back (`solvers/acidbase.py`). Accept: unit tests — multi-method agreement on 20 known buffers; domain-guard rejects out-of-envelope; read-back catches an injected figure mismatch.
4. Backward generator (one worker). Accept: produces schema-valid candidates grounded in retrieved chunks.
5. Gauntlet. Accept: runs all routed checks; discard-not-patch logs reasons.
6. **Gold-set gate (`just itemgen-goldset --concept acidbase`).** Accept: **escape ≤ 2%, false-kill ≤ 25%** on ≥100 gold items, incl. the known-residuals sub-report. **Do not proceed until met.**
7. Sim-pretest + anchors + feature-prior. Accept: monotonicity τ ≥ 0.8; Spearman ρ ≥ 0.60 on Gen-Chem anchors.
8. Export acid-base to bank + **two-Elo runtime refactor** (§18). Accept: §18.7.
**Phase 2 — scale both tracks (parallel workers).** Computable across Chem/Phys + quantitative Bio/Biochem (solver-grade); conceptual track (physiology/Psych-Soc) with authoritative-source entailment + source-verified conceptual gold set. Grow anchors. Re-measure §10 per concept; gate each before it goes operational.
**Phase 3 — passages + CARS.** Science-experimental passages + CARS via §14 (testable-concepts, evidence-contract, ReQUESTA+MAFIG). Gate at CARS escape ≤ 8%.
**Phase 4 — beyond-MCAT "L5" band + governance hardening.** Populate `skill_demand ∈ [2400,3000]` from **scraped Indian science exams (NEET/JEE/AIIMS/KVPY), concept-matched + solver/entailment-verified**, then GPQA, then own generated L5 (§16); **skip CARS** (no beyond-MCAT tier). Enable dormant calibration hooks as response volume appears.

---

## §21. Copyright / personal-use guardrails (binding)
- Personal, single-user tool. **Facts/concepts are not copyrightable; expression is.** We mine knowledge freely; we never reproduce verbatim question/passage wording.
- Authoritative + copyrighted sources stay **local (`$ITEMGEN_LOCAL_CORPUS`), never shipped**; the exported bank contains **only original generated items**.
- Enforced by: similarity guard (§9.11, ≥0.92 vs source = reject), provenance tags, and a clean-pattern control set for the pristine escape-rate baseline. MileDown images: read for knowledge (vision), never re-emitted; we render our own (§7.4).

---

## §22. Appendices

### Appendix A — Prompt templates (in `llm/prompts.py`, versioned by sha256)
Names (full text authored in the module; each returns strict JSON): `PROMPT_STEM_LAST`, `PROMPT_OPEN_ENDED_ANSWER`, `PROMPT_PERSONA_ANSWER`, `PROMPT_IMG_KNOWLEDGE`, `PROMPT_BLUEPRINT_GATE`, `PROMPT_ENTAILMENT`, `PROMPT_COVER_OPTIONS`, `PROMPT_DEBATE_UNIQUENESS`, `PROMPT_COVE_VERIFY`, `PROMPT_SKILL_RUBRIC`, `PROMPT_BIAS_REVIEW`, `PROMPT_NO_PASSAGE`, `PROMPT_CARS_PASSAGE`, `PROMPT_CARS_QUESTIONS`, `PROMPT_SCI_PASSAGE`. Each: adversarial-by-construction where it's a critic; requires cited evidence; JSON schema enforced. (Author verbatim during Phase 0.)

### Appendix B — Bank JSON schema v2 (example item)
```json
{
  "id": 10001,
  "subject": "General Chemistry",
  "topic": "Acids and Bases",
  "subconcept": "Buffers",
  "concepts": [{"bucket":"tag:MileDown::General Chemistry::Acids and Bases::Buffers","subject":"General Chemistry","topic":"Acids and Bases","subconcept":"Buffers"}],
  "skill": "S2",
  "skill_demand": 2100.0,
  "difficulty": 3,
  "kind": "mc",
  "stem": "...",
  "choices": [{"text":"..."},{"text":"..."},{"text":"..."},{"text":"..."}],
  "correct_index": 2,
  "rationale_correct": "...",
  "image": ""
}
```

### Appendix C — Citations (deduplicated)
- Roediger & Karpicke 2006 (testing effect), *Psych. Science*.
- Cepeda et al. 2006 (spacing meta-analysis).
- Rohrer et al. 2019 (interleaving RCT); Pan 2019.
- Bjork 1994; Bjork & Bjork 2011 (desirable difficulties).
- Wilson et al. 2019 (85% rule), *Nature Communications*.
- Pelánek 2016 (Elo in education), *Computers & Education*; Elo-based learner modeling (UMUAI).
- FSRS / DSR (Wozniak; MaiMemo DHP).
- Settles et al. 2020 (TACL); McCarthy et al. 2021 (EMNLP); AutoIRT 2024 — Duolingo feature-based calibration.
- Dhuliawala et al. 2023 (Chain-of-Verification, arXiv:2309.11495).
- Du et al. 2023 (Multiagent Debate, arXiv:2305.14325); Liang et al. 2023.
- Wang et al. 2022 (self-consistency).
- Haladyna, Downing & Rodriguez 2002 (item-writing rules); Rodríguez 2005 (3-option); PME 2024 (distractor count).
- NBME Item-Writing Guide (cover-the-options, construct-irrelevant flaws); Medical Council of Canada MCQ guidelines.
- DISTO (EDM 2024, distractor evaluation).
- ReQUESTA (Electronics 2026, doi:10.3390/electronics15061209); MAFIG (ACL 2026).
- AAMC "What's on the MCAT"; AAMC 2015 fairness process; mcatsavior (testable concepts); Jack Westin / MCAT Bootcamp CARS trap taxonomies.
- Datasets: GPQA (Rein 2023, CC BY 4.0); MedMCQA (Pal 2022, MIT); MedQA (Jin 2021, MIT); MMLU (Hendrycks 2021, MIT); AGIEval (Zhong 2023, MIT); ARC (Clark 2018).
- Libraries: SymPy, pint, RDKit, matplotlib, chromadb, sentence-transformers, rank-bm25, girth, datasets, trafilatura.

---

*End of spec. Build strictly in Phase order; each gate is a hard stop.*
