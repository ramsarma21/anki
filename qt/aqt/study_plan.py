"""MeerCAT adaptive study plan.

Turns the student's profile (exam date, target/current score) plus their live
proficiency into a per-day plan: a focus subject (fixed rotation at first, then
weakness-weighted), the weakest subtopics to hit, and a two-stage day
(flashcards -> mini-test). Intensity scales with exam urgency. This module is
pure logic + collection config; the UI lives in dashboard.py / deckbrowser.py.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

PROFILE_KEY = "meercatProfile"
PLAN_KEY = "meercatPlan"
# Study-feature toggle for the interleaving ablation (Speedrun §8). When ON
# (default) a session mixes the focus subject's weak subtopics with spaced review
# from OTHER subjects (interleaving). Set False for the "feature off" ablation
# arm, which studies the focus subject in isolation (blocked practice).
INTERLEAVE_KEY = "meercatInterleave"
# AI on/off switch (Speedrun: "both apps run with AI off and still give a score").
# When False, the shared engine serves only human-curated items (no AI-generated
# ones); scores are unaffected because they come from the engine, not AI.
AI_ENABLED_KEY = "meercatAiEnabled"
# Marks the day + focus the current "MeerCAT Today" flashcard deck was built for,
# so re-entering the plan resumes that session instead of rebuilding it (a
# rebuild restarts the run and re-counts already-studied cards).
FLASH_SESSION_KEY = "meercatFlashSession"

MCAT_MIN, MCAT_MAX = 472, 528

# Cold-start focus order until enough answered questions to weight by weakness.
ROTATION = [
    "Biology",
    "Biochemistry",
    "General_Chemistry",
    "OChem",
    "Physics",
    "Behavioral",
    "CARS",
]

# CARS skill bucket -> its flashcard tag. CARS cards carry these hierarchical
# tags (so the tag-driven scheduler picks them up) while their memory folds into
# the cars:X bucket the CARS questions feed. Mirrors rslib CARS_CARD_TAGS.
CARS_CARD_TAGS = {
    "cars:foundations": "MileDown::CARS::Foundations_of_Comprehension",
    "cars:within": "MileDown::CARS::Reasoning_Within_the_Text",
    "cars:beyond": "MileDown::CARS::Reasoning_Beyond_the_Text",
}

# Questions answered before weakness-weighting replaces the fixed rotation.
_DATA_THRESHOLD = 20


# --- Profile ---------------------------------------------------------------

def get_profile(col: Any) -> dict | None:
    return col.get_config(PROFILE_KEY, None)


def has_profile(col: Any) -> bool:
    p = get_profile(col)
    return bool(p and p.get("exam_date") and p.get("desired_score"))


def save_profile(col: Any, exam_date: str, desired_score: int, current_score: int | None) -> None:
    now = int(time.time() * 1000)
    prof = get_profile(col) or {}
    prof.update(
        {
            "version": 1,
            "exam_date": exam_date,
            "desired_score": int(desired_score),
            "current_score": int(current_score) if current_score else None,
            "updated_at_ms": now,
        }
    )
    prof.setdefault("created_at_ms", now)
    col.set_config(PROFILE_KEY, prof)


def days_until(exam_date: str | None) -> int | None:
    if not exam_date:
        return None
    try:
        d = datetime.strptime(exam_date, "%Y-%m-%d").date()
        return max(0, (d - date.today()).days)
    except Exception:
        return None


# --- Score <-> Elo (tunable, heuristic) ------------------------------------

# Piecewise-linear anchors mapping the 472-528 MCAT scale onto the 1000-3000
# Elo scale. Heuristic (no real score<->Elo dataset yet); centralized here so it
# is trivial to recalibrate.
_ELO_ANCHORS = [(472, 1500), (500, 2000), (510, 2300), (515, 2450), (520, 2650), (528, 2900)]


def recommended_elo(desired_score: int | None) -> int:
    if not desired_score:
        return _ELO_ANCHORS[3][1]
    s = max(MCAT_MIN, min(MCAT_MAX, int(desired_score)))
    for (s0, e0), (s1, e1) in zip(_ELO_ANCHORS, _ELO_ANCHORS[1:]):
        if s <= s1:
            t = (s - s0) / (s1 - s0) if s1 != s0 else 0.0
            return round(e0 + t * (e1 - e0))
    return _ELO_ANCHORS[-1][1]


def projected_score(elo: float | None) -> int | None:
    """Inverse of recommended_elo: map an aggregate Elo back onto the 472-528
    MCAT scale via the same anchors. Returns None when there's no Elo yet, so the
    UI can abstain rather than fabricate a score. Clamped to the scale ends."""
    if elo is None:
        return None
    e = float(elo)
    if e <= _ELO_ANCHORS[0][1]:
        return _ELO_ANCHORS[0][0]
    if e >= _ELO_ANCHORS[-1][1]:
        return _ELO_ANCHORS[-1][0]
    for (s0, e0), (s1, e1) in zip(_ELO_ANCHORS, _ELO_ANCHORS[1:]):
        if e <= e1:
            t = (e - e0) / (e1 - e0) if e1 != e0 else 0.0
            return round(s0 + t * (s1 - s0))
    return _ELO_ANCHORS[-1][0]


# --- Urgency ---------------------------------------------------------------

@dataclass
class UrgencyTier:
    name: str
    focus_subjects: int   # subjects to focus per day
    flashcards: int       # focus flashcard target
    review_cards: int     # review flashcards from other subjects
    test_len: int         # mini-test length


def interleave_enabled(col: Any) -> bool:
    """Whether the interleaving study feature is on (default True). Turning this
    off is the ablation: sessions become blocked (focus subject only), so the
    experiment can attribute any effect to interleaving specifically."""
    val = col.get_config(INTERLEAVE_KEY, None)
    return True if val is None else bool(val)


def ai_enabled(col: Any) -> bool:
    """Whether AI-generated bank items are served (default True). Set False for
    the AI-OFF build: the app then draws only human-curated items and STILL gives
    a score (scores come from the engine, never from AI). Read by the shared Rust
    engine (see rslib generate_proficiency_test), so desktop and mobile behave
    identically with AI switched off."""
    val = col.get_config(AI_ENABLED_KEY, None)
    return True if val is None else bool(val)


def urgency_tier(days_left: int | None) -> UrgencyTier:
    if days_left is None:
        return UrgencyTier("steady", 1, 25, 10, 10)
    if days_left > 90:
        return UrgencyTier("early", 1, 20, 8, 10)
    if days_left > 30:
        return UrgencyTier("build", 1, 30, 15, 10)
    if days_left > 10:
        return UrgencyTier("push", 2, 40, 20, 12)
    return UrgencyTier("crunch", 3, 50, 30, 15)


# --- Overview helpers ------------------------------------------------------

def _overview(col: Any) -> Any | None:
    try:
        return col._backend.concept_overview()
    except Exception:
        return None


def current_aggregate_elo(overview: Any) -> float | None:
    """Questions-answered-weighted mean of concept Elos that have data."""
    if overview is None:
        return None
    num = den = 0.0
    for c in overview.concepts:
        if c.has_proficiency:
            w = max(1, c.questions_answered)
            num += c.elo * w
            den += w
    return (num / den) if den else None


def _subjects_present(col: Any, overview: Any) -> list[str]:
    seen = set()
    for s in ROTATION:  # keep a stable, sensible order
        seen.add(s.lower())
    if overview is not None:
        for c in overview.concepts:
            key = c.subject.strip().lower()
            if key and key not in seen:
                seen.add(key)
    # Always include the rotation subjects (they map to bank content + CARS).
    return ROTATION


def _subject_weakness(overview: Any) -> dict[str, float]:
    """subject(lower) -> weakness score (higher = weaker), from concept Elos.
    Subjects with lower average Elo are weaker; unmeasured subjects are neutral."""
    groups: dict[str, list[float]] = {}
    if overview is not None:
        for c in overview.concepts:
            if c.has_proficiency:
                groups.setdefault(c.subject.strip().lower(), []).append(c.elo)
    return {k: -(sum(v) / len(v)) for k, v in groups.items()}  # negate: lower Elo -> higher weakness


def weak_subtopics(col: Any, overview: Any, subject: str, limit: int = 4) -> list[str]:
    """Weakest-first subconcept tags for a subject (strips 'tag:'). Falls back to
    the subject topics themselves if no subconcept Elo yet."""
    key = subject.strip().lower()
    subs: list[tuple[float, str]] = []
    if overview is not None:
        for c in overview.concepts:
            if c.subject.strip().lower() != key:
                continue
            for s in c.subconcepts:
                if not s.has_elo:
                    continue  # only rank measured subtopics; else fall back to the whole subject
                # Content subtopics are 'tag:<tag>'; CARS skill subtopics
                # ('cars:X') map to their flashcard tag so the scheduler matches.
                if s.bucket.startswith("tag:"):
                    tag = s.bucket[4:]
                elif s.bucket in CARS_CARD_TAGS:
                    tag = CARS_CARD_TAGS[s.bucket]
                else:
                    continue
                subs.append((s.elo, tag))
    subs.sort(key=lambda t: t[0])   # weakest (lowest Elo) first
    return [tag for _, tag in subs[:limit]]


# --- Plan state (stages) ---------------------------------------------------

def _today_str() -> str:
    return date.today().isoformat()


@dataclass
class DayPlan:
    day_index: int
    stage: str                      # "flashcards" | "test" | "done"
    focus_subjects: list[str]
    weak_subtopics: dict[str, list[str]] = field(default_factory=dict)
    tier: UrgencyTier = field(default_factory=lambda: urgency_tier(None))
    days_left: int | None = None
    recommended_elo: int = 0
    current_elo: float | None = None
    # When the exam is near a day has several focus subjects, each run as its own
    # flashcards -> mini-test cycle. These describe the CURRENT cycle.
    current_focus: str = ""
    focus_index: int = 0
    focus_total: int = 1


def _pick_focus(col: Any, overview: Any, tier: UrgencyTier, plan: dict) -> list[str]:
    answered = 0
    if overview is not None:
        answered = sum(c.questions_answered for c in overview.concepts)
    subjects = _subjects_present(col, overview)
    n = max(1, tier.focus_subjects)
    if answered < _DATA_THRESHOLD:
        idx = int(plan.get("rotation_idx", 0))
        return [subjects[(idx + i) % len(subjects)] for i in range(n)]
    # Weakness-weighted: weakest subjects first, avoiding the immediately-previous
    # focus so coverage rotates, but very weak subjects still recur often.
    weakness = _subject_weakness(overview)
    prev = [s.lower() for s in plan.get("focus", [])]
    ranked = sorted(subjects, key=lambda s: (weakness.get(s.lower(), 0.0)), reverse=True)
    picked = [s for s in ranked if s.lower() not in prev][:n]
    if len(picked) < n:
        picked += [s for s in ranked if s not in picked][: n - len(picked)]
    return picked


def ensure_today_plan(col: Any, overview: Any = None) -> DayPlan | None:
    """Return today's plan, rolling over (advancing day + rotation) if the stored
    plan is from a previous day. Persists plan state. Pass a preloaded
    concept_overview to avoid a second backend round-trip."""
    if not has_profile(col):
        return None
    prof = get_profile(col)
    if overview is None:
        overview = _overview(col)
    days_left = days_until(prof.get("exam_date"))
    tier = urgency_tier(days_left)
    plan = col.get_config(PLAN_KEY, None) or {}

    if plan.get("date") != _today_str():
        # New day: advance rotation past yesterday's focus, reset stage + cycle.
        prev_focus = plan.get("focus", [])
        plan = {
            "date": _today_str(),
            "day_index": int(plan.get("day_index", 0)) + 1,
            "rotation_idx": int(plan.get("rotation_idx", 0)) + max(1, len(prev_focus)),
            "stage": "flashcards",
            "focus": [],
            "focus_index": 0,
        }
        plan["focus"] = _pick_focus(col, overview, tier, plan)
        col.set_config(PLAN_KEY, plan)

    # Ablation: with interleaving off, drop the cross-subject review cards so a
    # session is blocked practice on the focus subject alone.
    if not interleave_enabled(col):
        tier = replace(tier, review_cards=0)
    focus = plan.get("focus") or _pick_focus(col, overview, tier, plan)
    focus_index = int(plan.get("focus_index", 0))
    focus_index = max(0, min(focus_index, len(focus) - 1)) if focus else 0
    current_focus = focus[focus_index] if focus else ""
    weak = {s: weak_subtopics(col, overview, s) for s in focus}
    return DayPlan(
        day_index=int(plan.get("day_index", 1)),
        stage=plan.get("stage", "flashcards"),
        focus_subjects=focus,
        weak_subtopics=weak,
        tier=tier,
        days_left=days_left,
        recommended_elo=recommended_elo(prof.get("desired_score")),
        current_elo=current_aggregate_elo(overview),
        current_focus=current_focus,
        focus_index=focus_index,
        focus_total=len(focus),
    )


def set_stage(col: Any, stage: str) -> None:
    plan = col.get_config(PLAN_KEY, None) or {}
    plan["stage"] = stage
    if stage == "done":
        plan["completed_date"] = _today_str()
    col.set_config(PLAN_KEY, plan)


def advance_after_test(col: Any) -> None:
    """A mini-test just finished: move to the next focus subject's flashcards, or
    mark the whole day done if that was the last cycle. This is what splits a
    near-exam day into several flashcards -> mini-test cycles."""
    plan = col.get_config(PLAN_KEY, None) or {}
    focus = plan.get("focus", []) or []
    idx = int(plan.get("focus_index", 0))
    if idx + 1 < len(focus):
        plan["focus_index"] = idx + 1
        plan["stage"] = "flashcards"
    else:
        plan["stage"] = "done"
        plan["completed_date"] = _today_str()
    col.set_config(PLAN_KEY, plan)


# --- Flashcard session (resume vs rebuild) ---------------------------------

def mark_flashcards_started(col: Any, focus: str | None) -> None:
    """Record that today's flashcard filtered deck was just built for `focus`.

    Re-entering the plan then resumes that same deck instead of rebuilding it
    (rebuilding restarts the run from the top and re-gathers already-studied
    cards, which then get re-counted)."""
    col.set_config(FLASH_SESSION_KEY, {"date": _today_str(), "focus": focus or ""})


def flashcards_in_progress(col: Any, focus: str | None) -> bool:
    """True when today's flashcard deck has already been built for this focus, so
    the caller should resume it rather than rebuild. Stale (previous-day) or
    different-focus markers return False so a fresh deck is built."""
    s = col.get_config(FLASH_SESSION_KEY, None) or {}
    return s.get("date") == _today_str() and s.get("focus", "") == (focus or "")


# --- Reset -----------------------------------------------------------------

def reset_all(col: Any) -> None:
    """Wipe MeerCAT progress to a clean slate: backend Elos/tests/seen via the
    RPC (sets a memory fold epoch), plus the Qt-side profile/plan/counters."""
    try:
        col._backend.reset_meercat_state()
    except Exception:
        pass
    for key in (PROFILE_KEY, PLAN_KEY, FLASH_SESSION_KEY, "meercatTestsTaken"):
        try:
            col.set_config(key, None)
        except Exception:
            pass
