# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""The Command Center dashboard (False Confidence Fix).

A landing screen shown when the app opens. It surfaces the things Anki hides:
per-concept memory (self-report) and proficiency (objective) side by side,
areas of struggle, coverage, and the highest-ROI concepts to fix next.

Two independent channels: memory/confidence comes purely from self-report (the
native `revlog` ease grades / FSRS), and proficiency comes purely from objective
performance on application questions. No answer-time or keystroke data is
collected or shown.

Honesty rule (Speedrun): we never invent a readiness/score number. Metrics are
computed from real data (the native `revlog` and our per-concept proficiency
state in the synced collection config) and otherwise render an explicit
"needs data" state.

All reads are best-effort and read-only; the dashboard never mutates the
collection, scheduling, or FSRS state.
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass, field
from typing import Any

from aqt.sound import av_player
from aqt.toolbar import BottomBar

# Objective proficiency (0-100) below which a concept counts as weak.
_WEAK_PROFICIENCY = 60.0
# Self-report / memory (1-10) at/above which a concept is "felt known".
_HIGH_CONFIDENCE = 7.0


@dataclass
class SubStat:
    """One sub-concept (leaf) under a topic, with its own objective Elo."""

    bucket: str  # full leaf key
    name: str  # display leaf name
    elo: float | None = None  # None until probed
    objective: float | None = None  # 0-100, None until questions answered
    questions_answered: int = 0
    mastered: bool = False
    level: str = ""  # conceptual level label for this Elo
    memory: float | None = None  # FSRS retrievability mapped to 1-10


@dataclass
class ConceptStat:
    bucket: str  # topic bucket key, e.g. "tag:MileDown::Biochemistry::Enzymes"
    tag: str  # display tag without the "tag:" prefix
    subject: str  # top concept level, e.g. "Biochemistry"
    topic: str  # topic level, e.g. "Enzymes"
    cards: int = 0
    reviews: int = 0  # native revlog reviews in the bucket
    # Memory / confidence channel (self-report only).
    reported: float | None = None  # mean self-report 1-10, from revlog ease
    memory: float | None = None  # FSRS retrievability mapped to 1-10
    # Proficiency channel (objective application-question performance).
    objective: float | None = None  # 0-100, None until questions answered
    elo: float | None = None  # topic Elo (rollup of sub-concepts), None until probed
    questions_answered: int = 0
    mastered: bool = False  # dual-mastery gate: memory AND proficiency AND concur
    level: str = ""  # conceptual level label for the topic Elo
    subconcepts: list[SubStat] = field(default_factory=list)

    @property
    def studied(self) -> bool:
        return self.reviews > 0 or self.questions_answered > 0

    @property
    def confidence(self) -> float | None:
        """The memory/confidence read (1-10): self-report, else FSRS memory."""
        if self.reported is not None:
            return self.reported
        return self.memory

    @property
    def felt_known(self) -> bool:
        """The student's confidence says they know this concept."""
        c = self.confidence
        return c is not None and c >= _HIGH_CONFIDENCE

    @property
    def has_gap(self) -> bool:
        """Confidence–performance gap: felt known, but objective proficiency is
        weak. This is the false-confidence signal in the two-channel model."""
        return (
            self.objective is not None
            and self.objective < _WEAK_PROFICIENCY
            and self.felt_known
        )

    @property
    def status(self) -> str:
        """One of: unstudied, on-track, gap."""
        if not self.studied:
            return "unstudied"
        if self.has_gap:
            return "gap"
        return "on-track"


@dataclass
class ScoreView:
    """One of the three product scores, mirroring the backend ScoreEstimate.

    When `has_value` is false the UI shows `reason` instead of a number -- we
    never fabricate a score.
    """

    has_value: bool = False
    point: float = 0.0
    low: float = 0.0
    high: float = 0.0
    coverage: float = 0.0
    sureness: float = 0.0
    reason: str = ""


@dataclass
class DashboardData:
    reviews_today: int = 0
    reviews_total: int = 0
    total_cards: int = 0
    concepts: list[ConceptStat] = field(default_factory=list)
    memory: ScoreView | None = None
    performance: ScoreView | None = None
    readiness: ScoreView | None = None
    # Set from the backend (buckets with >=1 review); falls back to a local count.
    studied_override: int | None = None

    @property
    def concepts_studied(self) -> int:
        if self.studied_override is not None:
            return self.studied_override
        return sum(1 for c in self.concepts if c.studied)

    @property
    def coverage(self) -> float:
        if not self.concepts:
            return 0.0
        return self.concepts_studied / len(self.concepts)


class Dashboard:
    def __init__(self, mw: Any) -> None:
        self.mw = mw
        self.web = mw.web
        self.bottom = BottomBar(mw, mw.bottomWeb)
        # Views: "home" | "concepts" | "coverage" | "concept:<bucket>"
        self.view = "home"
        # When set, the concepts view shows only this subject.
        self.subject_filter: str | None = None
        # Launch animation: meerkat digs up out of the ground once per app start.
        self._intro_pending = True
        self._refresh_needed = False
        # Last HTML pushed to the webview; used to skip redundant re-renders from
        # the 3s background-sync poll (avoids constant flicker).
        self._last_html: str | None = None

    # Lifecycle
    ##########################################################################

    def show(self) -> None:
        av_player.stop_and_clear_queue()
        self.web.set_bridge_command(self._linkHandler, self)
        # The webview was showing another screen; force a fresh push on return.
        self._last_html = None
        if self._intro_pending:
            self._render_intro()
        else:
            self.refresh()

    def refresh(self) -> None:
        if self._intro_pending:
            # Splash is playing; the dashboard renders when it finishes.
            self._refresh_needed = True
            return
        self._render()
        self._refresh_needed = False

    def refresh_if_needed(self) -> None:
        if self._refresh_needed:
            self.refresh()

    def live_refresh(self) -> None:
        # Passive refresh from background live-sync. Only re-render the home view;
        # never yank the user out of a concept/coverage detail they've opened
        # (re-rendering a detail every few seconds caused the "keeps unshowing"
        # flicker). Detail views pick up fresh numbers next time they're opened.
        if self.view == "home" and not self._intro_pending:
            self.refresh()

    def _push_html(self, page: str) -> None:
        # Skip re-pushing byte-identical content. The background live-sync polls
        # every few seconds and bumps col.mod, so without this the webview would
        # reload constantly and flicker even when nothing on screen changed.
        if page == self._last_html:
            return
        self._last_html = page
        self.web.stdHtml(page, context=self)

    def op_executed(self, changes: Any, handler: object | None, focused: bool) -> bool:
        # Only re-render for changes that can affect our numbers; a blanket
        # refresh would also tear down the launch intro mid-animation.
        if changes.study_queues and handler is not self:
            self._refresh_needed = True
        if focused:
            self.refresh_if_needed()
        return self._refresh_needed

    # Data
    ##########################################################################

    def _collect(self) -> DashboardData:
        # The Rust backend is the single source of truth: it aggregates
        # per-concept stats and the three scores in one place (so desktop and a
        # future phone client share identical numbers). We fall back to the
        # legacy local SQL only if the backend RPC is unavailable.
        try:
            return self._collect_from_backend()
        except Exception as e:
            print(f"[MeerCAT] concept_overview backend failed -> legacy fallback: {e!r}", flush=True)
            return self._collect_legacy()

    def _collect_from_backend(self) -> DashboardData:
        resp = self.mw.col._backend.concept_overview()
        self._last_overview = resp  # reused by the Today's-plan card (avoids a 2nd call)
        data = DashboardData(
            reviews_today=resp.reviews_today,
            reviews_total=resp.reviews_total,
            total_cards=resp.total_cards,
            studied_override=resp.concepts_studied,
            memory=_score_view(resp.memory),
            performance=_score_view(resp.performance),
            readiness=_score_view(resp.readiness),
        )
        for cs in resp.concepts:
            tag = cs.bucket[4:] if cs.bucket.startswith("tag:") else cs.bucket
            subconcepts = [
                SubStat(
                    bucket=sc.bucket,
                    name=sc.name,
                    elo=sc.elo if sc.has_elo else None,
                    objective=sc.proficiency if sc.has_elo else None,
                    questions_answered=sc.questions_answered,
                    mastered=sc.mastered,
                    level=sc.level,
                    memory=sc.memory if sc.has_memory else None,
                )
                for sc in cs.subconcepts
            ]
            data.concepts.append(
                ConceptStat(
                    bucket=cs.bucket,
                    tag=tag,
                    subject=cs.subject,
                    topic=cs.topic,
                    cards=cs.card_count,
                    reviews=cs.review_count,
                    reported=cs.mean_reported if cs.has_reported else None,
                    memory=cs.memory if cs.has_memory else None,
                    objective=cs.proficiency if cs.has_proficiency else None,
                    elo=cs.elo if cs.has_proficiency else None,
                    questions_answered=cs.questions_answered,
                    mastered=cs.mastered,
                    level=cs.level,
                    subconcepts=subconcepts,
                )
            )
        return data

    def _collect_legacy(self) -> DashboardData:
        col = self.mw.col
        data = DashboardData()
        try:
            data.total_cards = col.db.scalar("SELECT count() FROM cards") or 0
            data.reviews_total = (
                col.db.scalar("SELECT count() FROM revlog WHERE type IN (0,1,2,3)") or 0
            )
            today_start_ms = (col.sched.day_cutoff - 86400) * 1000
            data.reviews_today = (
                col.db.scalar(
                    "SELECT count() FROM revlog WHERE id >= ? AND type IN (0,1,2,3)",
                    today_start_ms,
                )
                or 0
            )
        except Exception:
            pass

        # Concept universe: hierarchical topic tags actually on cards.
        concepts: dict[str, ConceptStat] = {}
        try:
            for (tags,) in col.db.execute(
                "SELECT n.tags FROM cards c JOIN notes n ON n.id = c.nid"
            ):
                topic_tag = _topic_tag(tags)
                if not topic_tag:
                    continue
                c = concepts.get(topic_tag)
                if c is None:
                    subject, topic = _split_concept(topic_tag)
                    c = ConceptStat(
                        bucket=f"tag:{topic_tag}",
                        tag=topic_tag,
                        subject=subject,
                        topic=topic,
                    )
                    concepts[topic_tag] = c
                c.cards += 1
        except Exception:
            pass

        # Self-report (confidence) + review counts per bucket, from the native
        # revlog ease grades. No behavioral/time data is involved. Objective
        # proficiency is unavailable in this fallback (no backend RPC).
        try:
            ease_to_conf = {1: 1.25, 2: 3.75, 3: 6.25, 4: 8.75}
            sums: dict[str, list[float]] = {}
            for tags, ease in col.db.execute(
                "SELECT n.tags, r.ease FROM revlog r"
                " JOIN cards c ON c.id = r.cid"
                " JOIN notes n ON n.id = c.nid"
                " WHERE r.ease BETWEEN 1 AND 4 AND r.type IN (0,1,2,3)"
            ):
                topic_tag = _topic_tag(tags)
                if not topic_tag:
                    continue
                c = concepts.get(topic_tag)
                if c is None:
                    continue
                c.reviews += 1
                sums.setdefault(topic_tag, []).append(ease_to_conf.get(ease, 5.5))
            for topic_tag, vals in sums.items():
                c = concepts.get(topic_tag)
                if c is not None and vals:
                    c.reported = sum(vals) / len(vals)
        except Exception:
            pass

        data.concepts = sorted(
            concepts.values(), key=lambda c: (c.subject.lower(), c.topic.lower())
        )
        # CARS is always available (no flashcards); mirror the backend overview
        # so the hub still shows it on the legacy path.
        cars = ConceptStat(
            bucket="cars:topic", tag="cars:topic", subject="CARS",
            topic="Critical Analysis & Reasoning",
        )
        cars.subconcepts = [
            SubStat(bucket="cars:foundations", name="Foundations of Comprehension"),
            SubStat(bucket="cars:within", name="Reasoning Within the Text"),
            SubStat(bucket="cars:beyond", name="Reasoning Beyond the Text"),
        ]
        data.concepts.append(cars)
        return data

    # Rendering
    ##########################################################################

    def _render_intro(self) -> None:
        """Splash screen: meerkat digs up out of the ground, wordmark pops in,
        then the dashboard renders (script signals pycmd('introdone'))."""
        # Note: we deliberately do NOT draw the bottom bar here. It's the
        # reviewer's answer bar and is hidden on the dashboard (see main.py);
        # drawing into it would re-show it and bleed onto the intro/dashboard.
        self.web.stdHtml(_INTRO_PAGE, context=self)

    def _render(self) -> None:
        from aqt import study_plan

        # First run (or explicit edit): render onboarding as a dashboard view so
        # there's no fragile state transition to "come back" from.
        if not study_plan.has_profile(self.mw.col) and self.view != "onboarding":
            self.view = "onboarding"
        if self.view == "onboarding":
            self._push_html(
                f"<style>{NAV_CSS}{_CSS}</style>"
                f"<div class='cc-root'>{self._render_onboarding()}</div>"
            )
            return
        data = self._collect()
        if self.view.startswith("concept:"):
            body = self._render_concept_detail(data, self.view[len("concept:") :])
        elif self.view == "concepts":
            body = self._render_concepts(data)
        elif self.view == "coverage":
            body = self._render_coverage(data)
        else:
            body = self._render_home(data)

        if self.view.startswith("concept"):
            active = "concepts"
        elif self.view == "coverage":
            active = "coverage"
        else:
            active = "home"
        # Study now lives only on the dashboard home (in the mission box), so it's
        # kept out of the shared nav bar on every page.
        page = (
            f"<style>{NAV_CSS}{_CSS}</style>"
            f"{render_nav(active, show_study=False)}"
            f"<div class='cc-root'>{body}</div>"
        )
        self._push_html(page)

    # Home ----------------------------------------------------------------

    def _render_home(self, d: DashboardData) -> str:
        tests_taken = 0
        try:
            tests_taken = int(self.mw.col.get_config("meercatTestsTaken", 0) or 0)
        except Exception:
            tests_taken = 0
        tiles = "".join(
            [
                _tile(
                    "Cards studied today",
                    str(d.reviews_today),
                    f"{d.reviews_total:,} cards studied all time",
                ),
                _tile("Practice tests taken", str(tests_taken), "all time"),
                _ring_tile(
                    "Coverage",
                    d.coverage,
                    f"{d.concepts_studied}/{len(d.concepts)} concepts touched",
                ),
            ]
        )

        today = self._today_plan_card(d)
        scores = self._score_strip(d)

        return (
            f"{today}"
            f"{scores}"
            f"<div class='cc-tiles'>{tiles}</div>"
            f"{self._quick_actions()}"
        )

    def _mission_box(self, d: DashboardData) -> str:
        return (
            "<div class='cc-mission'>"
            "<div class='cc-mission-main'>"
            "<span class='cc-roi-title'>Today's mission!</span>"
            "</div>"
            "<button class='cc-cta' onclick=\"return pycmd('study')\">Study now</button>"
            "</div>"
        )

    def _today_plan_card(self, d: DashboardData) -> str:
        from aqt import study_plan

        plan = study_plan.ensure_today_plan(self.mw.col, getattr(self, "_last_overview", None))
        if plan is None:
            return self._mission_box(d)
        # The CURRENT focus cycle (near-exam days split into several).
        current = (plan.current_focus
                   or (plan.focus_subjects[0] if plan.focus_subjects else "")).replace("_", " ") or "review"
        left = "" if plan.days_left is None else f"{plan.days_left} days to exam \u00b7 "
        cycle = (f" \u00b7 Subject {plan.focus_index + 1} of {plan.focus_total}"
                 if plan.focus_total > 1 else "")
        if plan.stage == "flashcards":
            extra = f" + {plan.tier.review_cards} review" if plan.day_index > 1 else ""
            sub = (f"Focus: <b>{html.escape(current)}</b> \u00b7 ~{plan.tier.flashcards} "
                   f"flashcards on your weakest subtopics{extra}, then a mini-test.")
            cta = ("<button class='cc-cta' onclick=\"return pycmd('plan:flashcards')\">"
                   "Start flashcards</button>")
        elif plan.stage == "test":
            pt = getattr(self.mw, "practiceTest", None)
            resume = pt.paused_progress() if pt is not None else None
            if resume is not None:
                done, total = resume
                sub = (f"Mini-test in progress \u2014 {done}/{total} answered. "
                       "Your progress is saved; pick up where you left off.")
                cta = ("<button class='cc-cta' onclick=\"return pycmd('plan:test')\">"
                       "Resume mini-test</button>")
            else:
                sub = (f"Flashcards done. Now a {plan.tier.test_len}-question mini-test "
                       f"focused on <b>{html.escape(current)}</b>, matched to your level.")
                cta = ("<button class='cc-cta' onclick=\"return pycmd('plan:test')\">"
                       "Take mini-test</button>")
        else:
            sub = "Today complete \u2014 nice work. A fresh focus unlocks tomorrow."
            cta = ("<button class='cc-cta' onclick=\"return pycmd('practice')\">"
                   "Extra practice</button>")
        return (
            "<div class='cc-mission'>"
            "<div class='cc-mission-main'>"
            f"<span class='cc-roi-title'>Today's plan \u00b7 Day {plan.day_index}{cycle}</span>"
            f"<div style='opacity:.72;font-size:.92em;margin-top:4px;'>{left}{sub}</div>"
            "</div>"
            f"{cta}"
            "</div>"
        )

    def _readiness_block(self, d: DashboardData) -> str:
        """Test-day readiness, rendered INSIDE the projected-score box (not a
        standalone card). It comes straight from the backend (a blend of Memory
        and Performance) and OBEYS the give-up rule: when the backend abstains we
        show why, never a number. Otherwise: the point, likely range, coverage,
        and a plain-language confidence."""
        sv = d.readiness
        divider = "<div class='cc-score-div'></div>"
        label = (
            "<div class='cc-score-head'><span class='cc-score-label'>"
            "Test-day readiness</span></div>"
        )
        if sv is None or not sv.has_value:
            reason = (
                sv.reason
                if sv and sv.reason
                else "Study and take a mini-test to project readiness honestly."
            ).strip()
            return (
                f"{divider}{label}"
                f"<div class='cc-score-reason'>{html.escape(reason)}</div>"
            )
        pt = max(0, min(100, round(sv.point)))
        lo = max(0, min(100, round(sv.low)))
        hi = max(0, min(100, round(sv.high)))
        cov = round(sv.coverage * 100)
        sure = "low" if sv.sureness < 0.5 else ("medium" if sv.sureness < 0.8 else "high")
        frac = pt / 100.0
        hue = 12 + frac * (134 - 12)  # red -> gold -> green, matching the hub
        return (
            f"{divider}{label}"
            f"<div class='cc-ready-row'><span class='cc-ready-v'>{pt}%</span>"
            f"<span class='cc-ready-sub'>likely {lo}\u2013{hi}%</span></div>"
            "<div style='height:9px;border-radius:999px;background:rgba(0,0,0,.09);overflow:hidden;margin:6px 0 5px;'>"
            f"<span style='display:block;height:100%;width:{max(3, pt)}%;border-radius:999px;background:hsl({hue:.0f} 68% 45%);'></span>"
            "</div>"
            f"<div class='cc-score-hint'>{cov}% of exam covered \u00b7 confidence {sure}</div>"
        )

    def _render_onboarding(self) -> str:
        prof = self.mw.col.get_config("meercatProfile", None) or {}
        exam = html.escape(str(prof.get("exam_date", "")))
        desired = html.escape(str(prof.get("desired_score", 515)))
        current = html.escape(str(prof.get("current_score") or ""))
        inp = ("width:100%;box-sizing:border-box;padding:11px 13px;margin:6px 0 16px;"
               "border:1px solid var(--border,#dcdcdc);border-radius:10px;font-size:1em;"
               "background:var(--canvas,#fff);color:inherit;")
        lab = "font-weight:700;font-size:.92em;opacity:.8;"
        return (
            "<div style='max-width:460px;margin:6vh auto 0;text-align:left;'>"
            "<div style='font-size:1.9em;font-weight:800;'>Welcome to MeerCAT</div>"
            "<div style='opacity:.65;margin:6px 0 22px;'>Two quick things to build your "
            "study plan. You can change these anytime on your progress page.</div>"
            f"<div style='{lab}'>When is your MCAT?</div>"
            f"<input id='ob_date' type='date' value='{exam}' style='{inp}'>"
            f"<div style='{lab}'>Target score (472\u2013528)</div>"
            f"<input id='ob_desired' type='number' min='472' max='528' value='{desired}' style='{inp}'>"
            f"<div style='{lab}'>Current / most recent score (optional)</div>"
            f"<input id='ob_current' type='number' min='472' max='528' value='{current}' style='{inp}'>"
            "<button class='cc-cta' style='width:100%;' onclick=\""
            "pycmd('onboard:save:'+document.getElementById('ob_date').value+'|'"
            "+document.getElementById('ob_desired').value+'|'"
            "+document.getElementById('ob_current').value)\">Start my plan</button>"
            "</div>"
        )

    def _save_onboarding(self, payload: str) -> None:
        from aqt import study_plan
        from aqt.utils import tooltip

        parts = payload.split("|")
        exam = parts[0].strip() if parts else ""
        try:
            desired = int(parts[1]) if len(parts) > 1 and parts[1].strip() else 515
        except ValueError:
            desired = 515
        try:
            current = int(parts[2]) if len(parts) > 2 and parts[2].strip() else None
        except ValueError:
            current = None
        if not exam:
            tooltip("Please pick your exam date.", parent=self.mw)
            return
        # First-ever onboarding = a clean slate: zero any pre-existing Elos so the
        # plan starts from scratch. Later profile edits do NOT reset progress.
        if not study_plan.has_profile(self.mw.col):
            try:
                self.mw.col._backend.reset_meercat_state()
            except Exception:
                pass
        study_plan.save_profile(self.mw.col, exam, desired, current)
        self.view = "home"
        self.refresh()

    def _start_daily_test(self) -> None:
        from aqt import study_plan

        plan = study_plan.ensure_today_plan(self.mw.col)
        # The mini-test targets the CURRENT cycle's focus subject.
        focus = (plan.current_focus if plan else "") or (
            plan.focus_subjects[0] if (plan and plan.focus_subjects) else ""
        )
        length = plan.tier.test_len if plan else 10
        self.mw.practiceTest._daily_focus = {"subject": focus, "ratio": 0.7, "length": length}
        self.mw.moveToState("practiceTest")

    def _reset_meercat(self) -> None:
        from aqt import study_plan
        from aqt.utils import askUser

        if not askUser(
            "Reset all MeerCAT progress (Elos, test history) to a clean slate? "
            "Your flashcards and their review history are kept."
        ):
            return
        study_plan.reset_all(self.mw.col)
        self.view = "onboarding"
        self.refresh()

    def _struggle_list(self, d: DashboardData) -> str:
        studied = [c for c in d.concepts if c.studied]

        def rank(c: ConceptStat) -> tuple[int, float]:
            # Confidence–performance gaps first, then lowest proficiency.
            pct = c.objective if c.objective is not None else _fallback_pct(c)
            return (1 if c.has_gap else 0, -pct)

        studied.sort(key=rank, reverse=True)
        rows = ""
        for c in studied[:8]:
            frac = (
                c.objective / 100.0
                if c.objective is not None
                else _fallback_pct(c) / 100.0
            )
            rows += (
                "<a class='cc-strow' href=# "
                f"onclick=\"return pycmd('concept:{html.escape(c.bucket)}')\">"
                f"<span class='cc-dot status-{c.status}'></span>"
                f"<span class='cc-strow-name'>{html.escape(c.topic)}"
                f"<span class='cc-strow-subj'>{html.escape(c.subject)}</span></span>"
                f"{_bar(frac)}</a>"
            )
        if not rows:
            rows = (
                "<div class='cc-empty'>No concept data yet. Study a few cards and "
                "your weakest areas will surface here.</div>"
            )
        return f"<div class='cc-panel'><div class='cc-panel-h'>Areas of struggle</div>{rows}</div>"

    def _quick_actions(self) -> str:
        acts = [
            (
                "editprofile",
                "Exam settings",
                "Change your target score or test date",
            ),
            (
                "resetmeercat",
                "Reset progress",
                "Clear Elos & test history (keeps flashcards)",
            ),
        ]
        items = "".join(
            f"<a class='cc-action' href=# onclick=\"return pycmd('{cmd}')\">"
            f"<span class='cc-action-t'>{t}</span>"
            f"<span class='cc-action-s'>{s}</span></a>"
            for cmd, t, s in acts
        )
        return f"<div class='cc-panel'><div class='cc-panel-h'>Quick actions</div>{items}</div>"

    # Concepts ------------------------------------------------------------

    def _render_concepts(self, d: DashboardData) -> str:
        if not d.concepts:
            return "<div class='cc-empty'>No topic-tagged concepts found.</div>"
        by_subject: dict[str, list[ConceptStat]] = {}
        for c in d.concepts:
            by_subject.setdefault(c.subject, []).append(c)

        filt = self.subject_filter if self.subject_filter in by_subject else None
        shown_subjects = [filt] if filt else sorted(by_subject)

        back = (
            "<a class='cc-back' href=# onclick=\"return pycmd('nav:coverage')\">"
            "&larr; Coverage map</a>"
            if filt
            else ""
        )

        out = back + (
            "<div class='cc-legend'>"
            + "".join(
                f"<span class='cc-leg'><span class='cc-dot status-{s}'></span>{lbl}</span>"
                for s, lbl in [
                    ("on-track", "on track"),
                    ("gap", "not confident"),
                    ("unstudied", "not studied"),
                ]
            )
            + "</div>"
        )

        for subject in shown_subjects:
            cards = by_subject[subject]
            grid = "".join(self._concept_card(c) for c in cards)
            out += (
                f"<div class='cc-subject'><div class='cc-subject-h'>"
                f"{html.escape(subject.replace('_', ' '))}"
                f"<span class='cc-subject-n'>{len(cards)}</span></div>"
                f"<div class='cc-grid'>{grid}</div></div>"
            )
        return out

    def _concept_card(self, c: ConceptStat) -> str:
        # Prefer objective proficiency (the performance channel); fall back to a
        # muted self-report proxy until the concept has been probed.
        if c.objective is not None:
            prof_txt = f"{c.objective:.0f}%"
            bar = _bar(c.objective / 100.0)
        elif c.confidence is not None:
            prof_txt = f"{c.confidence:.1f}"
            bar = _bar(c.confidence / 10.0, muted=True)
        else:
            prof_txt = "—"
            bar = _bar(0.0, muted=True)
        # Elo chip with a hover card listing this topic's sub-concept Elos and
        # its overall (rolled-up) Elo.
        elo_badge = ""
        if c.elo is not None:
            elo_badge = (
                "<span class='cc-info-wrap cc-elo-badge'>"
                f"<span class='cc-elo-chip'>{c.elo:.0f}</span>"
                f"<div class='cc-info-pop'>{self._subconcept_info_html(c)}</div>"
                "</span>"
            )
        return (
            f"<a class='cc-concept' href=# "
            f"onclick=\"return pycmd('concept:{html.escape(c.bucket)}')\">"
            f"<div class='cc-concept-top'>"
            f"<span class='cc-dot status-{c.status}'></span>"
            f"<span class='cc-concept-name'>{html.escape(c.topic.replace('_', ' '))}</span>"
            f"{elo_badge}"
            f"</div>"
            f"<div class='cc-concept-meta'>{c.cards} cards"
            + (f" · {c.reviews} reviews" if c.reviews else "")
            + "</div>"
            f"<div class='cc-concept-bar'>{bar}<span class='cc-concept-prof'>{prof_txt}</span></div>"
            f"</a>"
        )

    def _visible_subconcepts(self, c: ConceptStat) -> list[SubStat]:
        """Sub-concepts worth showing separately. Cards tagged only at the
        Subject::Topic level (no finer leaf) collapse into a degenerate
        sub-concept whose bucket IS the topic bucket, so it would echo the
        topic's own name, counts and Elo — drop it. If that leaves a single
        sub-concept identical to the topic, there's nothing to break down."""
        subs = [s for s in c.subconcepts if s.bucket != c.bucket]
        if len(subs) == 1 and _norm(subs[0].name) == _norm(c.topic):
            return []
        return subs

    def _subconcept_info_html(self, c: ConceptStat) -> str:
        """Hover-card body for a topic: per-sub-concept Elos + the topic Elo."""
        level = f" \u00b7 {html.escape(c.level)}" if c.level else ""
        head = (
            f"<h4>{html.escape(c.topic.replace('_', ' '))}{level}</h4>"
            "<p>Your rating on this topic, rolled up from its sub-concepts. "
            "Flashcard reviews and practice tests both feed in.</p>"
        )
        subs = [s for s in self._visible_subconcepts(c) if s.elo is not None]
        rows = ["<div class='cc-info-elo-list'>"]
        for s in sorted(subs, key=lambda s: s.elo or 0.0, reverse=True):
            lvl = f" \u00b7 {html.escape(s.level)}" if s.level else ""
            rows.append(
                "<div class='cc-info-elo-row'>"
                f"<span class='cc-info-elo-name'>{html.escape(s.name.replace('_', ' '))}"
                f"<span class='cc-info-elo-sub'>{lvl}</span></span>"
                f"<span class='cc-info-elo-v'>{(s.elo or 0.0):.0f}</span>"
                "</div>"
            )
        rows.append(
            "<div class='cc-info-elo-row avg'>"
            "<span class='cc-info-elo-name'>Topic Elo</span>"
            f"<span class='cc-info-elo-v'>{(c.elo or 0.0):.0f}</span>"
            "</div></div>"
        )
        return head + "".join(rows)

    # Coverage ------------------------------------------------------------

    def _render_coverage(self, d: DashboardData) -> str:
        by_subject: dict[str, list[ConceptStat]] = {}
        for c in d.concepts:
            by_subject.setdefault(c.subject, []).append(c)
        if not by_subject:
            return "<div class='cc-empty'>No concepts to map.</div>"

        from aqt import study_plan

        prof = self.mw.col.get_config("meercatProfile", None) or {}
        target = study_plan.recommended_elo(prof.get("desired_score")) or 2450
        target_score = int(prof.get("desired_score") or 515)

        subjects = sorted(by_subject)
        data: dict[str, dict[str, Any]] = {}
        for s in subjects:
            cs = by_subject[s]
            done = sum(1 for c in cs if c.studied)
            total = len(cs)
            # Subject proficiency = mean of its measured concept Elos, shown as a
            # projected score. The spoke is scaled to the target (Elo under the
            # hood), so it only reaches the ring once that subject hits target.
            elos = [c.elo for c in cs if c.elo is not None]
            selo = (sum(elos) / len(elos)) if elos else None
            frac = (
                max(0.0, min(1.0, selo / target))
                if (selo is not None and target)
                else 0.0
            )
            data[s] = {
                "name": s.replace("_", " "),
                "done": done,
                "total": total,
                "blind": total - done,
                "score": study_plan.projected_score(selo),
                "target_score": target_score,
                "frac": frac,
            }

        svg = self._radar_svg(subjects, data)

        scores = self._score_strip(d)

        head = (
            "<div class='cc-panel-h'>Proficiency map</div>"
            "<div class='cc-empty' style='margin-bottom:8px'>Each spoke is your "
            "projected score in a subject, scaled so the outer ring is your target "
            f"score ({target_score}). A spoke reaches the edge only once that subject "
            "hits your target. Click a subject to see details.</div>"
        )
        detail = (
            "<div id='cc-cov-detail' class='cc-cov-detail'>"
            "<div class='cc-empty'>Click a topic to see details.</div></div>"
        )
        script = (
            "<script>var CCCOV=" + json.dumps(data) + ";"
            "function ccCov(k,i){var d=CCCOV[k];if(!d)return;"
            "var w=document.querySelector('.cc-cov-wrap');"
            "if(w)w.classList.add('split');"
            "var pct=Math.round((d.frac||0)*100);"
            "var elo=(d.score==null)?'Not enough data yet':('Projected '+d.score+' / '+d.target_score+' target');"
            "document.querySelectorAll('.cc-vtx').forEach(function(e)"
            "{e.classList.remove('sel');});"
            "var v=document.getElementById('ccv'+i);if(v)v.classList.add('sel');"
            "var el=document.getElementById('cc-cov-detail');"
            'el.innerHTML="<div class=\'cc-cov-d-title\'>"+d.name+"</div>"+'
            '"<div class=\'cc-cov-d-stat\'>"+elo+" \\u00b7 "+d.done+"/"+d.total+'
            '" concepts studied</div>"+'
            "\"<div class='cc-cov-d-bar'><span style='width:\"+pct+\"%'></span></div>\"+"
            '"<button class=\'cc-cta\' onclick=\\"pycmd(\'covconcepts:"+k+"\')\\">"+'
            '"See "+d.name+" concepts</button>";}'
            "</script>"
        )
        return (
            f"{scores}"
            f"<div class='cc-panel cc-cov-panel'>{head}"
            f"<div class='cc-cov-wrap'>{svg}{detail}</div></div>{script}"
        )

    def _score_strip(self, d: DashboardData) -> str:
        """One headline box: the projected MCAT score band plus the test-day
        readiness it implies, in a single card. (Memory recall is a per-topic
        detail, shown on the hub, not a front-page score.)"""
        return f"<div class='cc-scores cc-scores-one'>{self._projected_score_card(d)}</div>"

    def _memory_card(self, d: DashboardData) -> str:
        """Memory = FSRS recall of studied cards (self-report channel). Abstains
        until enough cards have memory state, and shows a likely range."""
        return self._score_card(
            "Memory",
            d.memory,
            "%",
            "Recall of studied cards",
            provisional_note="Provisional \u2014 study a little more",
            info_html=(
                "<h4>Memory</h4><p>The chance you recall a fact you have studied, "
                "from Anki's FSRS scheduler averaged across your reviewed cards. "
                "This is recall only \u2014 not whether you can apply it on a new "
                "exam question. That gap is what Performance measures.</p>"
            ),
        )

    def _projected_score_card(self, d: DashboardData) -> str:
        """Headline: a projected MCAT score (472-528) instead of a raw Elo. The
        Elo engine still drives everything under the hood (and is viewable via the
        info hover); we just translate it to the number the student cares about.
        Shown as a range that's wide while uncertain and tightens with data — we
        never quote a false-precise single number early on."""
        from aqt import study_plan

        sv = d.performance
        icon = (
            "<span class='cc-info-wrap'><span class='cc-info'>i</span>"
            f"<div class='cc-info-pop'>{self._elo_info_html(d)}</div></span>"
        )
        head = (
            "<div class='cc-score-head'>"
            f"<span class='cc-score-label'>Projected MCAT</span>{icon}</div>"
        )
        if sv is None or not sv.has_value:
            reason = (
                sv.reason if sv and sv.reason else "Answer practice questions to project your score."
            ).strip()
            return (
                "<div class='cc-score cc-score-locked'>"
                f"{head}"
                "<div class='cc-score-locked-v'>Needs data</div>"
                f"<div class='cc-score-reason'>{html.escape(reason)}</div>"
                f"{self._readiness_block(d)}"
                "</div>"
            )
        mid = study_plan.projected_score(sv.point)
        lo = study_plan.projected_score(sv.low)
        hi = study_plan.projected_score(sv.high)
        provisional = sv.sureness < 0.8
        if lo is not None and hi is not None and lo != hi:
            big = f"{lo}\u2013{hi}"
        else:
            big = f"{mid}"
        note = (
            "Provisional \u2014 answer more to sharpen it"
            if provisional
            else "Likely score range"
        )
        return (
            "<div class='cc-score'>"
            f"{head}"
            f"<div class='cc-score-v'>{big}</div>"
            f"<div class='cc-score-range'>{note}</div>"
            "<div class='cc-score-hint'>Out of 472\u2013528</div>"
            f"{self._readiness_block(d)}"
            "</div>"
        )

    def _score_card(
        self,
        label: str,
        sv: ScoreView | None,
        unit: str,
        hint: str,
        *,
        provisional_note: str | None = None,
        show_hint: bool = True,
        info_html: str | None = None,
    ) -> str:
        # Optional hover "i" that explains the score. Kept as a sibling of the
        # (dimmed) label so the popup itself renders at full opacity.
        icon = ""
        if info_html:
            icon = (
                "<span class='cc-info-wrap'><span class='cc-info'>i</span>"
                f"<div class='cc-info-pop'>{info_html}</div></span>"
            )
        head = (
            "<div class='cc-score-head'>"
            f"<span class='cc-score-label'>{html.escape(label)}</span>{icon}</div>"
        )
        if sv is None or not sv.has_value:
            reason = (sv.reason if sv and sv.reason else "Needs more data.").strip()
            return (
                "<div class='cc-score cc-score-locked'>"
                f"{head}"
                "<div class='cc-score-locked-v'>Needs data</div>"
                f"<div class='cc-score-reason'>{html.escape(reason)}</div>"
                "</div>"
            )
        cov = int(round(sv.coverage * 100))
        # Not "set in stone" until we've seen enough data (sureness). Until then
        # we say Provisional instead of quoting a likely range.
        if provisional_note is not None and sv.sureness < 0.8:
            range_html = (
                f"<div class='cc-score-range'>{html.escape(provisional_note)}</div>"
            )
        else:
            range_html = (
                f"<div class='cc-score-range'>likely {sv.low:.0f}\u2013"
                f"{sv.high:.0f}{html.escape(unit)}</div>"
            )
        hint_html = (
            f"<div class='cc-score-hint'>{html.escape(hint)} \u00b7 {cov}% covered</div>"
            if show_hint
            else ""
        )
        return (
            "<div class='cc-score'>"
            f"{head}"
            f"<div class='cc-score-v'>{sv.point:.0f}{html.escape(unit)}</div>"
            f"{range_html}{hint_html}"
            "</div>"
        )

    def _elo_info_html(self, d: DashboardData) -> str:
        """Explainer + live per-bucket Elo table for the Proficiency Elo tile.

        The aggregate the tile shows is the mean of the per-bucket Elos below;
        we recompute that mean here from the same numbers so the popup is
        self-consistent. Buckets without an objective Elo yet are excluded (but
        join the average the moment they earn one)."""
        scored = sorted(
            (c for c in d.concepts if c.elo is not None),
            key=lambda c: c.elo or 0.0,
            reverse=True,
        )
        method = (
            "<h4>How your Proficiency Elo works</h4>"
            "<p>Each topic carries a TOTAL proficiency rating on a 1000 to 3000 "
            "scale. It blends a Knowledge rating from your flashcards (which build "
            "it toward a 1000 baseline) with a Reasoning rating from practice "
            "questions (which take it higher). Early on it mostly reflects memory; "
            "as you answer more questions it becomes mostly reasoning.</p>"
            "<p>Your overall Proficiency Elo is the average across every topic "
            "you've studied. 2400 is the exam-ready mark and 3000 is the ceiling.</p>"
            "<p>Questions unlock in levels: as your rating crosses each threshold "
            "you move up a rung and get harder questions. Moving up needs both "
            "enough memory and enough reasoning, so strong recall alone won't skip "
            "you ahead.</p>"
            "<p>If a topic goes unpracticed for a while its rating eases off a "
            "little, then recovers as you come back.</p>"
            "<h4>How Elo maps to your MCAT score</h4>"
            "<p>Your projected score is that overall Elo placed on the MCAT "
            "472\u2013528 scale (interpolated between these anchors):</p>"
            "<div class='cc-info-elo-list'>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 500"
            "</span><span class='cc-info-elo-v'>~2000</span></div>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 505"
            "</span><span class='cc-info-elo-v'>~2150</span></div>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 510"
            "</span><span class='cc-info-elo-v'>~2300</span></div>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 515"
            "</span><span class='cc-info-elo-v'>~2450</span></div>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 520"
            "</span><span class='cc-info-elo-v'>~2650</span></div>"
            "<div class='cc-info-elo-row'><span class='cc-info-elo-name'>MCAT 528"
            "</span><span class='cc-info-elo-v'>~2900</span></div>"
            "</div>"
            "<p>So roughly every ~30 Elo is one scaled point; the exam-ready "
            "~2400 mark lands near a 513\u2013514.</p>"
        )
        if not scored:
            return (
                method + "<div class='cc-info-empty'>No topic has a rating yet. "
                "Study a few cards or take a practice test to get started.</div>"
            )
        rows = ["<div class='cc-info-elo-list'>"]
        for c in scored:
            name = html.escape(c.topic.replace("_", " "))
            subj = html.escape(c.subject.replace("_", " "))
            rows.append(
                "<div class='cc-info-elo-row'>"
                f"<span class='cc-info-elo-name'>{name}"
                f"<span class='cc-info-elo-sub'> \u00b7 {subj}</span></span>"
                f"<span class='cc-info-elo-v'>{(c.elo or 0.0):.0f}</span>"
                "</div>"
            )
        avg = sum(c.elo or 0.0 for c in scored) / len(scored)
        rows.append(
            "<div class='cc-info-elo-row avg'>"
            f"<span class='cc-info-elo-name'>Average \u00b7 {len(scored)} "
            f"rated topic{'s' if len(scored) != 1 else ''}</span>"
            f"<span class='cc-info-elo-v'>{avg:.0f}</span>"
            "</div></div>"
        )
        return method + "".join(rows)

    def _radar_svg(self, subjects: list[str], data: dict[str, dict[str, Any]]) -> str:
        n = len(subjects)
        cx, cy, R = 350.0, 300.0, 185.0

        def pt(frac: float, i: int) -> tuple[float, float]:
            ang = -math.pi / 2 + 2 * math.pi * i / n
            return (cx + R * frac * math.cos(ang), cy + R * frac * math.sin(ang))

        rings = ""
        for r in (0.25, 0.5, 0.75, 1.0):
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(r, i) for i in range(n)))
            rings += f"<polygon class='cc-ring' points='{pts}'/>"

        axes = ""
        for i in range(n):
            x, y = pt(1.0, i)
            axes += (
                f"<line class='cc-axis' x1='{cx}' y1='{cy}' x2='{x:.1f}' y2='{y:.1f}'/>"
            )

        # Coverage is drawn as golden rays that stem out from the centre along
        # each axis to that subject's value (they creep outward on render).
        data_poly = ""
        for i in range(n):
            dx, dy = pt(data[subjects[i]]["frac"], i)
            data_poly += (
                f"<line class='cc-dataray' x1='{cx}' y1='{cy}' "
                f"x2='{dx:.1f}' y2='{dy:.1f}'/>"
            )

        verts = ""
        labels = ""
        for i, s in enumerate(subjects):
            ang = -math.pi / 2 + 2 * math.pi * i / n
            vx, vy = pt(1.0, i)
            name = html.escape(data[s]["name"])
            verts += (
                f"<circle id='ccv{i}' class='cc-vtx' cx='{vx:.1f}' cy='{vy:.1f}' "
                f"r='9' onclick=\"ccCov('{s}',{i})\"><title>{name}</title></circle>"
            )
            lx = cx + (R + 24) * math.cos(ang)
            ly = cy + (R + 24) * math.sin(ang)
            c = math.cos(ang)
            anchor = "middle" if abs(c) < 0.35 else ("start" if c > 0 else "end")
            labels += (
                f"<text class='cc-axlabel' x='{lx:.1f}' y='{ly:.1f}' "
                f"text-anchor='{anchor}' dominant-baseline='middle' "
                f"onclick=\"ccCov('{s}',{i})\">{name}</text>"
            )

        return (
            "<svg viewBox='0 0 700 600' class='cc-radar' "
            "xmlns='http://www.w3.org/2000/svg'>"
            f"{rings}{axes}{data_poly}{verts}{labels}</svg>"
        )

    # Concept detail ------------------------------------------------------

    def _render_concept_detail(self, d: DashboardData, bucket: str) -> str:
        match = next((c for c in d.concepts if c.bucket == bucket), None)
        if match is None:
            return "<div class='cc-empty'>Concept not found.</div>"
        c = match

        if c.objective is not None:
            perf_txt = f"{c.objective:.0f}%"
            if c.mastered:
                perf_txt += " \u2713"
        else:
            perf_txt = "\u2014"
        stats = [
            ("Cards", str(c.cards)),
            ("Reviews", str(c.reviews)),
            ("Performance", perf_txt),
            (
                "Questions",
                str(c.questions_answered) if c.questions_answered else "—",
            ),
        ]
        statcells = "".join(
            f"<div class='cc-stat'><span class='cc-stat-v'>{v}</span>"
            f"<span class='cc-stat-k'>{k}</span></div>"
            for k, v in stats
        )

        note = (
            "<div class='cc-empty'>Not studied yet \u2014 review this concept to "
            "start building data.</div>"
            if not c.studied
            else ""
        )

        breakdown = self._subconcept_breakdown_html(c)

        return (
            "<a class='cc-back' href=# onclick=\"return pycmd('nav:concepts')\">"
            "&larr; All concepts</a>"
            f"<div class='cc-detail-h'>"
            f"<span class='cc-dot status-{c.status}'></span>"
            f"{html.escape(c.topic.replace('_', ' '))}"
            f"<span class='cc-detail-subj'>{html.escape(c.subject.replace('_', ' '))}</span>"
            f"</div>"
            f"<div class='cc-stats'>{statcells}</div>"
            f"{note}"
            f"{breakdown}"
        )

    def _subconcept_breakdown_html(self, c: ConceptStat) -> str:
        """A per-sub-concept Elo breakdown for the Progress (concept detail)
        view. Empty for topics with no meaningful sub-concept split."""
        subs = self._visible_subconcepts(c)
        if not subs:
            return ""
        rows = ""
        for s in sorted(subs, key=lambda s: (s.elo is None, -(s.elo or 0.0), s.name)):
            if s.elo is not None:
                elo_txt = f"{s.elo:.0f}"
                meta = html.escape(s.level) if s.level else ""
                bar = _bar((s.objective or 0.0) / 100.0)
            else:
                elo_txt = "\u2014"
                meta = "not yet tested"
                bar = _bar(0.0, muted=True)
            check = " \u2713" if s.mastered else ""
            rows += (
                "<div class='cc-sub-row'>"
                f"<span class='cc-sub-name'>{html.escape(s.name.replace('_', ' '))}{check}"
                f"<span class='cc-sub-lvl'>{meta}</span></span>"
                f"{bar}"
                f"<span class='cc-sub-elo'>{elo_txt}</span>"
                "</div>"
            )
        return (
            "<div class='cc-panel-h'>Sub-concepts</div>"
            f"<div class='cc-sub-list'>{rows}</div>"
        )

    # Events
    ##########################################################################

    def _linkHandler(self, url: str) -> Any:
        if url.startswith("nav:"):
            self.view = url[len("nav:") :]
            self.subject_filter = None
            self.refresh()
        elif url.startswith("covconcepts:"):
            self.subject_filter = url[len("covconcepts:") :]
            self.view = "concepts"
            self.refresh()
        elif url.startswith("concept:"):
            self.view = url
            self.refresh()
        elif url == "decks":
            self.mw.moveToState("deckBrowser")
        elif url == "study":
            self.mw.onOverview()
        elif url == "practice":
            # Extra practice is just random flashcards (all subjects, random
            # order) — not a test. The proficiency test is the daily mini-test.
            self.mw.deckBrowser.start_random_practice()
        elif url.startswith("onboard:save:"):
            self._save_onboarding(url[len("onboard:save:") :])
        elif url == "plan:flashcards":
            self.mw.deckBrowser.start_flashcards()
        elif url == "plan:test":
            self._start_daily_test()
        elif url == "editprofile":
            self.view = "onboarding"
            self.refresh()
        elif url == "resetmeercat":
            self._reset_meercat()
        elif url == "addcard":
            self.mw.onAddCard()
        elif url == "theme":
            toggle_theme(self.mw)
            self.refresh()
        elif url == "introdone":
            self._intro_pending = False
            self.refresh()
        return False


# Helpers (module-level)
##############################################################################


def _score_view(msg: Any) -> ScoreView:
    """Map a backend ScoreEstimate protobuf message to a ScoreView."""
    return ScoreView(
        has_value=msg.has_value,
        point=msg.point,
        low=msg.low,
        high=msg.high,
        coverage=msg.coverage,
        sureness=getattr(msg, "sureness", 0.0),
        reason=msg.reason,
    )


def _fallback_pct(c: ConceptStat) -> float:
    """0-100 proxy from the confidence channel, used only when a concept has no
    objective proficiency data yet."""
    conf = c.confidence
    return conf * 10.0 if conf is not None else 0.0


def _norm(s: str) -> str:
    """Normalize a concept label for equality checks (underscores/spacing/case)."""
    return " ".join(s.replace("_", " ").replace("-", " ").split()).lower()


def _topic_tag(tags: str) -> str | None:
    """First hierarchical topic tag in a space-separated tag string."""
    hier = [t for t in tags.split() if "::" in t]
    return hier[0] if hier else None


def _split_concept(tag: str) -> tuple[str, str]:
    """(subject, topic) from a hierarchical tag, dropping any root namespace."""
    parts = [p for p in tag.split("::") if p]
    if len(parts) >= 3:
        return parts[1], parts[-1]
    if len(parts) == 2:
        return parts[0], parts[1]
    return (tag, tag)


def _human(n: int) -> str:
    if n >= 1000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return str(n)


def _bar(frac: float, muted: bool = False) -> str:
    pct = max(0, min(100, int(round(frac * 100))))
    cls = "cc-barfill muted" if muted else "cc-barfill"
    return (
        f"<span class='cc-bar'><span class='{cls}' style='width:{pct}%'></span></span>"
    )


def _tile(label: str, value: str, sub: str = "") -> str:
    sub_html = f"<div class='cc-tile-s'>{html.escape(sub)}</div>" if sub else ""
    return (
        f"<div class='cc-tile'><div class='cc-tile-v'>{html.escape(value)}</div>"
        f"<div class='cc-tile-l'>{html.escape(label)}</div>"
        f"{sub_html}</div>"
    )


def _ring_tile(label: str, frac: float, sub: str) -> str:
    pct = max(0, min(100, int(round(frac * 100))))
    deg = int(pct * 3.6)
    ring = (
        f"background:conic-gradient(var(--cc-accent) {deg}deg, "
        f"var(--cc-track) {deg}deg);"
    )
    return (
        f"<div class='cc-tile'><div class='cc-ring' style='{ring}'>"
        f"<span class='cc-ring-v'>{pct}%</span></div>"
        f"<div class='cc-tile-l'>{html.escape(label)}</div>"
        f"<div class='cc-tile-s'>{html.escape(sub)}</div></div>"
    )


def render_nav(active: str, show_study: bool = True) -> str:
    """Shared top nav bar (used by the dashboard and the deck list).

    `active` is one of: home, concepts, coverage, decks. `show_study` hides the
    Study now button where it lives elsewhere on the page (e.g. the home mission
    box).
    """
    items = [
        ("nav:home", "Dashboard", "home"),
        ("nav:coverage", "Your progress", "coverage"),
        ("decks", "My Topics", "decks"),
    ]
    links = "".join(
        f"<a class='cc-navlink {'active' if key == active else ''}' href=# "
        f"onclick=\"return pycmd('{cmd}')\">{label}</a>"
        for cmd, label, key in items
    )
    cta = (
        "<button class='cc-cta' onclick=\"return pycmd('study')\">Study now</button>"
        if show_study
        else ""
    )
    theme_btn = _theme_button()
    return (
        "<div class='cc-nav'><div class='cc-nav-inner'>"
        "<div class='cc-brand'>"
        "<img id='cc-brand-logo' class='cc-brand-logo' "
        "src='/_anki/imgs/meercat-head.png' alt='MeerCAT'>"
        "<span class='cc-brand-name'>MeerCAT</span></div>"
        f"<div class='cc-navlinks'>{links}</div>"
        f"<div class='cc-nav-right'>{cta}{theme_btn}</div>"
        "</div></div>"
    )


def _theme_button() -> str:
    """Rightmost light/dark theme toggle. Shows the icon of the theme you'd
    switch *to* (moon while in light mode, sun while in dark mode)."""
    try:
        from aqt.theme import theme_manager

        night = theme_manager.night_mode
    except Exception:
        night = False
    icon = "\u2600" if night else "\u263e"  # sun (go light) / moon (go dark)
    label = "Switch to light theme" if night else "Switch to dark theme"
    return (
        f"<button class='cc-theme-btn' title='{label}' aria-label='{label}' "
        f"onclick=\"return pycmd('theme')\">{icon}</button>"
    )


def toggle_theme(mw: Any) -> None:
    """Flip between light and dark and re-apply styles app-wide."""
    from aqt.theme import Theme, theme_manager

    new_theme = Theme.LIGHT if theme_manager.night_mode else Theme.DARK
    mw.pm.set_theme(new_theme)
    theme_manager.apply_style()


NAV_CSS = """
.cc-nav{border-bottom:1px solid var(--border,#e0e0e0);text-align:left;}
.cc-nav-inner{display:flex;align-items:center;gap:18px;max-width:1600px;margin:0 auto;
  padding:10px 28px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}
.cc-brand{display:flex;align-items:center;gap:8px;}
.cc-brand-logo{height:32px;width:auto;display:block;}
.cc-brand-name{font-family:ui-rounded,'Arial Rounded MT Bold','Nunito',
  'Segoe UI',sans-serif;font-weight:800;font-size:1.5em;line-height:1;
  letter-spacing:-.02em;color:#e8b923;}
.cc-navlinks{display:flex;gap:6px;margin-left:8px;}
.cc-navlink{padding:6px 12px;border-radius:8px;text-decoration:none;color:inherit;
  opacity:.7;font-weight:600;font-size:.92em;}
.cc-navlink:hover{opacity:1;background:color-mix(in srgb,currentColor 12%,transparent);}
.cc-navlink.active{opacity:1;background:color-mix(in srgb,currentColor 12%,transparent);}
.cc-cta{margin-left:auto;background:var(--meercat-gold,#c99a1f);
  color:var(--meercat-ink,#3a2d00);border:0;
  padding:8px 16px;border-radius:9px;font-weight:700;cursor:pointer;font-size:.92em;}
.cc-cta:hover{filter:brightness(1.07);}
.cc-nav-right{margin-left:auto;display:flex;align-items:center;gap:12px;}
.cc-nav-right .cc-cta{margin-left:0;}
.cc-theme-btn{display:inline-flex;align-items:center;justify-content:center;
  width:34px;height:34px;border-radius:50%;border:1px solid var(--border,#e0e0e0);
  background:transparent;color:inherit;cursor:pointer;font-size:1.05em;line-height:1;
  opacity:.75;padding:0;}
.cc-theme-btn:hover{opacity:1;background:color-mix(in srgb,currentColor 12%,transparent);}
"""

# Splash intro page: the meerkat digs its way up out of a hole in the ground.
# A ground-line clip mask hides everything below the surface; the meerkat rises
# head-first with a few effortful hops (dig, sink back, dig higher) while dirt
# clods fly out of the hole, then plants at the surface with a small squash as
# the wordmark pops in beside it. Holds, then fades to the dashboard. No
# side-to-side motion. Transforms are split across nested layers so they don't
# fight. Script ends with pycmd('introdone').
_INTRO_PAGE = """
<style>
html,body{margin:0;padding:0;background:#fffdf8 !important;overflow:hidden;}
#in{position:fixed;inset:0;background:#fffdf8;display:flex;align-items:center;
  justify-content:center;z-index:9999;}
#in-lockup{display:flex;align-items:flex-end;gap:34px;}
/* The ground scene: a hole behind, the digging meerkat (clipped at the surface),
   and a dirt mound in front to sell the burrow rim. */
#in-stage{position:relative;width:150px;height:232px;
  display:flex;align-items:flex-end;justify-content:center;}
#in-hole{position:absolute;left:50%;bottom:-6px;transform:translateX(-50%);
  width:150px;height:40px;border-radius:50%;z-index:0;
  background:radial-gradient(ellipse at center,#2a1f0e 0%,#3a2b16 60%,#5a4526 100%);}
#in-dig{position:relative;z-index:1;height:230px;overflow:hidden;}
#in-lift{animation:in-dig 1.9s cubic-bezier(.33,.02,.28,1) both;}
#in-img{height:230px;width:auto;display:block;transform-origin:50% 100%;
  animation:in-plant .4s cubic-bezier(.34,1.56,.64,1) 1.75s both;
  filter:drop-shadow(0 14px 16px rgba(0,0,0,.12));}
#in-mound{position:absolute;left:50%;bottom:-14px;transform:translateX(-50%);
  width:168px;height:44px;border-radius:50%;z-index:3;
  background:radial-gradient(ellipse at 50% 35%,#a67c3e 0%,#8a6531 55%,#6f5026 100%);
  box-shadow:0 6px 14px rgba(80,60,20,.25);}
.in-clod{position:absolute;left:50%;bottom:10px;z-index:2;border-radius:50%;
  background:#7a5a2d;opacity:0;animation:in-clod .62s ease-out both;}
#in-word{display:flex;padding-bottom:6px;}
#in-word span{font-family:ui-rounded,'Arial Rounded MT Bold','Nunito',
  'Segoe UI',sans-serif;font-weight:800;font-size:96px;line-height:1;
  color:#e8b923;letter-spacing:-.02em;display:inline-block;opacity:0;
  animation:in-pop .42s cubic-bezier(.34,1.56,.64,1) both;}
/* Head-first dig-out: peek, sink back (digging), rise higher, sink, then fully
   surface. translateY is a % of the meerkat's own height, so 100% = fully below
   the ground clip. */
@keyframes in-dig{0%{transform:translateY(112%);}
  14%{transform:translateY(84%);}24%{transform:translateY(97%);}
  44%{transform:translateY(52%);}54%{transform:translateY(63%);}
  82%{transform:translateY(0%);}100%{transform:translateY(0%);}}
@keyframes in-plant{0%{transform:scaleY(1);}
  35%{transform:scale(1.06,.9);}70%{transform:scale(.98,1.03);}
  100%{transform:scale(1,1);}}
@keyframes in-clod{0%{opacity:0;transform:translate(-50%,0) scale(.4);}
  20%{opacity:1;}
  100%{opacity:0;transform:translate(calc(-50% + var(--dx)),var(--dy)) scale(1);}}
@keyframes in-pop{from{opacity:0;transform:scale(.2) translateY(24px);}
  to{opacity:1;transform:scale(1) translateY(0);}}
</style>
<div id="in">
  <div id="in-lockup">
    <div id="in-stage">
      <div id="in-hole"></div>
      <div id="in-dig"><div id="in-lift">
        <img id="in-img" src="/_anki/imgs/meercat.png" alt="">
      </div></div>
      <div id="in-mound"></div>
    </div>
    <div id="in-word"></div>
  </div>
</div>
<script>
(function(){
  var word=document.getElementById('in-word');
  var letters='MeerCAT';
  for(var i=0;i<letters.length;i++){
    var s=document.createElement('span');
    s.textContent=letters[i];
    s.style.animationDelay=(1.75+i*0.07)+'s';
    word.appendChild(s);
  }
  // Dirt clods flung out of the hole while the meerkat digs (staggered burst).
  var stage=document.getElementById('in-stage');
  for(var k=0;k<14;k++){
    var c=document.createElement('div');
    c.className='in-clod';
    var sz=(6+Math.random()*7)|0;
    c.style.width=sz+'px';c.style.height=sz+'px';
    c.style.setProperty('--dx',((Math.random()*150-75)|0)+'px');
    c.style.setProperty('--dy',(-45-(Math.random()*80|0))+'px');
    c.style.animationDelay=(0.15+Math.random()*1.35).toFixed(2)+'s';
    stage.appendChild(c);
  }
  setTimeout(function(){
    var el=document.getElementById('in');
    el.style.transition='opacity .45s ease';
    el.style.opacity='0';
    setTimeout(function(){if(window.pycmd)pycmd('introdone');},480);
  },3700);
})();
</script>
"""

_CSS = """
.cc-root{--cc-accent:var(--meercat-gold,#c99a1f);
  --cc-track:color-mix(in srgb, currentColor 14%, transparent);
  max-width:1600px;margin:0 auto;padding:8px 28px 44px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  text-align:left;color:var(--fg,#1a1a1a);}
.cc-tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:18px;}
.cc-tile{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:16px 16px 14px;display:flex;flex-direction:column;gap:2px;}
.cc-tile-v{font-size:1.8em;font-weight:800;line-height:1;}
.cc-tile-l{font-weight:600;margin-top:8px;}
.cc-tile-s{opacity:.6;font-size:.82em;}
.cc-ring{width:52px;height:52px;border-radius:50%;display:flex;align-items:center;
  justify-content:center;margin-bottom:4px;}
.cc-ring::after{content:'';position:absolute;width:38px;height:38px;border-radius:50%;
  background:var(--canvas-elevated,#f6f7f9);}
.cc-ring-v{position:relative;font-weight:800;font-size:.8em;}
.cc-readiness{background:var(--canvas-elevated,#f6f7f9);border:1px dashed var(--border,#d8d8d8);
  border-radius:14px;padding:16px 18px;margin-bottom:20px;}
.cc-readiness-label{font-weight:600;opacity:.7;font-size:.9em;}
.cc-readiness-locked{font-size:1.5em;font-weight:800;margin:2px 0;}
.cc-readiness-sub{opacity:.6;font-size:.85em;max-width:640px;}
.cc-scores{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:18px;}
/* Single combined headline box (projected MCAT + readiness). */
.cc-scores-one{grid-template-columns:1fr;max-width:520px;}
.cc-score-div{border-top:1px solid color-mix(in srgb,currentColor 12%,transparent);
  margin:16px 0 12px;}
.cc-ready-row{display:flex;align-items:baseline;gap:9px;}
.cc-ready-v{font-size:1.5em;font-weight:800;line-height:1;}
.cc-ready-sub{opacity:.6;font-weight:600;font-size:.85em;}
.cc-score{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:16px 18px;display:flex;flex-direction:column;gap:3px;}
.cc-score-locked{border-style:dashed;}
.cc-score-head{display:flex;align-items:center;gap:2px;}
.cc-score-label{font-weight:700;opacity:.72;font-size:.9em;letter-spacing:.01em;}
.cc-info-wrap{position:relative;display:inline-flex;align-items:center;margin-left:6px;}
/* Invisible bridge so the popup stays open while the cursor travels from the
   icon down into the box. */
.cc-info-wrap:hover::after{content:"";position:absolute;top:12px;left:-16px;
  width:360px;height:16px;}
.cc-info{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;
  border-radius:50%;background:var(--border,#c8c8c8);color:var(--canvas-elevated,#fff);
  font-size:10px;font-weight:700;font-style:italic;font-family:Georgia,'Times New Roman',serif;
  line-height:1;cursor:help;}
.cc-info-wrap:hover .cc-info{background:var(--cc-accent,#c99a1f);}
.cc-info-pop{position:absolute;top:24px;left:-10px;z-index:60;width:340px;max-height:64vh;
  overflow-y:auto;background:var(--canvas,#fff);border:1px solid var(--border,#dcdcdc);
  border-radius:12px;box-shadow:0 10px 30px rgba(0,0,0,.20);padding:14px 16px;
  font-weight:400;font-style:normal;font-size:.8rem;line-height:1.5;letter-spacing:normal;
  text-align:left;opacity:0;visibility:hidden;transform:translateY(-4px);
  transition:opacity .12s ease,transform .12s ease;pointer-events:none;}
.cc-info-wrap:hover .cc-info-pop{opacity:1;visibility:visible;transform:translateY(0);
  pointer-events:auto;}
.cc-info-pop h4{margin:0 0 8px;font-size:1.05em;font-weight:800;}
.cc-info-pop p{margin:0 0 8px;opacity:.85;}
.cc-info-pop code{background:var(--canvas-elevated,#eef0f2);padding:1px 5px;border-radius:5px;
  font-size:.92em;white-space:nowrap;}
.cc-info-empty{opacity:.6;font-style:italic;}
.cc-info-elo-list{margin-top:4px;}
.cc-info-elo-row{display:flex;justify-content:space-between;align-items:baseline;gap:10px;
  padding:4px 0;border-top:1px solid var(--border,#eee);}
.cc-info-elo-row.avg{border-top:2px solid var(--cc-accent,#c99a1f);font-weight:800;margin-top:2px;
  padding-top:6px;}
.cc-info-elo-name{opacity:.9;}
.cc-info-elo-sub{opacity:.5;}
.cc-info-elo-v{font-weight:700;font-variant-numeric:tabular-nums;}
/* Per-topic Elo chip + hover card on concept cards. */
.cc-concept{overflow:visible;}
.cc-elo-badge{margin-left:auto;}
.cc-elo-chip{display:inline-flex;align-items:center;justify-content:center;min-width:34px;
  padding:2px 8px;border-radius:999px;font-size:.78em;font-weight:800;
  font-variant-numeric:tabular-nums;cursor:help;color:var(--fg);
  background:color-mix(in srgb,var(--cc-accent,#c99a1f) 16%,transparent);
  border:1px solid color-mix(in srgb,var(--cc-accent,#c99a1f) 40%,transparent);}
.cc-elo-badge:hover .cc-elo-chip{background:color-mix(in srgb,var(--cc-accent,#c99a1f) 30%,transparent);}
/* Anchor this card's popup to the right edge (the chip sits on the right). */
.cc-elo-badge .cc-info-pop{left:auto;right:-10px;}
.cc-elo-badge:hover::after{left:auto;right:-16px;}
/* Sub-concept breakdown (Progress / concept detail). */
.cc-sub-list{margin:2px 0 18px;}
.cc-sub-row{display:flex;align-items:center;gap:12px;padding:9px 2px;
  border-top:1px solid var(--border,#eee);}
.cc-sub-row .cc-bar{flex:0 0 90px;}
.cc-sub-name{flex:1;font-weight:600;display:flex;flex-direction:column;gap:1px;}
.cc-sub-lvl{opacity:.55;font-size:.8em;font-weight:500;}
.cc-sub-elo{font-weight:800;font-variant-numeric:tabular-nums;min-width:44px;text-align:right;}
.cc-score-v{font-size:2.1em;font-weight:800;line-height:1.05;}
.cc-score-locked-v{font-size:1.4em;font-weight:800;opacity:.55;margin:2px 0;}
.cc-score-range{font-weight:600;opacity:.65;font-size:.86em;}
.cc-score-hint{opacity:.55;font-size:.8em;margin-top:2px;}
.cc-score-reason{opacity:.6;font-size:.82em;max-width:280px;}
@media (max-width:820px){.cc-scores{grid-template-columns:1fr;}}
.cc-mission{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:16px 18px;margin-bottom:18px;display:flex;align-items:center;
  gap:16px;}
.cc-mission-main{flex:1;}
.cc-mission-sub{opacity:.7;font-size:.92em;margin-top:2px;}
.cc-roi{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:14px 16px;margin-bottom:18px;}
.cc-roi-empty{border-style:dashed;display:flex;flex-direction:column;gap:4px;}
.cc-roi-title{font-weight:700;display:block;margin-bottom:10px;}
.cc-roi-hint{opacity:.6;font-size:.86em;}
.cc-chips{display:flex;flex-wrap:wrap;gap:8px;}
.cc-chip{display:inline-flex;align-items:center;gap:8px;padding:7px 12px;border-radius:999px;
  background:var(--canvas,#fff);border:1px solid var(--border,#e0e0e0);text-decoration:none;
  color:inherit;font-weight:600;font-size:.88em;}
.cc-chip:hover{border-color:var(--cc-accent);}
.cc-chip-sub{opacity:.55;font-weight:500;font-size:.85em;}
.cc-cols{display:grid;grid-template-columns:1.3fr 1fr;gap:16px;}
.cc-panel{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:14px 16px;}
.cc-panel-h{font-weight:700;margin-bottom:12px;}
.cc-strow{display:flex;align-items:center;gap:12px;padding:8px 6px;border-radius:9px;
  text-decoration:none;color:inherit;}
.cc-strow:hover{background:var(--cc-track);}
.cc-strow-name{flex:1;font-weight:600;display:flex;flex-direction:column;}
.cc-strow-subj{opacity:.5;font-weight:500;font-size:.78em;}
.cc-action{display:flex;flex-direction:column;padding:11px 12px;border-radius:10px;
  text-decoration:none;color:inherit;border:1px solid transparent;}
.cc-action:hover{background:var(--cc-track);border-color:var(--border,#e0e0e0);}
.cc-action-t{font-weight:700;}
.cc-action-s{opacity:.6;font-size:.84em;}
.cc-dot{width:10px;height:10px;border-radius:50%;flex:0 0 auto;background:#b0b0b0;}
.cc-dot.status-on-track,.status-on-track>.cc-dot{background:#3fb265;}
.cc-dot.status-gap,.status-gap>.cc-dot{background:#e05656;}
.cc-dot.status-unstudied,.status-unstudied>.cc-dot{background:#b0b0b0;}
.cc-bar{display:inline-block;width:96px;height:8px;border-radius:999px;
  background:var(--cc-track);overflow:hidden;flex:0 0 auto;}
.cc-barfill{display:block;height:100%;background:var(--cc-accent);border-radius:999px;}
.cc-barfill.muted{background:var(--cc-track);}
.cc-legend{display:flex;gap:16px;margin-bottom:16px;opacity:.75;font-size:.85em;}
.cc-leg{display:inline-flex;align-items:center;gap:6px;}
.cc-subject{margin-bottom:22px;}
.cc-subject-h{font-weight:800;font-size:1.05em;margin-bottom:10px;display:flex;
  align-items:center;gap:8px;}
.cc-subject-n{opacity:.5;font-weight:600;font-size:.75em;}
.cc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;}
.cc-concept{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:12px;padding:12px 13px;text-decoration:none;color:inherit;
  display:flex;flex-direction:column;gap:7px;}
.cc-concept:hover{border-color:var(--cc-accent);}
.cc-concept-top{display:flex;align-items:center;gap:8px;}
.cc-concept-name{font-weight:700;font-size:.95em;}
.cc-concept-meta{opacity:.55;font-size:.8em;}
.cc-concept-bar{display:flex;align-items:center;gap:8px;}
.cc-concept-prof{font-weight:700;font-size:.85em;opacity:.8;}
.cc-cov-row{display:flex;align-items:center;gap:12px;padding:8px 4px;}
.cc-cov-name{flex:1;font-weight:600;}
.cc-cov-row .cc-bar{width:200px;height:10px;}
.cc-cov-n{opacity:.6;font-size:.85em;width:54px;text-align:right;}
.cc-cov-panel{min-height:calc(100vh - 150px);display:flex;flex-direction:column;}
.cc-cov-wrap{flex:1;display:flex;gap:24px;align-items:center;justify-content:center;
  flex-wrap:wrap;}
.cc-radar{height:auto;overflow:visible;transition:flex-basis .2s,width .2s;
  width:min(760px,96%);flex:0 1 auto;}
.cc-cov-wrap.split{justify-content:flex-start;align-items:stretch;}
.cc-cov-wrap.split .cc-radar{width:min(560px,100%);flex:1 1 440px;}
.cc-cov-wrap:not(.split) .cc-cov-detail{display:none;}
.cc-ring{fill:none;stroke:color-mix(in srgb,currentColor 13%,transparent);stroke-width:1;}
.cc-axis{stroke:color-mix(in srgb,currentColor 13%,transparent);stroke-width:1;}
/* Coverage is drawn as golden rays stemming from the centre; each creeps
   outward toward its target on render (no vertex dots, no connecting polygon). */
.cc-dataray{stroke:var(--meercat-gold,#c99a1f);stroke-width:5;stroke-linecap:round;
  transform-box:view-box;transform-origin:350px 300px;
  animation:ccCreep 1.15s cubic-bezier(.22,.61,.36,1) both;}
@keyframes ccCreep{from{transform:scale(.02);opacity:.35;}
  to{transform:scale(1);opacity:1;}}
.cc-vtx{fill:var(--canvas-elevated,#fff);stroke:var(--meercat-gold,#c99a1f);
  stroke-width:2.5;cursor:pointer;transition:r .1s;}
.cc-vtx:hover{r:13;}
.cc-vtx.sel{fill:var(--meercat-gold,#c99a1f);stroke:var(--meercat-gold,#c99a1f);}
.cc-axlabel{fill:currentColor;font-size:13px;font-weight:600;cursor:pointer;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}
.cc-axlabel:hover{fill:var(--meercat-gold,#c99a1f);}
.cc-cov-detail{flex:1 1 250px;min-width:230px;align-self:stretch;
  background:var(--canvas,#fff);border:1px solid var(--border,#e6e6e6);
  border-radius:12px;padding:16px;display:flex;flex-direction:column;justify-content:center;}
.cc-cov-d-title{font-weight:800;font-size:1.25em;margin-bottom:6px;}
.cc-cov-d-stat{opacity:.7;font-size:.9em;margin-bottom:12px;}
.cc-cov-d-bar{height:9px;border-radius:999px;background:var(--cc-track);overflow:hidden;
  margin-bottom:16px;}
.cc-cov-d-bar span{display:block;height:100%;background:var(--cc-accent,#4c8bf5);
  border-radius:999px;}
.cc-cov-detail .cc-cta{margin-left:0;align-self:flex-start;}
.cc-back{display:inline-block;margin-bottom:14px;text-decoration:none;color:inherit;
  opacity:.7;font-weight:600;}
.cc-back:hover{opacity:1;}
.cc-detail-h{font-weight:800;font-size:1.5em;display:flex;align-items:center;gap:10px;
  margin-bottom:16px;}
.cc-detail-subj{opacity:.5;font-weight:600;font-size:.6em;}
.cc-stats{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin-bottom:22px;}
.cc-stat{background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:11px;padding:12px 10px;display:flex;flex-direction:column;gap:3px;}
.cc-stat-v{font-weight:800;font-size:1.1em;}
.cc-stat-k{opacity:.55;font-size:.78em;}
.cc-ladder{display:flex;gap:10px;}
.cc-step{flex:1;background:var(--canvas-elevated,#f6f7f9);border:1px solid var(--border,#e6e6e6);
  border-radius:12px;padding:13px 12px;display:flex;flex-direction:column;gap:5px;opacity:.55;}
.cc-step.done{opacity:.9;}
.cc-step.active{opacity:1;border-color:var(--cc-accent);
  box-shadow:0 0 0 2px color-mix(in srgb,var(--cc-accent) 30%,transparent);}
.cc-step-n{width:24px;height:24px;border-radius:50%;background:var(--cc-track);
  display:flex;align-items:center;justify-content:center;font-weight:800;font-size:.85em;}
.cc-step.active .cc-step-n{background:var(--cc-accent);color:#fff;}
.cc-step-t{font-weight:700;}
.cc-step-s{opacity:.6;font-size:.8em;}
.cc-empty{opacity:.6;font-size:.9em;padding:6px 2px;}
@media (max-width:820px){.cc-tiles{grid-template-columns:repeat(2,1fr);}
  .cc-cols{grid-template-columns:1fr;}.cc-stats{grid-template-columns:repeat(3,1fr);}
  .cc-ladder{flex-wrap:wrap;}}
"""
