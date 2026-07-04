# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""AI-authored, Elo-targeted practice questions (MeerCAT).

An optional enhancement layered on top of the baseline bank. Once a concept has
a real Elo (objective questions answered), a low-cost OpenAI text model writes
items targeted at the concept's level, grounded strictly in that concept's
already-seen flashcard content: application/transfer wording, never verbatim,
and never requiring a fact the flashcards didn't teach.

Two hard rules, both enforced here:

  * Figures are NEVER AI-drawn. The model emits a typed *spec* (data points,
    a SMILES string, ...) and a validated scientific renderer (matplotlib /
    RDKit) draws it deterministically. An item is DROPPED (fail-closed) rather
    than shown with a possibly-wrong image — 2026 benchmarks show text-to-image
    models get labels, structures, and counts subtly wrong.
  * Multi-concept (integrated) items may only fuse concepts that genuinely
    co-occur on the MCAT (a subject-cluster compatibility gate); the single
    outcome updates every tagged concept.

Everything degrades gracefully. No API key, a missing optional dependency, an
offline call, or any error at all falls back to the baseline bank so the
practice loop never breaks.

Config keys (all synced like any other config):
  * ``meercatOpenaiKey``   — OpenAI API key (empty => AI disabled).
  * ``meercatOpenaiModel`` — text model id (default below; configurable).
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from typing import Any

from anki import confidence_pb2
from anki.notes import NoteId

# --- Configuration -----------------------------------------------------------

_KEY_CONFIG = "meercatOpenaiKey"
_MODEL_CONFIG = "meercatOpenaiModel"
# A low-cost text model is plenty for MCQs and figure specs (both are cheap
# text). Configurable via `meercatOpenaiModel`.
_DEFAULT_MODEL = "gpt-4o-mini"

# Fraction of items that should be realistic multi-concept (integrated) fusions.
_MULTI_CONCEPT_RATE = 0.18
# How many seen flashcards to ground each concept's generation in.
_GROUNDING_CARDS = 10

# MCAT integration clusters: a multi-concept pairing is allowed only when both
# subjects sit in the same cluster. Biochem / Orgo / Biology are the bridges;
# Psych/Soc only fuses within itself (+ nervous-system Biology). Names are
# matched case/space-insensitively against the deck's subject tags.
_CLUSTERS: list[set[str]] = [
    {
        "physics",
        "general chemistry",
        "gen chem",
        "chemistry",
        "organic chemistry",
        "orgo",
        "biochemistry",
        "biochem",
    },
    {
        "biology",
        "biochemistry",
        "biochem",
        "organic chemistry",
        "orgo",
        "general chemistry",
        "gen chem",
        "chemistry",
    },
    {"psychology", "sociology", "psych", "soc", "biology"},
]


@dataclass
class _ConceptInfo:
    """A studied concept the AI may target, with its rollup stats."""

    bucket: str
    subject: str
    topic: str
    subconcept: str
    elo: float
    answered: int
    has_elo: bool


# --- Public API --------------------------------------------------------------


def ai_available(col: Any) -> bool:
    """True when an API key is set and the OpenAI client can be imported."""
    return bool(_api_key(col)) and _import_openai() is not None


@dataclass
class _AugmentCtx:
    """Shared state for one augmentation pass over a baseline test."""

    col: Any
    client: Any
    model: str
    by_bucket: dict[str, _ConceptInfo]
    ai_pool: list[_ConceptInfo]
    multi_budget: int
    used_multi: int = 0


def augment_test(mw: Any, baseline: Any, max_questions: int) -> Any:
    """Retired: runtime AI generation is disabled.

    Questions now come from the offline, adversarially-vetted item bank (see
    itemgen/). Serving un-vetted, click-time-generated items is exactly the
    failure mode that pipeline exists to prevent, so this returns the baseline
    (bank) test unchanged. The deterministic figure renderers below are kept and
    reused by the offline pipeline; the legacy generation helpers are retained
    only as reference and are no longer invoked at runtime.
    """
    del mw, max_questions  # unused: runtime generation retired
    return baseline


def _build_context(col: Any, max_questions: int) -> _AugmentCtx | None:
    """Gather the studied concepts and AI pool, or None if nothing is testable."""
    concepts = _studied_concepts(col)
    # Only concepts with a real (question-driven) Elo get AI items; memory-only
    # concepts keep the baseline bank until they've been tested.
    ai_pool = [c for c in concepts if c.has_elo and c.answered > 0]
    if not ai_pool:
        return None
    return _AugmentCtx(
        col=col,
        client=_client(col),
        model=_model(col),
        by_bucket={c.bucket: c for c in concepts},
        ai_pool=ai_pool,
        multi_budget=max(1, int(round(max_questions * _MULTI_CONCEPT_RATE))),
    )


def _augment_or_keep(ctx: _AugmentCtx, q: Any) -> Any:
    """Replace one baseline item with an AI item, or keep it (fail-closed)."""
    info = ctx.by_bucket.get(q.bucket)
    if info is None or not info.has_elo or info.answered <= 0:
        return q  # untested concept: baseline bank stays
    partners = _maybe_partner(ctx, info)
    ai_q = _generate_item(ctx.col, ctx.client, ctx.model, info, partners, q.target_elo)
    if ai_q is None:
        return q  # generation/validation failed: baseline stays
    if partners:
        ctx.used_multi += 1
    return ai_q


def _maybe_partner(ctx: _AugmentCtx, info: _ConceptInfo) -> list[_ConceptInfo]:
    """Occasionally pick a compatible partner concept for an integrated item."""
    if ctx.used_multi >= ctx.multi_budget:
        return []
    if random.random() >= _MULTI_CONCEPT_RATE:
        return []
    partner = _pick_partner(info, ctx.ai_pool)
    return [partner] if partner is not None else []


# --- Concept + grounding helpers --------------------------------------------


def _studied_concepts(col: Any) -> list[_ConceptInfo]:
    """Flatten the backend overview into per-sub-concept info."""
    out: list[_ConceptInfo] = []
    resp = col._backend.concept_overview()
    for cs in resp.concepts:
        for sub in cs.subconcepts:
            out.append(
                _ConceptInfo(
                    bucket=sub.bucket,
                    subject=cs.subject,
                    topic=cs.topic,
                    subconcept=sub.name,
                    elo=sub.elo,
                    answered=sub.questions_answered,
                    has_elo=sub.has_elo,
                )
            )
    return out


def _seen_card_texts(col: Any, bucket: str, limit: int = _GROUNDING_CARDS) -> list[str]:
    """Plain-text content of already-seen flashcards for a concept.

    Only cards with at least one review are included, so generation is grounded
    strictly in material the student has actually studied.
    """
    tag = bucket[4:] if bucket.startswith("tag:") else bucket
    pattern = f"% {tag} %"
    try:
        nids = col.db.list(
            "SELECT DISTINCT n.id FROM notes n "
            "JOIN cards c ON c.nid = n.id "
            "JOIN revlog r ON r.cid = c.id "
            "WHERE r.type IN (0,1,2,3) AND (' ' || n.tags || ' ') LIKE ? "
            "LIMIT ?",
            pattern,
            limit,
        )
    except Exception:
        return []
    texts: list[str] = []
    for nid in nids:
        try:
            note = col.get_note(NoteId(nid))
        except Exception:
            continue
        parts = [_strip_html(f) for f in note.fields]
        text = " — ".join(p for p in parts if p.strip())
        if text.strip():
            texts.append(text.strip())
    return texts


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(s: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", s)).strip()


def _normalize(s: str) -> str:
    return _WS_RE.sub(" ", s.replace("_", " ").replace("-", " ")).strip().lower()


def _compatible(subject_a: str, subject_b: str) -> bool:
    """Whether two subjects may appear together on a realistic integrated item."""
    a, b = _normalize(subject_a), _normalize(subject_b)
    if a == b:
        return True
    return any(a in cluster and b in cluster for cluster in _CLUSTERS)


def _pick_partner(
    primary: _ConceptInfo, pool: list[_ConceptInfo]
) -> _ConceptInfo | None:
    """A compatible, distinct, already-tested partner concept for fusion."""
    candidates = [
        c
        for c in pool
        if c.bucket != primary.bucket and _compatible(primary.subject, c.subject)
    ]
    if not candidates:
        return None
    return random.choice(candidates)


# --- OpenAI plumbing ---------------------------------------------------------


def _api_key(col: Any) -> str:
    try:
        return str(col.get_config(_KEY_CONFIG, "") or "").strip()
    except Exception:
        return ""


def _model(col: Any) -> str:
    try:
        return str(col.get_config(_MODEL_CONFIG, "") or "").strip() or _DEFAULT_MODEL
    except Exception:
        return _DEFAULT_MODEL


def _import_openai() -> Any:
    try:
        import openai  # type: ignore[import-not-found]

        return openai
    except Exception:
        return None


def _client(col: Any) -> Any:
    openai = _import_openai()
    if openai is None:
        return None
    try:
        return openai.OpenAI(api_key=_api_key(col))
    except Exception:
        return None


def _chat_json(
    client: Any, model: str, system: str, user: str
) -> dict[str, Any] | None:
    """One JSON-only chat completion, or None on any failure."""
    if client is None:
        return None
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            temperature=0.6,
        )
        content = resp.choices[0].message.content
        if not content:
            return None
        data = json.loads(content)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


# --- Generation --------------------------------------------------------------

_SYSTEM = (
    "You are an expert MCAT item writer. Write ONE multiple-choice question with "
    "exactly four options and exactly one correct answer. The question must test "
    "APPLICATION or analysis of the provided flashcard content in a NOVEL "
    "scenario — never quote the flashcards verbatim, and never require any fact "
    "not covered by them. Distractors must be plausible but clearly wrong. "
    "Calibrate difficulty to the target rating on a 1000-3000 scale (1000 = "
    "basic recall, 2400 = MCAT-ready application, 2600 = hardest). If (and only "
    "if) a figure is essential, include a typed figure spec that a deterministic "
    "renderer can draw exactly; never describe an image in prose. Respond with a "
    "single JSON object."
)

_SCHEMA_HINT = (
    'Return JSON: {"stem": str, "choices": [str, str, str, str], '
    '"correct_index": int (0-3), "figure": null OR '
    '{"kind": "plot", "data": {"title": str, "x_label": str, "y_label": str, '
    '"series": [{"label": str, "x": [num...], "y": [num...]}]}} OR '
    '{"kind": "structure", "data": {"smiles": str, "caption": str}}}. '
    "Only include a figure when the question truly requires reading it, and make "
    "the correct answer derivable from the figure's own data."
)


def _generate_item(
    col: Any,
    client: Any,
    model: str,
    primary: _ConceptInfo,
    partners: list[_ConceptInfo],
    target_elo: float,
) -> Any:
    """Generate one grounded AI Question, or None to fall back to the baseline."""
    concepts = [primary, *partners]
    grounding: list[str] = []
    for c in concepts:
        grounding.extend(
            f"[{c.topic} / {c.subconcept}] {t}" for t in _seen_card_texts(col, c.bucket)
        )
    if not grounding:
        return None  # nothing seen to ground on

    rating = target_elo if target_elo and target_elo > 0 else max(primary.elo, 1000.0)
    concept_list = "; ".join(
        f"{c.subject} > {c.topic} > {c.subconcept}" for c in concepts
    )
    integrated = (
        "\nThis is an INTEGRATED question that must genuinely require ALL of the "
        "listed concepts together (as a real MCAT passage would). If you cannot "
        'write a realistic integrated item, respond with {"stem": ""}.'
        if partners
        else ""
    )
    user = (
        f"Target concept(s): {concept_list}.\n"
        f"Target difficulty rating: {int(rating)} (1000-3000 scale).{integrated}\n\n"
        "Flashcard content the student has studied (ground the question ONLY in "
        "this; do not require anything else):\n- "
        + "\n- ".join(grounding[: _GROUNDING_CARDS * 2])
        + "\n\n"
        + _SCHEMA_HINT
    )
    data = _chat_json(client, model, _SYSTEM, user)
    if not _valid_item(data):
        return None
    assert data is not None

    image = ""
    figure = data.get("figure")
    if figure:
        image = _render_figure(col, figure) or ""
        if not image:
            # Fail-closed: a figure was required but couldn't be rendered
            # correctly, so drop the item rather than show a wrong/absent image.
            return None

    proto_concepts = [
        confidence_pb2.QuestionConcept(
            bucket=c.bucket, subject=c.subject, topic=c.topic, subconcept=c.subconcept
        )
        for c in concepts
    ]
    choices = [confidence_pb2.Choice(text=str(t)) for t in data["choices"]]
    return confidence_pb2.Question(
        id=random.getrandbits(52),
        bucket=primary.bucket,
        subject=primary.subject,
        topic=primary.topic,
        subconcept=primary.subconcept,
        difficulty=0,
        stem=str(data["stem"]),
        choices=choices,
        correct_index=int(data["correct_index"]),
        target_elo=float(rating),
        concepts=proto_concepts,
        image=image,
        skill="S2",
        k_options=len(choices),
    )


def _valid_item(data: dict[str, Any] | None) -> bool:
    if not data:
        return False
    stem = data.get("stem")
    choices = data.get("choices")
    idx = data.get("correct_index")
    if not isinstance(stem, str) or not stem.strip():
        return False
    if not isinstance(choices, list) or len(choices) != 4:
        return False
    if not all(isinstance(c, str) and c.strip() for c in choices):
        return False
    if not isinstance(idx, int) or not 0 <= idx < 4:
        return False
    return True


# --- Deterministic figure rendering (fail-closed) ---------------------------


def _render_figure(col: Any, figure: dict[str, Any]) -> str | None:
    """Render a typed figure spec to a media file, or None if it can't be drawn
    provably correctly. Never returns a possibly-wrong image."""
    try:
        kind = str(figure.get("kind", ""))
        data = figure.get("data") or {}
        if not isinstance(data, dict):
            return None
        if kind == "plot":
            png = _render_plot(data)
        elif kind == "structure":
            png = _render_structure(data)
        else:
            return None
        if not png:
            return None
        name = f"meercat-fig-{random.getrandbits(48):x}.png"
        return col.media.write_data(name, png)
    except Exception:
        return None


def _render_plot(data: dict[str, Any]) -> bytes | None:
    """Draw a data plot from explicit series with matplotlib (exact by
    construction). Requires labeled axes and at least one non-empty series."""
    try:
        import matplotlib  # type: ignore[import-not-found]

        matplotlib.use("Agg")
        import io

        import matplotlib.pyplot as plt  # type: ignore[import-not-found]
    except Exception:
        return None

    series = data.get("series")
    x_label = data.get("x_label")
    y_label = data.get("y_label")
    if not isinstance(series, list) or not series:
        return None
    if not (isinstance(x_label, str) and x_label.strip()):
        return None
    if not (isinstance(y_label, str) and y_label.strip()):
        return None

    fig, ax = plt.subplots(figsize=(5.2, 3.6), dpi=140)
    drew = False
    for s in series:
        if not isinstance(s, dict):
            continue
        xs, ys = s.get("x"), s.get("y")
        if (
            not _numeric_list(xs)
            or not _numeric_list(ys)
            or len(xs) != len(ys)
            or not xs
        ):
            continue
        ax.plot(xs, ys, marker="o", label=str(s.get("label", "")))
        drew = True
    if not drew:
        plt.close(fig)
        return None

    ax.set_xlabel(str(x_label))
    ax.set_ylabel(str(y_label))
    title = data.get("title")
    if isinstance(title, str) and title.strip():
        ax.set_title(title)
    if any(isinstance(s, dict) and s.get("label") for s in series):
        ax.legend()
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _render_structure(data: dict[str, Any]) -> bytes | None:
    """Draw a chemical structure from SMILES with RDKit (chemically exact).
    Returns None unless the SMILES parses to a valid molecule."""
    smiles = data.get("smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    try:
        from rdkit import Chem  # type: ignore[import-not-found]
        from rdkit.Chem import Draw  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None  # invalid structure => fail-closed
        img = Draw.MolToImage(mol, size=(420, 320))
        import io

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def _numeric_list(v: Any) -> bool:
    return (
        isinstance(v, list)
        and bool(v)
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
    )
