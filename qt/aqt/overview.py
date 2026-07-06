# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
from __future__ import annotations

import html
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import aqt
import aqt.operations
from anki.collection import OpChanges
from anki.scheduler import UnburyDeck
from aqt import gui_hooks
from aqt.deckdescription import DeckDescriptionDialog
from aqt.deckoptions import display_options_for_deck
from aqt.operations import QueryOp
from aqt.operations.scheduling import (
    empty_filtered_deck,
    rebuild_filtered_deck,
    unbury_deck,
)
from aqt.sound import av_player
from aqt.toolbar import BottomBar
from aqt.utils import askUserDialog, openLink, tooltip, tr


class OverviewBottomBar:
    def __init__(self, overview: Overview) -> None:
        self.overview = overview


@dataclass
class OverviewContent:
    """Stores sections of HTML content that the overview will be
    populated with.

    Attributes:
        deck {str} -- Plain text deck name
        shareLink {str} -- HTML of the share link section
        desc {str} -- HTML of the deck description section
        table {str} -- HTML of the deck stats table section
    """

    deck: str
    shareLink: str
    desc: str
    table: str


# MeerCAT "you're all caught up" screen. Replaces the stock congrats page with a
# per-concept breakdown of what's actually been studied. Stats for a bucket are
# only revealed once the student clicks it (kept entirely client-side so there's
# no round-trip per click). __LIST__ / __DATA__ are filled in by Python.
_FINISHED_PAGE = """
<style>
  .mc-wrap { max-width: 860px; margin: 32px auto; padding: 0 20px;
    font-family: -apple-system, "Segoe UI", Roboto, sans-serif; }
  .mc-head { display: flex; align-items: center; gap: 14px; margin-bottom: 6px; }
  .mc-head img { width: 46px; height: 46px; object-fit: contain; }
  .mc-title { font-size: 26px; font-weight: 800;
    color: var(--meercat-gold, #c99a1f); }
  .mc-sub { color: var(--fg-subtle, #888); margin: 0 0 22px 2px; font-size: 14px; }
  .mc-grid { display: grid; grid-template-columns: 300px 1fr; gap: 18px;
    align-items: start; }
  .mc-list { display: flex; flex-direction: column; gap: 6px; max-height: 60vh;
    overflow-y: auto; padding-right: 4px; }
  .mc-b { display: flex; align-items: center; gap: 10px; width: 100%;
    text-align: left; padding: 10px 12px; border: 1px solid var(--border, #ddd);
    border-radius: 10px; background: var(--canvas-elevated, #fff); cursor: pointer;
    transition: border-color .12s, transform .06s; }
  .mc-b:hover { border-color: var(--meercat-gold, #c99a1f); }
  .mc-b.sel { border-color: var(--meercat-gold, #c99a1f);
    box-shadow: 0 0 0 2px var(--meercat-gold, #c99a1f) inset; }
  .mc-b-name { flex: 1; font-weight: 600; display: flex; flex-direction: column;
    line-height: 1.25; }
  .mc-b-sub { font-size: 11px; color: var(--fg-subtle, #999); font-weight: 400; }
  .mc-b-rev { font-size: 12px; color: var(--fg-subtle, #999);
    min-width: 22px; text-align: right; }
  .mc-dot { width: 10px; height: 10px; border-radius: 50%; flex: none; }
  .st-mastered { background: var(--meercat-gold, #c99a1f); }
  .st-on-track { background: #37a06a; }
  .st-gap { background: #d1495b; }
  .mc-detail { border: 1px solid var(--border, #ddd); border-radius: 12px;
    padding: 22px; background: var(--canvas-elevated, #fff); min-height: 200px; }
  .mc-empty { color: var(--fg-subtle, #999); font-size: 15px; text-align: center;
    padding: 40px 10px; }
  .mc-d-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 4px; }
  .mc-d-topic { font-size: 20px; font-weight: 800; }
  .mc-d-subject { font-size: 13px; color: var(--fg-subtle, #999); }
  .mc-badge { margin-left: auto; font-size: 12px; font-weight: 700;
    padding: 3px 10px; border-radius: 999px; color: #fff; }
  .b-mastered { background: var(--meercat-gold, #c99a1f); }
  .b-on-track { background: #37a06a; }
  .b-gap { background: #d1495b; }
  .mc-stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px;
    margin: 20px 0 4px; }
  .mc-stat { background: var(--canvas, #f6f6f6); border-radius: 10px;
    padding: 14px 12px; text-align: center; }
  .mc-v { display: block; font-size: 22px; font-weight: 800;
    color: var(--meercat-gold, #c99a1f); }
  .mc-k { display: block; font-size: 11px; text-transform: uppercase;
    letter-spacing: .05em; color: var(--fg-subtle, #999); margin-top: 2px; }
  .mc-note { margin-top: 14px; font-size: 14px; line-height: 1.5;
    color: var(--fg, #333); }
  .mc-none { color: var(--fg-subtle, #999); font-size: 14px; padding: 20px 4px; }
  .mc-foot { margin-top: 26px; display: flex; gap: 12px; }
  .mc-btn { padding: 9px 18px; border-radius: 8px; border: none; cursor: pointer;
    font-weight: 700; font-size: 14px; }
  .mc-btn-primary { background: var(--meercat-gold, #c99a1f); color: #fff; }
  .mc-btn-ghost { background: transparent; color: var(--fg, #333);
    border: 1px solid var(--border, #ccc); }
</style>
<div class="mc-wrap">
  <div class="mc-head">
    <img src="/_anki/imgs/meercat-head.png" alt="">
    <div class="mc-title">All caught up for now</div>
  </div>
  <p class="mc-sub">Here's every concept you've studied. Click one to see how it's tracking.</p>
  <div class="mc-grid">
    <div class="mc-list">__LIST__</div>
    <div class="mc-detail" id="mc-detail">
      <div class="mc-empty" id="mc-empty">Pick a concept on the left to see its stats.</div>
      <div id="mc-card" hidden>
        <div class="mc-d-head">
          <span class="mc-d-topic" id="mc-d-topic"></span>
          <span class="mc-d-subject" id="mc-d-subject"></span>
          <span class="mc-badge" id="mc-badge"></span>
        </div>
        <div class="mc-stats">
          <div class="mc-stat"><span class="mc-v" id="mc-v-cards"></span><span class="mc-k">Cards</span></div>
          <div class="mc-stat"><span class="mc-v" id="mc-v-reviews"></span><span class="mc-k">Reviews</span></div>
          <div class="mc-stat"><span class="mc-v" id="mc-v-questions"></span><span class="mc-k">Questions</span></div>
          <div class="mc-stat"><span class="mc-v" id="mc-v-memory"></span><span class="mc-k">Memory</span></div>
          <div class="mc-stat"><span class="mc-v" id="mc-v-prof"></span><span class="mc-k">Performance</span></div>
          <div class="mc-stat"><span class="mc-v" id="mc-v-status"></span><span class="mc-k">Status</span></div>
        </div>
        <div class="mc-note" id="mc-note"></div>
      </div>
    </div>
  </div>
  <div class="mc-foot">
    <button class="mc-btn mc-btn-primary" onclick="pycmd('practice')">Take a practice test</button>
    <button class="mc-btn mc-btn-ghost" onclick="pycmd('dashboard')">Open dashboard</button>
    <button class="mc-btn mc-btn-ghost" onclick="pycmd('decks')">Back to decks</button>
  </div>
</div>
<script>
  var MC_DATA = __DATA__;
  var MC_LABEL = { "mastered": "Mastered", "on-track": "On track", "gap": "False-confidence gap" };
  var MC_NOTE = {
    "mastered": "Memory and proven proficiency line up. Occasional trap checks only from here.",
    "on-track": "Progressing. Keep reviewing, then prove it on a practice test.",
    "gap": "You feel you know this, but application is shaky \\u2014 a targeted practice test here is high value."
  };
  function mcSel(i) {
    var d = MC_DATA[i];
    if (!d) return;
    var btns = document.querySelectorAll('.mc-b');
    for (var j = 0; j < btns.length; j++) btns[j].classList.toggle('sel', j === i);
    document.getElementById('mc-empty').hidden = true;
    document.getElementById('mc-card').hidden = false;
    document.getElementById('mc-d-topic').textContent = d.topic;
    document.getElementById('mc-d-subject').textContent = d.subject;
    var badge = document.getElementById('mc-badge');
    badge.textContent = MC_LABEL[d.status];
    badge.className = 'mc-badge b-' + d.status;
    document.getElementById('mc-v-cards').textContent = d.cards;
    document.getElementById('mc-v-reviews').textContent = d.reviews;
    document.getElementById('mc-v-questions').textContent = d.questions ? d.questions : '\\u2014';
    document.getElementById('mc-v-memory').textContent = (d.memory == null) ? '\\u2014' : d.memory.toFixed(1) + '/10';
    document.getElementById('mc-v-prof').textContent = (d.prof == null) ? '\\u2014' : Math.round(d.prof) + '%';
    var st = document.getElementById('mc-v-status');
    st.textContent = MC_LABEL[d.status];
    st.style.fontSize = '13px';
    document.getElementById('mc-note').textContent = MC_NOTE[d.status];
  }
</script>
"""


class Overview:
    "Deck overview."

    def __init__(self, mw: aqt.AnkiQt) -> None:
        self.mw = mw
        self.web = mw.web
        self.bottom = BottomBar(mw, mw.bottomWeb)
        self._refresh_needed = False

    def show(self) -> None:
        av_player.stop_and_clear_queue()
        self.web.set_bridge_command(self._linkHandler, self)
        self.mw.setStateShortcuts(self._shortcutKeys())
        self.refresh()

    def refresh(self) -> None:
        def success(_counts: tuple) -> None:
            self._refresh_needed = False
            self._renderPage()
            self._renderBottom()
            self.mw.web.setFocus()
            gui_hooks.overview_did_refresh(self)

        QueryOp(
            parent=self.mw, op=lambda col: col.sched.counts(), success=success
        ).run_in_background()

    def refresh_if_needed(self) -> None:
        if self._refresh_needed:
            self.refresh()

    def op_executed(
        self, changes: OpChanges, handler: object | None, focused: bool
    ) -> bool:
        if changes.study_queues:
            self._refresh_needed = True

        if focused:
            self.refresh_if_needed()

        return self._refresh_needed

    # Handlers
    ############################################################

    def _linkHandler(self, url: str) -> bool:
        if url == "study":
            self.mw.col.startTimebox()
            self.mw.moveToState("review")
            if self.mw.state == "overview":
                tooltip(tr.studying_no_cards_are_due_yet())
        elif url == "anki":
            print("anki menu")
        elif url == "opts":
            display_options_for_deck(self.mw.col.decks.current())
        elif url == "cram":
            aqt.dialogs.open("FilteredDeckConfigDialog", self.mw)
        elif url == "refresh":
            self.rebuild_current_filtered_deck()
        elif url == "empty":
            self.empty_current_filtered_deck()
        elif url == "decks":
            self.mw.moveToState("deckBrowser")
        elif url == "dashboard":
            self.mw.moveToState("dashboard")
        elif url == "practice":
            self._open_practice_test()
        elif url == "review":
            openLink(f"{aqt.appShared}info/{self.sid}?v={self.sidVer}")
        elif url in {"studymore", "customStudy"}:
            self.onStudyMore()
        elif url == "unbury":
            self.on_unbury()
        elif url == "description":
            self.edit_description()
        elif url.lower().startswith("http"):
            openLink(url)
        return False

    def _shortcutKeys(self) -> list[tuple[str, Callable]]:
        return [
            ("o", lambda: display_options_for_deck(self.mw.col.decks.current())),
            ("r", self.rebuild_current_filtered_deck),
            ("e", self.empty_current_filtered_deck),
            ("c", self.onCustomStudyKey),
            ("u", self.on_unbury),
        ]

    def _current_deck_is_filtered(self) -> int:
        return self.mw.col.decks.current()["dyn"]

    def rebuild_current_filtered_deck(self) -> None:
        rebuild_filtered_deck(
            parent=self.mw, deck_id=self.mw.col.decks.selected()
        ).run_in_background()

    def empty_current_filtered_deck(self) -> None:
        empty_filtered_deck(
            parent=self.mw, deck_id=self.mw.col.decks.selected()
        ).run_in_background()

    def onCustomStudyKey(self) -> None:
        if not self._current_deck_is_filtered():
            self.onStudyMore()

    def on_unbury(self) -> None:
        mode = UnburyDeck.Mode.ALL
        info = self.mw.col.sched.congratulations_info()
        if info.have_sched_buried and info.have_user_buried:
            opts = [
                tr.studying_manually_buried_cards(),
                tr.studying_buried_siblings(),
                tr.studying_all_buried_cards(),
                tr.actions_cancel(),
            ]

            diag = askUserDialog(tr.studying_what_would_you_like_to_unbury(), opts)
            diag.setDefault(0)
            ret = diag.run()
            if ret == opts[0]:
                mode = UnburyDeck.Mode.USER_ONLY
            elif ret == opts[1]:
                mode = UnburyDeck.Mode.SCHED_ONLY
            elif ret == opts[3]:
                return

        unbury_deck(
            parent=self.mw, deck_id=self.mw.col.decks.get_current_id(), mode=mode
        ).run_in_background()

    onUnbury = on_unbury

    # HTML
    ############################################################

    def _renderPage(self) -> None:
        deck = self.mw.col.decks.current()
        self.sid = deck.get("sharedFrom")
        if self.sid:
            self.sidVer = deck.get("ver", None)
            shareLink = '<a class=smallLink href="review">Reviews and Updates</a>'
        else:
            shareLink = ""
        if self.mw.col.sched._is_finished():
            self._show_finished_screen()
            return
        content = OverviewContent(
            deck=deck["name"],
            shareLink=shareLink,
            desc=self._desc(deck),
            table=self._table(),
        )
        gui_hooks.overview_will_render_content(self, content)
        content.deck = html.escape(content.deck)
        self.web.stdHtml(
            self._body % content.__dict__,
            css=["css/overview.css"],
            js=["js/vendor/jquery.min.js"],
            context=self,
        )

    def _open_practice_test(self) -> None:
        # No ad-hoc proficiency tests: the only test is the daily mini-test.
        # Extra study is random flashcards instead.
        self.mw.deckBrowser.start_random_practice()

    def _finished_buckets(self) -> list[dict[str, Any]]:
        """Per-concept stats for buckets the student has actually touched.

        Sourced entirely from the backend overview (single source of truth): we
        never invent numbers here. A bucket is included once it has at least one
        native review or one objective question answered.
        """
        try:
            resp = self.mw.col._backend.concept_overview()
        except Exception:
            return []
        buckets: list[dict[str, Any]] = []
        for cs in resp.concepts:
            if cs.review_count <= 0 and cs.questions_answered <= 0:
                continue
            # Memory/confidence is self-report first (native ease), falling back
            # to FSRS-derived memory; proficiency is the objective channel.
            if cs.has_reported:
                memory: float | None = cs.mean_reported
            elif cs.has_memory:
                memory = cs.memory
            else:
                memory = None
            prof: float | None = cs.proficiency if cs.has_proficiency else None
            felt_known = memory is not None and memory >= 7.0
            if cs.mastered:
                status = "mastered"
            elif prof is not None and prof < 60.0 and felt_known:
                # High self-report, weak objective performance: a false-confidence gap.
                status = "gap"
            else:
                status = "on-track"
            buckets.append(
                {
                    "topic": cs.topic or cs.subject or "General",
                    "subject": cs.subject or "",
                    "cards": cs.card_count,
                    "reviews": cs.review_count,
                    "memory": memory,
                    "prof": prof,
                    "questions": cs.questions_answered,
                    "status": status,
                }
            )
        # Surface weak areas first: gaps, then on-track, then mastered.
        rank = {"gap": 0, "on-track": 1, "mastered": 2}
        buckets.sort(key=lambda b: (rank[b["status"]], b["subject"], b["topic"]))
        return buckets

    def _show_finished_screen(self) -> None:
        buckets = self._finished_buckets()
        list_html = ""
        for i, b in enumerate(buckets):
            label = "✓" if b["status"] == "mastered" else str(b["reviews"])
            list_html += (
                f"<button class='mc-b' onclick='mcSel({i})'>"
                f"<span class='mc-dot st-{b['status']}'></span>"
                f"<span class='mc-b-name'>{html.escape(b['topic'])}"
                f"<span class='mc-b-sub'>{html.escape(b['subject'])}</span></span>"
                f"<span class='mc-b-rev'>{html.escape(label)}</span>"
                "</button>"
            )
        if not list_html:
            list_html = (
                "<div class='mc-none'>No studied concepts yet — review some cards "
                "and they'll show up here.</div>"
            )
        data_json = json.dumps(buckets)
        page = _FINISHED_PAGE.replace("__LIST__", list_html).replace(
            "__DATA__", data_json
        )
        self.web.stdHtml(page, context=self)

    def _desc(self, deck: dict[str, Any]) -> str:
        if deck["dyn"]:
            desc = tr.studying_this_is_a_special_deck_for()
            desc += f" {tr.studying_cards_will_be_automatically_returned_to()}"
            desc += f" {tr.studying_deleting_this_deck_from_the_deck()}"
        else:
            desc = deck.get("desc", "")
            if deck.get("md", False):
                desc = self.mw.col.render_markdown(desc)
        if not desc:
            return "<p>"
        if deck["dyn"]:
            dyn = "dyn"
        else:
            dyn = ""
        return f'<div class="descfont descmid description {dyn}">{desc}</div>'

    def _table(self) -> str:
        counts = list(self.mw.col.sched.counts())
        current_did = self.mw.col.decks.get_current_id()
        deck_node = self.mw.col.sched.deck_due_tree(current_did)

        if self.mw.col.v3_scheduler():
            assert deck_node is not None
            buried_new = deck_node.new_count - counts[0]
            buried_learning = deck_node.learn_count - counts[1]
            buried_review = deck_node.review_count - counts[2]
        else:
            buried_new = buried_learning = buried_review = 0
        buried_label = tr.studying_counts_differ()

        def number_row(title: str, klass: str, count: int, buried_count: int) -> str:
            buried = f"{buried_count:+}" if buried_count else ""
            return f"""
<div class="ov-row">
  <span class="ov-label">{title}</span>
  <span class="ov-val">
    <span class="{klass}">{count}</span>
    <span class="bury-count" title="{buried_label}">{buried}</span>
  </span>
</div>"""

        rows = "".join(
            [
                number_row(tr.actions_new(), "new-count", counts[0], buried_new),
                number_row(
                    tr.scheduling_learning(), "learn-count", counts[1], buried_learning
                ),
                number_row(
                    tr.studying_to_review(), "review-count", counts[2], buried_review
                ),
            ]
        )
        return f"""
<div class="ov-counts">{rows}</div>
<button id="study" class="ov-study" autofocus onclick="return pycmd('study')">
{tr.studying_study_now()}
</button>"""

    _body = """
<style>
.ov-wrap {
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  min-height: calc(100vh - 20px); gap: 22px; text-align: center;
  padding: 30px 20px; box-sizing: border-box;
}
.ov-title {
  font-size: clamp(2rem, 5vw, 3.2rem); font-weight: 800; margin: 0; letter-spacing: .5px;
}
.ov-counts {
  display: flex; flex-direction: column; gap: 12px; min-width: 300px;
  font-size: clamp(1.1rem, 2.4vw, 1.7rem);
}
.ov-row {
  display: flex; justify-content: space-between; gap: 40px;
  padding: 8px 18px; border-radius: 14px;
  background: color-mix(in srgb, currentColor 6%%, transparent);
  border: 1px solid color-mix(in srgb, currentColor 10%%, transparent);
}
.ov-label { font-weight: 600; opacity: .9; }
.ov-val { font-weight: 800; }
.ov-val .new-count, .ov-val .learn-count, .ov-val .review-count,
.ov-val .zero-count, .ov-val .bury-count { color: inherit !important; }
.ov-study {
  margin-top: 6px; font-size: clamp(1.1rem, 2.4vw, 1.5rem); font-weight: 800;
  padding: 15px 54px; border-radius: 999px !important; cursor: pointer;
  color: var(--meercat-ink, #3a2d00) !important; border: 0 !important;
  background: var(--meercat-gold, #c99a1f) !important;
  box-shadow: 0 6px 20px color-mix(in srgb, var(--meercat-gold, #c99a1f) 45%%, transparent);
  transition: filter .12s ease, transform .08s ease, box-shadow .15s ease;
}
.ov-study:hover {
  filter: brightness(1.06); transform: translateY(-2px);
  box-shadow: 0 10px 26px color-mix(in srgb, var(--meercat-gold, #c99a1f) 55%%, transparent);
}
.ov-study:active { transform: translateY(0); filter: brightness(.98); }
.description { max-width: 640px; opacity: .85; }
</style>
<div class="ov-wrap">
  <div class="ov-title">%(deck)s</div>
  %(desc)s
  %(table)s
  %(shareLink)s
</div>
"""

    def edit_description(self) -> None:
        DeckDescriptionDialog(self.mw)

    # Bottom area
    ######################################################################

    def _renderBottom(self) -> None:
        # The lower Options / Custom Study / Description bar is removed entirely
        # to keep the study screen clean; those actions live in the menu.
        self.mw.bottomWeb.setVisible(False)

    # Studying more
    ######################################################################

    def onStudyMore(self) -> None:
        import aqt.customstudy

        aqt.customstudy.CustomStudy.fetch_data_and_show(self.mw)
