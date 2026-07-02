# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Practice-test surface (False Confidence Fix, Step 2 — Proficiency).

Memory (Step 1) is self-report-driven and left to FSRS. This surface drives the
second, independent axis: objective performance on application questions.

It renders as a full-screen in-app page (its own main-window state), not a
popup dialog, so it matches the rest of the MeerCAT UI. The backend builds an
adaptive, stratified test (calibration checks on high-confidence-but-untested
concepts first, remediation on weak ones, and misconception traps once a concept
looks mastered). Each answered question is sent back to the backend, which
updates the concept's proficiency (Elo). Only objective correctness moves that
score — this UI never sends a self-report, and answer time and keystroke
activity are not collected.

When the test finishes, a conservative *mixer* reintroduces cards from concepts
whose objective proficiency is low, using Anki's supported `set_due_date`
reschedule. That injects reviews (revlog-visible) without ever touching FSRS
memory state — the worst case is a few extra reviews, never fewer.
"""

from __future__ import annotations

import html
import random
from dataclasses import dataclass
from typing import Any

from anki.cards import CardId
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
    misconception: str
    original_index: int


@dataclass
class _PresentedQuestion:
    question_id: int
    bucket: str
    subject: str
    topic: str
    difficulty: int
    stem: str
    choices: list[_Choice]
    correct_index: int  # original index of the correct choice
    is_trap: bool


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
        self._last_chosen: _Choice | None = None

    # Lifecycle
    ##########################################################################

    def show(self) -> None:
        """Fetch a fresh test and render it, or bounce back to the dashboard."""
        self.web.set_bridge_command(self._link_handler, self)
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
        self._render()

    def _fetch_questions(self) -> list[_PresentedQuestion]:
        try:
            resp = self.mw.col._backend.generate_proficiency_test(max_questions=10)
        except Exception as exc:
            tooltip(f"Could not build a practice test: {exc}", parent=self.mw)
            return []
        if not resp.questions:
            reason = resp.reason or "No questions available for your concepts yet."
            tooltip(reason, parent=self.mw, period=4000)
            return []

        presented: list[_PresentedQuestion] = []
        for q in resp.questions:
            choices = [
                _Choice(text=c.text, misconception=c.misconception, original_index=i)
                for i, c in enumerate(q.choices)
            ]
            if not choices:
                # No renderable options (e.g. a future FRQ item) — skip for now.
                continue
            random.shuffle(choices)
            presented.append(
                _PresentedQuestion(
                    question_id=q.id,
                    bucket=q.bucket,
                    subject=q.subject,
                    topic=q.topic,
                    difficulty=q.difficulty,
                    stem=q.stem,
                    choices=choices,
                    correct_index=q.correct_index,
                    is_trap=q.is_trap,
                )
            )
        return presented

    # Rendering
    ##########################################################################

    def _render(self) -> None:
        q = self._questions[self._index]
        total = len(self._questions)

        progress = f"Question {self._index + 1} of {total}"
        if q.is_trap:
            progress += " &middot; <span class='pt-trap'>misconception check</span>"

        topic = "{} &mdash; {}".format(
            html.escape(q.subject.replace("_", " ")),
            html.escape(q.topic.replace("_", " ")),
        )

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
    <div class="pt-topic">{topic}</div>
    <div class="pt-stem">{html.escape(q.stem)}</div>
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
        msg = "Not quite."
        ch = self._last_chosen
        if ch and ch.misconception:
            # Name the misconception the distractor was mined from — the whole
            # point of misconception-tagged distractors (FCI-style diagnosis).
            msg += (
                " That choice reflects a common misconception: "
                f"{html.escape(ch.misconception)}."
            )
        if q.is_trap:
            # A confident slip on a spot-check: the highest-ROI moment to correct
            # (hypercorrection), so make it land rather than glossing over it.
            msg += (
                " This was a spot-check on a concept you'd shown mastery of "
                "— worth a careful second look."
            )
        return "bad", msg

    # Events
    ##########################################################################

    def _link_handler(self, url: str) -> Any:
        if url == "pt:exit":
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

        self._record_outcome(q, correct, chosen.misconception)
        self._answered = True
        self._selected = display_index
        self._last_correct = correct
        self._last_chosen = chosen
        if correct:
            self._correct_count += 1
        self._render()

    def _record_outcome(
        self, q: _PresentedQuestion, correct: bool, misconception: str
    ) -> None:
        try:
            self.mw.col._backend.record_question_outcome(
                question_id=q.question_id,
                correct=correct,
                chosen_misconception="" if correct else misconception,
                bucket=q.bucket,
                difficulty=q.difficulty,
            )
        except Exception:
            # Never let recording interfere with the test flow.
            pass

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
        self._run_mixer()
        self.mw.moveToState("dashboard")
        tooltip(
            f"Practice test complete: {correct}/{total} correct.",
            parent=self.mw,
            period=3000,
        )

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
.pt-trap{color:var(--meercat-gold,#c99a1f);font-weight:700;}
.pt-card{max-width:820px;margin:0 auto;border-radius:20px;padding:30px 32px 24px;
  box-sizing:border-box;width:100%;
  background:var(--canvas-elevated,#ffffff);
  border:1px solid var(--border,#e6e6e6);
  box-shadow:0 12px 34px rgba(0,0,0,.06);}
.pt-topic{font-weight:700;font-size:.92em;opacity:.72;margin-bottom:8px;
  letter-spacing:.01em;}
.pt-stem{font-size:1.35em;font-weight:600;line-height:1.45;margin:4px 0 24px;}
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
