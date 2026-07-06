# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Practice-test surface (False Confidence Fix, Step 2 — Proficiency).

Memory (Step 1) is self-report-driven and left to FSRS. This surface drives the
second, independent axis: objective performance on application questions.

It renders as a full-screen in-app page (its own main-window state), not a
popup dialog, so it matches the rest of the MeerCAT UI. The backend builds a
fresh, weak-first test (mostly plain "core" items near ~80% success on your
weakest studied concepts, with some harder "stretch" probes and a few easy
"review" checks). Each answered question is sent back to the backend, which
updates every concept the item is tagged with (a multi-concept item updates
each). Only objective correctness moves that score — this UI never sends a
self-report, and answer time and keystroke activity are not collected.

When the test finishes, a conservative *mixer* reintroduces cards from concepts
whose objective proficiency is low, using Anki's supported `set_due_date`
reschedule. That injects reviews (revlog-visible) without ever touching FSRS
memory state — the worst case is a few extra reviews, never fewer.
"""

from __future__ import annotations

import html
import random
import traceback
from dataclasses import dataclass
from datetime import date
from typing import Any

from anki import confidence_pb2
from anki.cards import CardId
from aqt import meercat_ai
from aqt.operations import CollectionOp
from aqt.utils import tooltip

# Reintroduce cards for a concept only once it has at least this many objective
# answers AND its proficiency is below the threshold — conservative by design,
# so we never pull a strong student's cards back on a single fluke.
_MIX_MIN_QUESTIONS = 2
_MIX_PROFICIENCY_THRESHOLD = 60.0
# Cap how many cards a single test can reintroduce, so study time is never
# meaningfully taxed.
_MIX_MAX_CARDS = 12


@dataclass
class _Choice:
    text: str
    original_index: int


@dataclass
class _PresentedQuestion:
    question_id: int
    bucket: str
    subject: str
    topic: str
    difficulty: int
    # SIRS/CARS skill ("S1" recall -> Memory Elo; else Reasoning Elo).
    skill: str
    # Answer-option count for the guessing-aware Elo (floor 1/k).
    k_options: int
    stem: str
    choices: list[_Choice]
    correct_index: int  # original index of the correct choice
    # Item rating on the 1000-3000 scale; the backend uses it to score the Elo
    # step (0 => derive from tier).
    target_elo: float
    # Every concept this (possibly multi-concept) item is tagged with; the
    # outcome updates each one as a full independent match.
    buckets: list[str]
    # Media filename of a deterministically-rendered figure (empty => text-only).
    image: str
    # Provenance: "ai_solver" => solver-verified AI item (badged); else curated.
    source: str = ""


class PracticeTest:
    """Full-screen practice-test surface rendered into the main web view."""

    def __init__(self, mw: Any) -> None:
        self.mw = mw
        self.web = mw.web
        self._questions: list[_PresentedQuestion] = []
        self._index = 0
        self._answered = False
        self._correct_count = 0
        self._selected = -1
        self._last_correct = False
        # Warn at most once per surface if saving an outcome ever fails.
        self._record_warned = False
        # Per-question outcomes for this attempt, persisted (synced) on finish.
        self._outcomes: list[confidence_pb2.TestQuestionOutcome] = []
        # Resume support: leaving a test mid-way pauses it (rather than
        # discarding), so returning picks up the same questions where you left
        # off. Per-question Elo is saved as you answer, independent of this.
        self._paused = False
        self._session_day: str | None = None
        # Set by the dashboard before launching a daily mini-test; captured into
        # _session_focus at fetch time so resume can't mis-attribute completion.
        self._daily_focus: dict | None = None
        self._session_focus: dict | None = None

    # Lifecycle
    ##########################################################################

    def show(self) -> None:
        """Resume a paused test, or fetch a fresh one (else bounce to dashboard)."""
        self.web.set_bridge_command(self._link_handler, self)
        # Resume an in-progress test that was exited without finishing, so leaving
        # (e.g. back to the dashboard) never loses your place or makes you retake
        # questions. Only resume the same day's session; a stale one is dropped.
        if self._can_resume():
            self._paused = False
            self._render()
            return
        # Capture the entry's focus into the session now, so the (transient)
        # _daily_focus can't later mis-mark a resumed plain test as the daily one.
        self._session_focus = self._daily_focus
        questions = self._fetch_questions()
        if not questions:
            # _fetch_questions already explained why via a tooltip.
            self.mw.moveToState("dashboard")
            return
        self._questions = questions
        self._index = 0
        self._correct_count = 0
        self._answered = False
        self._selected = -1
        self._outcomes = []
        self._record_warned = False
        self._paused = False
        self._session_day = date.today().isoformat()
        self._render()

    def pause_if_active(self) -> None:
        """Leaving the test surface: keep an unfinished test so returning resumes
        it. Runs on every exit (in-page button, toolbar, or nav). A finished test
        has already cleared its questions, so it is never re-paused here."""
        if self._questions and self._index < len(self._questions):
            self._paused = True

    def _can_resume(self) -> bool:
        """A same-day, unfinished test is paused and can be picked back up."""
        return (
            self._paused
            and bool(self._questions)
            and self._index < len(self._questions)
            and self._session_day == date.today().isoformat()
        )

    def paused_progress(self) -> tuple[int, int] | None:
        """(#answered, total) if a test is paused and resumable today, else None.
        Lets the dashboard show a 'Resume' CTA that reflects saved progress."""
        if self._can_resume():
            return self._index, len(self._questions)
        return None

    def _fetch_questions(self) -> list[_PresentedQuestion]:
        # A daily-plan test focuses on that day's subject (weakest subtopics),
        # with per-subtopic Elo-matched difficulty; a plain practice test does not.
        focus = self._session_focus
        n = int(focus.get("length", 10)) if focus else 10
        try:
            if focus:
                resp = self.mw.col._backend.generate_proficiency_test(
                    max_questions=n,
                    focus_subject=focus.get("subject", ""),
                    focus_ratio=float(focus.get("ratio", 0.7)),
                )
            else:
                resp = self.mw.col._backend.generate_proficiency_test(
                    max_questions=n, focus_subject="", focus_ratio=0.0
                )
        except Exception as exc:
            tooltip(f"Could not build a practice test: {exc}", parent=self.mw)
            return []
        # Replace baseline items with AI-authored, Elo-targeted, grounded ones
        # where possible (concepts that have a real Elo). Never raises: any
        # failure leaves the baseline item in place.
        resp = meercat_ai.augment_test(self.mw, resp, n)
        if not resp.questions:
            reason = resp.reason or "No questions available for your concepts yet."
            tooltip(reason, parent=self.mw, period=4000)
            return []

        presented: list[_PresentedQuestion] = []
        for q in resp.questions:
            choices = [
                _Choice(text=c.text, original_index=i) for i, c in enumerate(q.choices)
            ]
            if not choices:
                # No renderable options — skip.
                continue
            random.shuffle(choices)
            # Every tagged concept (a multi-concept item lists 2-3); fall back to
            # the primary bucket for a plain single-concept item.
            buckets = [c.bucket for c in q.concepts] or [q.bucket]
            presented.append(
                _PresentedQuestion(
                    question_id=q.id,
                    bucket=q.bucket,
                    subject=q.subject,
                    topic=q.topic,
                    difficulty=q.difficulty,
                    skill=q.skill,
                    k_options=q.k_options,
                    stem=q.stem,
                    choices=choices,
                    correct_index=q.correct_index,
                    target_elo=q.target_elo,
                    buckets=buckets,
                    image=q.image,
                    source=q.source,
                )
            )
        return presented

    # Rendering
    ##########################################################################

    def _render(self) -> None:
        q = self._questions[self._index]
        total = len(self._questions)

        progress = f"Question {self._index + 1} of {total}"

        topic = "{} &mdash; {}".format(
            html.escape(q.subject.replace("_", " ")),
            html.escape(q.topic.replace("_", " ")),
        )
        # Clearly flag AI-generated (solver-verified) items vs curated ones.
        badge = (
            "<span class='pt-badge-ai' title='Auto-generated and solver-verified. "
            "Difficulty is still calibrating from your answers.'>AI-generated</span>"
            if q.source == "ai_solver"
            else ""
        )
        # Deterministically-rendered figure (never an AI-drawn image), served
        # from the collection media folder. Empty for text-only items.
        figure_html = (
            f"<div class='pt-figure'><img src='{html.escape(q.image)}' alt='figure'></div>"
            if q.image
            else ""
        )

        # Passage-based items (CARS, and any multi-paragraph stem) fold the whole
        # source passage into the stem with the question as the final paragraph.
        # Render the passage as its own scrollable block with real paragraph
        # breaks, and the question distinctly below it, so the question is obvious
        # instead of buried at the end of a wall of text.
        stem_text = q.stem.strip()
        if "\n\n" in stem_text:
            passage, question = stem_text.rsplit("\n\n", 1)
            paras = ""
            for p in passage.split("\n\n"):
                p = p.strip()
                if p:
                    paras += "<p>" + html.escape(p).replace("\n", "<br>") + "</p>"
            stem_html = (
                "<div class='pt-passage-label'>Passage</div>"
                f"<div class='pt-passage'>{paras}</div>"
                f"<div class='pt-question'>{html.escape(question.strip())}</div>"
            )
        else:
            stem_html = f"<div class='pt-question'>{html.escape(stem_text)}</div>"

        choices_html = ""
        for i, ch in enumerate(q.choices):
            classes = "pt-choice"
            attrs = f'onclick="ptSelect({i})"'
            if self._answered:
                attrs = "disabled"
                if ch.original_index == q.correct_index:
                    classes += " correct"
                elif i == self._selected:
                    classes += " wrong"
            elif i == self._selected:
                classes += " selected"
            choices_html += (
                f"<button class='{classes}' data-i='{i}' {attrs}>"
                "<span class='pt-bullet'></span>"
                f"<span class='pt-choice-t'>{html.escape(ch.text)}</span>"
                "</button>"
            )

        if self._answered:
            fb_class, fb_text = self._feedback(q)
            feedback = f"<div class='pt-feedback {fb_class}'>{fb_text}</div>"
            last = self._index == total - 1
            label = "Finish" if last else "Next question"
            actions = (
                "<div class='pt-actions'>"
                f"<button class='pt-btn' onclick=\"pycmd('pt:next')\">{label}</button>"
                "</div>"
            )
        else:
            feedback = "<div class='pt-feedback'></div>"
            actions = (
                "<div class='pt-actions'>"
                "<span class='pt-nudge' id='ptNudge'>Pick an answer first.</span>"
                "<button class='pt-btn' onclick='ptSubmit()'>Submit</button>"
                "</div>"
            )

        body = f"""
<div class="pt-wrap">
  <div class="pt-top">
    <button class="pt-back" onclick="pycmd('pt:exit')">&larr; Dashboard</button>
    <div class="pt-spacer"></div>
    <div class="pt-progress">{progress}</div>
  </div>
  <div class="pt-card">
    <div class="pt-topic">{topic}{badge}</div>
    <div class="pt-stem">{stem_html}</div>
    {figure_html}
    <div class="pt-choices">{choices_html}</div>
    {feedback}
    {actions}
  </div>
</div>
<script>
var ptSel = {self._selected};
function ptSelect(i){{
  ptSel = i;
  document.querySelectorAll('.pt-choice').forEach(function(e){{
    e.classList.toggle('selected', parseInt(e.dataset.i, 10) === i);
  }});
  var n = document.getElementById('ptNudge');
  if (n) {{ n.classList.remove('show'); }}
}}
function ptSubmit(){{
  if (ptSel < 0) {{
    var n = document.getElementById('ptNudge');
    if (n) {{ n.classList.add('show'); }}
    return;
  }}
  pycmd('pt:submit:' + ptSel);
}}
</script>
"""
        self.web.stdHtml(f"<style>{_CSS}</style>{body}", context=self)

    def _feedback(self, q: _PresentedQuestion) -> tuple[str, str]:
        if self._last_correct:
            return "ok", "Correct."
        # Plain MCQ feedback: just point to the right answer, no misconception
        # labels or trap framing.
        correct = next(
            (c for c in q.choices if c.original_index == q.correct_index), None
        )
        if correct is not None:
            return (
                "bad",
                f"Not quite — the correct answer is {html.escape(correct.text)}.",
            )
        return "bad", "Not quite."

    # Events
    ##########################################################################

    def _link_handler(self, url: str) -> Any:
        if url == "pt:exit":
            # Leaving pauses (not discards) via _practiceTestCleanup, so returning
            # resumes where you left off. Answers are already saved as you go.
            self.mw.moveToState("dashboard")
        elif url.startswith("pt:submit:"):
            try:
                idx = int(url[len("pt:submit:") :])
            except ValueError:
                return False
            self._submit(idx)
        elif url == "pt:next":
            self._advance()
        return False

    def _submit(self, display_index: int) -> None:
        if self._answered:
            return
        q = self._questions[self._index]
        if display_index < 0 or display_index >= len(q.choices):
            return
        chosen = q.choices[display_index]
        correct = chosen.original_index == q.correct_index

        self._record_outcome(q, correct)
        self._outcomes.append(
            confidence_pb2.TestQuestionOutcome(
                question_id=q.question_id,
                bucket=q.bucket,
                difficulty=q.difficulty,
                skill=q.skill,
                correct=correct,
            )
        )
        self._answered = True
        self._selected = display_index
        self._last_correct = correct
        if correct:
            self._correct_count += 1
        self._render()

    def _record_outcome(self, q: _PresentedQuestion, correct: bool) -> None:
        try:
            self.mw.col._backend.record_question_outcome(
                question_id=q.question_id,
                correct=correct,
                chosen_misconception="",  # deprecated/unused, but a required kwarg
                bucket=q.bucket,
                difficulty=q.difficulty,
                skill=q.skill,
                k_options=q.k_options,
                target_elo=q.target_elo,
                buckets=q.buckets,
            )
        except Exception as exc:
            # Recording must never crash the test flow, but a silent failure
            # here previously hid a real bug (proficiency simply never moved).
            # Surface it instead: log it and warn once so it's never invisible.
            traceback.print_exc()
            if not self._record_warned:
                self._record_warned = True
                tooltip(
                    f"Couldn't save that answer to your proficiency: {exc}",
                    parent=self.mw,
                    period=5000,
                )

    def _advance(self) -> None:
        if self._index < len(self._questions) - 1:
            self._index += 1
            self._answered = False
            self._selected = -1
            self._render()
        else:
            self._finish()

    def _finish(self) -> None:
        total = len(self._questions)
        correct = self._correct_count
        # Test is complete: clear resume state (and questions, so the leave-hook
        # below never mistakes this finish for an exit and re-pauses it).
        self._paused = False
        self._session_day = None
        self._questions = []
        self._bump_tests_taken()
        self._record_attempt(total, correct)
        self._run_mixer()
        # Daily-plan mini-test finished: advance to the next focus subject's
        # flashcards (near-exam days have several cycles), or mark the day done.
        if self._session_focus:
            try:
                from aqt import study_plan

                study_plan.advance_after_test(self.mw.col)
            except Exception:
                pass
        self._session_focus = None
        self._daily_focus = None
        self.mw.moveToState("dashboard")
        tooltip(
            f"Practice test complete: {correct}/{total} correct.",
            parent=self.mw,
            period=3000,
        )

    def _bump_tests_taken(self) -> None:
        """Increment the all-time completed-test counter (dashboard tile)."""
        try:
            taken = int(self.mw.col.get_config("meercatTestsTaken", 0) or 0)
            self.mw.col.set_config("meercatTestsTaken", taken + 1)
        except Exception:
            pass

    def _record_attempt(self, total: int, correct: int) -> None:
        """Persist this attempt (what was asked + how it went) into the synced
        collection config via the backend, so test history travels to every
        client. Best-effort: a failure here never blocks finishing the test."""
        if not self._outcomes:
            return
        try:
            attempt = confidence_pb2.TestAttempt(
                total=total,
                correct=correct,
                outcomes=self._outcomes,
            )
            self.mw.col._backend.record_test_attempt(attempt)
        except Exception:
            traceback.print_exc()

    # Mixer
    ##########################################################################

    def _run_mixer(self) -> None:
        """Reintroduce cards from low-proficiency concepts (conservatively).

        Uses the supported `set_due_date` reschedule (revlog-visible), so it
        only ever *adds* reviews — FSRS memory state is untouched.
        """
        try:
            card_ids = self._low_proficiency_card_ids()
        except Exception:
            return
        if not card_ids:
            return

        def on_success(_: Any) -> None:
            tooltip(
                f"Mixed {len(card_ids)} card(s) from weak concepts back into your queue.",
                parent=self.mw,
                period=3500,
            )

        CollectionOp(
            self.mw,
            lambda col: col.sched.set_due_date(card_ids, "0"),
        ).success(on_success).run_in_background()

    def _low_proficiency_card_ids(self) -> list[CardId]:
        resp = self.mw.col._backend.concept_overview()
        weak_tags: list[str] = []
        for cs in resp.concepts:
            if (
                cs.has_proficiency
                and cs.questions_answered >= _MIX_MIN_QUESTIONS
                and cs.proficiency < _MIX_PROFICIENCY_THRESHOLD
                and not cs.mastered
            ):
                tag = cs.bucket[4:] if cs.bucket.startswith("tag:") else cs.bucket
                weak_tags.append(tag)
        if not weak_tags:
            return []

        card_ids: list[CardId] = []
        for tag in weak_tags:
            remaining = _MIX_MAX_CARDS - len(card_ids)
            if remaining <= 0:
                break
            # Match the hierarchical topic tag exactly.
            search = f'"tag:{tag}"'
            found = self.mw.col.find_cards(search)
            card_ids.extend(found[:remaining])
        return card_ids


_CSS = """
.pt-wrap{min-height:100vh;box-sizing:border-box;padding:26px 20px 48px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:var(--fg);}
.pt-top{display:flex;align-items:center;gap:12px;max-width:820px;margin:0 auto 20px;}
.pt-spacer{flex:1;}
.pt-back{background:transparent;color:inherit;cursor:pointer;font-weight:600;
  font-size:.9em;padding:8px 14px;border-radius:10px;
  border:1px solid color-mix(in srgb,currentColor 18%,transparent);
  transition:background .12s;}
.pt-back:hover{background:color-mix(in srgb,currentColor 7%,transparent);}
.pt-progress{opacity:.6;font-size:.9em;font-weight:600;}
.pt-card{max-width:820px;margin:0 auto;border-radius:20px;padding:30px 32px 24px;
  box-sizing:border-box;width:100%;
  background:var(--canvas-elevated,#ffffff);
  border:1px solid var(--border,#e6e6e6);
  box-shadow:0 12px 34px rgba(0,0,0,.06);}
.pt-topic{font-weight:700;font-size:.92em;opacity:.72;margin-bottom:8px;
  letter-spacing:.01em;}
.pt-badge-ai{display:inline-block;margin-left:8px;padding:2px 9px;border-radius:11px;
  font-size:.74em;font-weight:800;letter-spacing:.02em;vertical-align:middle;cursor:help;
  color:#7c3aed;background:rgba(124,58,237,.12);border:1px solid rgba(124,58,237,.4);}
.pt-stem{margin:4px 0 22px;}
.pt-passage-label{font-size:.72em;font-weight:800;letter-spacing:.06em;
  text-transform:uppercase;opacity:.5;margin:0 2px 6px;}
.pt-passage{max-height:40vh;overflow-y:auto;margin:0 0 18px;padding:16px 20px;
  border:1px solid var(--border,#e6e6e6);border-radius:14px;
  background:color-mix(in srgb,currentColor 3%,transparent);
  font-size:1.02em;line-height:1.64;}
.pt-passage p{margin:0 0 13px;}
.pt-passage p:last-child{margin-bottom:0;}
.pt-question{font-size:1.25em;font-weight:700;line-height:1.5;}
.pt-figure{margin:0 0 22px;text-align:center;}
.pt-figure img{max-width:100%;height:auto;border-radius:12px;
  border:1px solid var(--border,#e6e6e6);background:#fff;padding:8px;}
.pt-choices{display:flex;flex-direction:column;gap:11px;}
.pt-choice{display:flex;align-items:center;gap:14px;width:100%;box-sizing:border-box;
  text-align:left;font:inherit;font-size:1.03em;color:inherit;cursor:pointer;
  padding:15px 17px;border-radius:13px;
  background:color-mix(in srgb,currentColor 3%,transparent);
  border:1.5px solid color-mix(in srgb,currentColor 12%,transparent);
  transition:border-color .12s,background .12s;}
.pt-choice:hover{border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 55%,transparent);}
.pt-choice .pt-bullet{flex:0 0 auto;width:20px;height:20px;border-radius:50%;
  border:2px solid color-mix(in srgb,currentColor 32%,transparent);
  transition:border-color .12s,background .12s;}
.pt-choice-t{flex:1;}
.pt-choice.selected{border-color:var(--meercat-gold,#c99a1f);
  background:color-mix(in srgb,var(--meercat-gold,#c99a1f) 12%,transparent);}
.pt-choice.selected .pt-bullet{border-color:var(--meercat-gold,#c99a1f);
  background:var(--meercat-gold,#c99a1f);
  box-shadow:inset 0 0 0 3px var(--canvas-elevated,#fff);}
.pt-choice.correct{border-color:#2e9e5b;
  background:color-mix(in srgb,#2e9e5b 15%,transparent);}
.pt-choice.correct .pt-bullet{border-color:#2e9e5b;background:#2e9e5b;
  box-shadow:inset 0 0 0 3px var(--canvas-elevated,#fff);}
.pt-choice.wrong{border-color:#d1495b;
  background:color-mix(in srgb,#d1495b 13%,transparent);}
.pt-choice.wrong .pt-bullet{border-color:#d1495b;background:#d1495b;
  box-shadow:inset 0 0 0 3px var(--canvas-elevated,#fff);}
.pt-choice[disabled]{cursor:default;}
.pt-feedback{min-height:1.3em;margin:20px 0 2px;font-size:1em;font-weight:600;}
.pt-feedback.ok{color:#2e9e5b;}
.pt-feedback.bad{color:#d1495b;}
.pt-actions{display:flex;align-items:center;justify-content:flex-end;
  gap:14px;margin-top:22px;}
.pt-nudge{margin-right:auto;color:#d1495b;font-size:.85em;font-weight:600;
  opacity:0;transition:opacity .15s;}
.pt-nudge.show{opacity:1;}
.pt-btn{background:var(--meercat-gold,#c99a1f);color:var(--meercat-ink,#3a2d00);
  border:0;border-radius:13px;padding:13px 32px;font-weight:800;font-size:1.03em;
  cursor:pointer;
  box-shadow:0 5px 16px color-mix(in srgb,var(--meercat-gold,#c99a1f) 42%,transparent);
  transition:filter .12s,transform .06s;}
.pt-btn:hover{filter:brightness(1.06);}
.pt-btn:active{transform:translateY(1px);}
"""
