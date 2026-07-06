# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import html
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import aqt
import aqt.operations
from anki.collection import Collection, OpChanges
from anki.decks import DeckCollapseScope, DeckId, DeckTreeNode, FilteredDeckConfig
from anki.utils import ids2str
from aqt import AnkiQt, gui_hooks
from aqt.operations import QueryOp
from aqt.operations.deck import (
    add_deck_dialog,
    remove_decks,
    rename_deck,
    reparent_decks,
    set_current_deck,
    set_deck_collapsed,
)
from aqt.operations.scheduling import add_or_update_filtered_deck
from aqt.qt import *
from aqt.sound import av_player
from aqt.toolbar import BottomBar
from aqt.utils import getOnlyText, openLink, shortcut, showInfo, tr

# MeerCAT-themed styling for the per-deck popup menu (Rename / Add / Export /
# Delete). Warm card with a gold hover to match the rest of the app.
_DECK_MENU_QSS = """
QMenu {
    background: #fffdf7;
    border: 1px solid #e4dcc8;
    border-radius: 12px;
    padding: 6px;
}
QMenu::item {
    padding: 8px 30px 8px 16px;
    margin: 1px 2px;
    border-radius: 8px;
    color: #3b3524;
    font-weight: 600;
}
QMenu::item:selected {
    background: #c99a1f;
    color: #ffffff;
}
QMenu::separator {
    height: 1px;
    background: #ece4d3;
    margin: 5px 10px;
}
"""


class DeckBrowserBottomBar:
    def __init__(self, deck_browser: DeckBrowser) -> None:
        self.deck_browser = deck_browser


@dataclass
class RenderData:
    """Data from collection that is required to show the page."""

    tree: DeckTreeNode
    current_deck_id: DeckId
    studied_today: str
    sched_upgrade_required: bool


@dataclass
class DeckBrowserContent:
    """Stores sections of HTML content that the deck browser will be
    populated with.

    Attributes:
        tree {str} -- HTML of the deck tree section
        stats {str} -- HTML of the stats section
    """

    tree: str
    stats: str


@dataclass
class RenderDeckNodeContext:
    current_deck_id: DeckId


class DeckBrowser:
    _render_data: RenderData

    def __init__(self, mw: AnkiQt) -> None:
        self.mw = mw
        self.web = mw.web
        self.bottom = BottomBar(mw, mw.bottomWeb)
        self.scrollPos = QPoint(0, 0)
        self._refresh_needed = False
        # When set, the page shows the detailed hub for this topic (deck)
        # instead of the topic grid.
        self._hub_deck_id: DeckId | None = None
        # CARS is a deck-less virtual topic; this flag makes its hub take over.
        self._hub_cars: bool = False
        # Advance the daily plan to the mini-test only when the "MeerCAT Today"
        # flashcards are actually finished (not merely started) — so exiting early
        # keeps the flashcards stage and returning resumes them.
        gui_hooks.reviewer_will_end.append(self._on_meercat_review_ended)

    def _on_meercat_review_ended(self) -> None:
        col = self.mw.col
        if col is None:
            return
        try:
            cur = col.decks.current()
            if not cur or cur.get("name") != "MeerCAT Today":
                return
            # Finished => no cards left in the focus deck; advance to the test and
            # return to the dashboard (its Today's plan now shows the mini-test).
            # Exited early (cards remain) => stay on flashcards to resume.
            if col.sched._is_finished():
                from aqt import study_plan

                study_plan.set_stage(col, "test")
                QTimer.singleShot(50, lambda: self.mw.moveToState("dashboard"))
        except Exception:
            pass

    def show(self) -> None:
        av_player.stop_and_clear_queue()
        self.web.set_bridge_command(self._linkHandler, self)
        # redraw top bar for theme change
        self.mw.toolbar.redraw()
        # A fresh entry into "My Topics" always lands on the topic grid.
        self._hub_deck_id = None
        self.refresh()

    def refresh(self) -> None:
        self._renderPage()
        self._refresh_needed = False

    def refresh_if_needed(self) -> None:
        if self._refresh_needed:
            self.refresh()

    def op_executed(
        self, changes: OpChanges, handler: object | None, focused: bool
    ) -> bool:
        if changes.study_queues and handler is not self:
            self._refresh_needed = True

        if focused:
            self.refresh_if_needed()

        return self._refresh_needed

    # Event handlers
    ##########################################################################

    def _linkHandler(self, url: str) -> Any:
        if ":" in url:
            (cmd, arg) = url.split(":", 1)
        else:
            cmd = url
            arg = ""
        if self._handle_meercat_link(cmd, arg):
            return False
        if cmd == "open":
            self.set_current_deck(DeckId(int(arg)))
        elif cmd == "opts":
            self._showOptions(arg)
        elif cmd == "import":
            self.mw.onImport()
        elif cmd == "drag":
            source, target = arg.split(",")
            self._handle_drag_and_drop(DeckId(int(source)), DeckId(int(target or 0)))
        elif cmd == "collapse":
            self._collapse(DeckId(int(arg)))
        elif cmd == "v2upgrade":
            self._confirm_upgrade()
        elif cmd == "v2upgradeinfo":
            if self.mw.col.sched_ver() == 1:
                openLink("https://faqs.ankiweb.net/the-anki-2.1-scheduler.html")
            else:
                openLink("https://faqs.ankiweb.net/the-2021-scheduler.html")
        elif cmd == "select":
            set_current_deck(
                parent=self.mw, deck_id=DeckId(int(arg))
            ).run_in_background()
        return False

    def _handle_meercat_link(self, cmd: str, arg: str) -> bool:
        """Handle MeerCAT dashboard/hub navigation commands. Returns True when
        the command was recognised so the caller can stop dispatching."""
        if cmd == "dashboard":
            self.mw.moveToState("dashboard")
        elif cmd == "nav":
            self.mw.dashboard.view = arg or "home"
            self.mw.moveToState("dashboard")
        elif cmd == "study":
            self.mw.onOverview()
        elif cmd in ("decks", "hubback"):
            self._hub_deck_id = None
            self._hub_cars = False
            self.refresh()
        elif cmd == "hub":
            if arg == "cars":
                self._open_cars_hub()
            else:
                self._open_hub(DeckId(int(arg)))
        elif cmd == "practice":
            self.mw.moveToState("practiceTest")
        elif cmd == "hubstudy":
            self._study_subtopic(arg)
        elif cmd == "addcard":
            self.mw.onAddCard()
        elif cmd == "theme":
            from aqt.dashboard import toggle_theme

            toggle_theme(self.mw)
            self.refresh()
        else:
            return False
        return True

    def set_current_deck(self, deck_id: DeckId) -> None:
        set_current_deck(parent=self.mw, deck_id=deck_id).success(
            lambda _: self.mw.onOverview()
        ).run_in_background(initiator=self)

    # HTML generation
    ##########################################################################

    _body = """
<center>
<table cellspacing=0 cellpadding=3>
%(tree)s
</table>

<br>
%(stats)s
</center>
"""

    def _renderPage(self, reuse: bool = False) -> None:
        if not reuse:

            def get_data(col: Collection) -> RenderData:
                return RenderData(
                    tree=col.sched.deck_due_tree(),
                    current_deck_id=col.decks.get_current_id(),
                    studied_today=col.studied_today(),
                    sched_upgrade_required=not col.v3_scheduler(),
                )

            def success(output: RenderData) -> None:
                self._render_data = output
                self.__renderPage(None)

            QueryOp(
                parent=self.mw,
                op=get_data,
                success=success,
            ).run_in_background()
        else:
            self.web.evalWithCallback("window.pageYOffset", self.__renderPage)

    def __renderPage(self, offset: int | None) -> None:
        data = self._render_data
        # CARS hub (deck-less virtual topic) takes over the page first.
        if self._hub_cars:
            self.web.stdHtml(
                self._nav_html() + self._render_cars_hub(),
                css=["css/deckbrowser.css"],
                js=[
                    "js/vendor/jquery.min.js",
                    "js/vendor/jquery-ui.min.js",
                    "js/deckbrowser.js",
                ],
                context=self,
            )
            self._drawButtons()
            gui_hooks.deck_browser_did_render(self)
            return
        # Detailed topic hub takes over the page when a topic is selected.
        if self._hub_deck_id is not None:
            node = self.mw.col.decks.find_deck_in_tree(data.tree, self._hub_deck_id)
            if node is not None:
                self.web.stdHtml(
                    self._nav_html() + self._render_hub(node),
                    css=["css/deckbrowser.css"],
                    js=[
                        "js/vendor/jquery.min.js",
                        "js/vendor/jquery-ui.min.js",
                        "js/deckbrowser.js",
                    ],
                    context=self,
                )
                self._drawButtons()
                gui_hooks.deck_browser_did_render(self)
                return
            # Deck vanished (deleted/renamed) — fall back to the grid.
            self._hub_deck_id = None
        content = DeckBrowserContent(
            tree=self._render_topic_grid(data.tree),
            stats=self._renderStats(),
        )
        gui_hooks.deck_browser_will_render_content(self, content)
        self.web.stdHtml(
            self._nav_html()
            + self._command_center_banner()
            + self._v1_upgrade_message(data.sched_upgrade_required)
            + content.tree
            + f"<div class='dt-studied'>{content.stats}</div>",
            css=["css/deckbrowser.css"],
            js=[
                "js/vendor/jquery.min.js",
                "js/vendor/jquery-ui.min.js",
                "js/deckbrowser.js",
            ],
            context=self,
        )
        self._drawButtons()
        if offset is not None:
            self._scrollToOffset(offset)
        gui_hooks.deck_browser_did_render(self)

    def _scrollToOffset(self, offset: int) -> None:
        self.web.eval("window.scrollTo(0, %d, 'instant');" % offset)

    # Command center banner
    ##########################################################################

    _CC_CSS = """
<style>
/* Command-center: demote the memory-only count columns to a secondary line. */
td.count{opacity:.5;font-size:.85em;font-weight:500;}
tr.deck:hover td.count{opacity:.85;}
.cc-banner{max-width:min(1544px,calc(100% - 56px));margin:6px auto 18px;padding:14px 18px;
  border-radius:14px;
  border:1px solid var(--border,#e0e0e0);background:var(--canvas-elevated,#f6f7f9);
  text-align:left;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}
.cc-banner-top{display:flex;align-items:center;gap:12px;margin-bottom:12px;}
.cc-banner-title{font-weight:800;font-size:1.05em;}
.cc-banner-spacer{flex:1;}
.cc-banner-btn{background:var(--meercat-gold,#c99a1f);color:var(--meercat-ink,#3a2d00);
  border:0;padding:7px 14px;border-radius:9px;
  font-weight:700;cursor:pointer;font-size:.88em;}
.cc-banner-btn:hover{filter:brightness(1.07);}
.cc-banner-row{display:flex;align-items:center;gap:10px;}
.cc-banner-bar{flex:1;height:9px;border-radius:999px;
  background:color-mix(in srgb,currentColor 14%,transparent);overflow:hidden;}
.cc-banner-fill{display:block;height:100%;background:var(--meercat-gold,#c99a1f);border-radius:999px;}
.cc-banner-cov{font-weight:700;font-size:.9em;white-space:nowrap;}
.cc-banner-sub{opacity:.6;font-size:.82em;margin-top:8px;}
.cc-banner-sub a{color:var(--fg-link,#b3860f);text-decoration:none;font-weight:600;}
</style>
"""

    def _nav_html(self) -> str:
        # Reuse the dashboard's top nav bar so this page matches it.
        from aqt.dashboard import NAV_CSS, render_nav

        return f"<style>{NAV_CSS}</style>{render_nav('decks', show_study=False)}"

    def _command_center_banner(self) -> str:
        try:
            data = self.mw.dashboard._collect()
            cov = int(round(data.coverage * 100))
            studied = data.concepts_studied
            total = len(data.concepts)
            reviews_today = data.reviews_today
        except Exception:
            return ""
        return f"""{self._CC_CSS}
<div class=cc-banner>
  <div class=cc-banner-row>
    <span class=cc-banner-bar><span class=cc-banner-fill style="width:{cov}%"></span></span>
    <span class=cc-banner-cov>{cov}% covered</span>
  </div>
  <div class=cc-banner-sub>
    {reviews_today} reviews today · {studied}/{total} concepts touched
  </div>
</div>
"""

    def _renderStats(self) -> str:
        return '<div id="studiedToday"><span>{}</span></div>'.format(
            self._render_data.studied_today
        )

    # Topic grid (single-deck mode) ---------------------------------------

    _GRID_CSS = """
<style>
.dt-page{max-width:1600px;margin:0 auto;padding:2px 28px 20px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:var(--fg);}
.dt-head{display:flex;align-items:baseline;gap:12px;margin:2px 4px 16px;}
.dt-title{font-size:1.45em;font-weight:800;letter-spacing:.01em;}
.dt-sub{opacity:.55;font-size:.9em;font-weight:600;}
.dt-grid{display:grid;gap:16px;
  grid-template-columns:repeat(auto-fill,minmax(260px,1fr));}
.dt-card{display:flex;flex-direction:column;gap:14px;text-align:left;cursor:pointer;
  font:inherit;color:inherit;border-radius:16px;padding:18px 18px 15px;
  background:var(--canvas-elevated,#fff);border:1px solid var(--border,#e6e6e6);
  box-shadow:0 6px 18px rgba(0,0,0,.04);
  transition:transform .1s ease,box-shadow .12s ease,border-color .12s ease;}
.dt-card:hover{transform:translateY(-3px);
  border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 50%,transparent);
  box-shadow:0 14px 30px rgba(0,0,0,.10);}
.dt-top{display:flex;align-items:center;justify-content:space-between;gap:8px;}
.dt-name{font-weight:700;font-size:1.08em;line-height:1.2;}
.dt-gear{opacity:.35;cursor:pointer;font-size:1em;line-height:1;padding:3px 6px;
  border-radius:7px;}
.dt-gear:hover{opacity:.9;background:color-mix(in srgb,currentColor 9%,transparent);}
.dt-stats{display:flex;gap:8px;}
.dt-chip{flex:1;display:flex;flex-direction:column;align-items:center;gap:1px;
  padding:9px 4px 7px;border-radius:11px;font-size:.68em;font-weight:700;
  text-transform:uppercase;letter-spacing:.04em;opacity:.7;
  background:color-mix(in srgb,currentColor 5%,transparent);}
.dt-chip b{font-size:1.7em;font-weight:800;letter-spacing:0;text-transform:none;
  opacity:1;}
.dt-chip.hot{opacity:1;color:var(--meercat-ink,#3a2d00);
  background:color-mix(in srgb,var(--meercat-gold,#c99a1f) 22%,transparent);}
.nightMode .dt-chip.hot{color:#f4d98b;}
.dt-cta{font-size:.85em;font-weight:800;color:var(--meercat-gold,#c99a1f);
  display:flex;align-items:center;gap:5px;}
.dt-card:not(.ready) .dt-cta{color:inherit;opacity:.4;}
.dt-studied{text-align:center;opacity:.5;font-size:.85em;margin-top:22px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}
.dt-studied #studiedToday{color:inherit !important;}
.dt-empty{text-align:center;opacity:.6;padding:40px 0;}
.dt-card .prof{width:auto;display:flex;flex-direction:column;gap:5px;}
.dt-card .prof-track{height:10px;border-radius:999px;overflow:hidden;
  background:color-mix(in srgb,currentColor 12%,transparent);}
.dt-card .prof-fill{display:block;height:100%;border-radius:999px;
  background:var(--meercat-gold,#c99a1f);transition:width .35s ease;}
.dt-card .prof-nodata .prof-track{background:transparent;
  border:1px dashed color-mix(in srgb,currentColor 22%,transparent);}
.dt-card .prof-nodata .prof-fill{display:none;}
.dt-card .prof-cap{font-size:.72em;font-weight:700;opacity:.5;font-style:italic;}
</style>
"""

    def _render_topic_grid(self, top: DeckTreeNode) -> str:
        # Single-deck mode: the one (non-filtered) top-level deck is the master;
        # its children are the study topics. Render them as an intuitive card grid
        # rather than a New/Learn/Due spreadsheet.
        #
        # Filtered decks (e.g. the transient "MeerCAT Today" focus session, or a
        # subtopic practice session) are study sessions, not topics. They live at
        # the top level too, so they must be skipped here — otherwise an active
        # session displaces the real master deck and every topic vanishes.
        real = [c for c in top.children if not c.filtered]
        master = real[0] if real else None
        if master is None:
            return f"{self._GRID_CSS}<div class='dt-empty'>No topics yet.</div>"

        topics = (
            [c for c in master.children if not c.filtered]
            if master.children
            else [master]
        )
        prof = self._subject_prof_map()
        cards = "".join(self._topic_card(node, prof) for node in topics)
        # CARS is a deck-less virtual topic (no flashcards); always offered.
        cards += self._cars_topic_card(prof)
        n_topics = len(topics) + 1
        label = "topic" if n_topics == 1 else "topics"
        return (
            f"{self._GRID_CSS}"
            "<div class='dt-page'>"
            "<div class='dt-head'>"
            f"<span class='dt-title'>{html.escape(master.name)}</span>"
            f"<span class='dt-sub'>{n_topics} {label}</span>"
            "</div>"
            f"<div class='dt-grid'>{cards}</div>"
            "</div>"
        )

    def _cars_topic_card(self, prof: dict[str, tuple[float | None, str]]) -> str:
        """Virtual topic card for CARS — no deck/flashcards; its Elo comes only
        from CARS practice questions."""
        elo, level = prof.get("cars", (None, ""))
        return (
            "<button class='dt-card' "
            f"style='{self._prof_bg(elo)}' "
            "onclick=\"return pycmd('hub:cars')\">"
            "<div class='dt-top'>"
            "<span class='dt-name'>CARS</span>"
            "</div>"
            f"{self._prof_bar_html(elo, level, show_cap=False)}"
            "<div class='dt-cta'>View topic &rarr;</div>"
            "</button>"
        )

    def _render_cars_hub(self) -> str:
        """CARS topic hub: the three CARS skills as subtopics, each with its own
        Elo (from CARS questions), plus a Practice action. No flashcards."""
        cars = None
        try:
            data = self.mw.dashboard._collect()
            cars = next(
                (c for c in data.concepts if c.subject.strip().lower() == "cars"), None
            )
        except Exception:
            cars = None
        subs = list(cars.subconcepts) if cars else []
        overall = cars.elo if (cars and cars.elo is not None) else None
        rows = "".join(
            "<div class='hub-row' style='display:flex;align-items:center;gap:14px;"
            "padding:13px 16px;border:1px solid var(--border,#e6e6e6);border-radius:12px;"
            f"margin-bottom:9px;{self._prof_bg(getattr(s, 'elo', None))}'>"
            f"<div style='flex:1;font-weight:700;'>{html.escape(s.name)}</div>"
            f"{self._prof_bar_html(getattr(s, 'elo', None), getattr(s, 'level', ''))}"
            "</div>"
            for s in subs
        )
        if not rows:
            rows = "<div class='hub-empty'>Practice CARS to start building your Reasoning Elo.</div>"
        return (
            f"{self._HUB_CSS}"
            "<div class='hub-page'>"
            "<button class='hub-back' onclick=\"return pycmd('hubback')\">"
            "&larr; My Topics</button>"
            f"<div class='hub-hero' style='{self._prof_bg(overall)}'>"
            "<div class='hub-hero-main'>"
            "<div class='hub-title'>CARS</div>"
            "<div class='hub-sub'>Critical Analysis &amp; Reasoning &middot; "
            "skill flashcards + practice questions</div>"
            f"{self._prof_bar_html(overall, '', big=True)}</div>"
            "<button class='hub-study' onclick=\"return pycmd('practice')\">"
            "Practice</button></div>"
            "<div class='hub-sec'>Skills</div>"
            f"{rows}"
            "</div>"
        )

    def _subject_prof_map(self) -> dict[str, tuple[float | None, str]]:
        """subject (lowercased) -> (overall Elo, level), rolled up from its
        topics' Elos. Used to colour the topic grid cards."""
        try:
            data = self.mw.dashboard._collect()
        except Exception:
            return {}
        groups: dict[str, list[float]] = {}
        for c in data.concepts:
            if c.elo is not None:
                groups.setdefault(c.subject.strip().lower(), []).append(c.elo)
        return {k: (sum(v) / len(v), "") for k, v in groups.items()}

    def _topic_card(
        self, node: DeckTreeNode, prof: dict[str, tuple[float | None, str]]
    ) -> str:
        subject = self._deck_subject(DeckId(node.deck_id))
        elo, level = prof.get((subject or "").strip().lower(), (None, ""))
        ready = (node.new_count + node.learn_count + node.review_count) > 0
        return (
            f"<button class='dt-card {'ready' if ready else ''}' "
            f"style='{self._prof_bg(elo)}' "
            f"onclick=\"return pycmd('hub:{node.deck_id}')\">"
            "<div class='dt-top'>"
            f"<span class='dt-name'>{html.escape(node.name)}</span>"
            f"<span class='dt-gear' title='Options' "
            f"onclick=\"event.stopPropagation();return pycmd('opts:{node.deck_id}')\">"
            "&#9881;</span>"
            "</div>"
            f"{self._prof_bar_html(elo, level, show_cap=False)}"
            "<div class='dt-cta'>View topic &rarr;</div>"
            "</button>"
        )

    # Topic hub (single topic + its subtopics) ---------------------------

    _HUB_CSS = """
<style>
.hub-page{max-width:1600px;margin:0 auto;padding:2px 28px 40px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:var(--fg);}
.hub-back{background:transparent;color:inherit;cursor:pointer;font-weight:600;
  font-size:.9em;padding:7px 13px;border-radius:10px;margin:4px 0 14px;
  border:1px solid color-mix(in srgb,currentColor 18%,transparent);}
.hub-back:hover{background:color-mix(in srgb,currentColor 7%,transparent);}
.hub-hero{display:flex;align-items:center;gap:16px;
  background:var(--canvas-elevated,#fff);border:1px solid var(--border,#e6e6e6);
  border-left:4px solid var(--meercat-gold,#c99a1f);
  border-radius:18px;padding:20px 22px;box-shadow:0 8px 22px rgba(0,0,0,.05);}
.hub-hero-main{flex:1;}
.hub-title{font-size:1.6em;font-weight:800;letter-spacing:.01em;}
.hub-sub{opacity:.6;font-size:.92em;font-weight:600;margin-top:3px;}
.hub-study{background:var(--meercat-gold,#c99a1f);color:var(--meercat-ink,#3a2d00);
  border:0;border-radius:13px;padding:13px 26px;font-weight:800;font-size:1.02em;
  cursor:pointer;white-space:nowrap;
  box-shadow:0 5px 16px color-mix(in srgb,var(--meercat-gold,#c99a1f) 42%,transparent);
  transition:filter .12s,transform .06s;}
.hub-study:hover{filter:brightness(1.06);}
.hub-study:active{transform:translateY(1px);}
.hub-metrics{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
  margin:16px 0 22px;}
.hub-mtile{background:var(--canvas-elevated,#fff);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:14px 16px;}
.hub-mtile-v{font-size:1.5em;font-weight:800;line-height:1.1;}
.hub-mtile-l{opacity:.55;font-size:.78em;font-weight:700;text-transform:uppercase;
  letter-spacing:.04em;margin-top:4px;}
.hub-mtile-s{opacity:.5;font-size:.82em;margin-top:2px;}
.hub-sec{font-weight:800;font-size:1.05em;margin:6px 4px 12px;}
.hub-row{display:flex;align-items:center;gap:16px;
  background:var(--canvas-elevated,#fff);border:1px solid var(--border,#e6e6e6);
  border-radius:14px;padding:14px 16px;margin-bottom:10px;
  transition:border-color .12s,box-shadow .12s;}
.hub-row:hover{border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 45%,transparent);
  box-shadow:0 8px 20px rgba(0,0,0,.06);}
.hub-row.mastered{border-left:4px solid #2e9e5b;}
.hub-row-main{flex:1;min-width:0;}
.hub-row-name{font-weight:700;font-size:1.06em;display:flex;align-items:center;gap:8px;}
.hub-badge{font-size:.66em;font-weight:800;text-transform:uppercase;letter-spacing:.04em;
  padding:2px 8px;border-radius:999px;background:color-mix(in srgb,#2e9e5b 18%,transparent);
  color:#1f7a45;}
.hub-row-meta{opacity:.55;font-size:.84em;font-weight:600;margin-top:3px;}
.hub-row-stats{display:flex;gap:18px;align-items:center;}
.hub-stat{display:flex;flex-direction:column;gap:4px;min-width:96px;}
.hub-stat-l{opacity:.5;font-size:.68em;font-weight:700;text-transform:uppercase;
  letter-spacing:.04em;}
.hub-stat-v{font-weight:800;font-size:.96em;}
.hub-stat-v.muted{opacity:.4;font-weight:600;}
.hub-bar{height:7px;border-radius:999px;width:90px;
  background:color-mix(in srgb,currentColor 12%,transparent);overflow:hidden;}
.hub-bar-fill{display:block;height:100%;border-radius:999px;
  background:var(--meercat-gold,#c99a1f);}
.hub-elo{font-weight:800;font-size:.96em;}
.hub-elo small{display:block;opacity:.5;font-weight:600;font-size:.82em;}
.hub-row-study{background:color-mix(in srgb,var(--meercat-gold,#c99a1f) 16%,transparent);
  color:var(--meercat-ink,#3a2d00);border:0;border-radius:11px;padding:10px 18px;
  font-weight:800;font-size:.9em;cursor:pointer;white-space:nowrap;transition:filter .12s;}
.nightMode .hub-row-study{color:#f4d98b;}
.hub-row-study:hover{filter:brightness(1.05);
  background:color-mix(in srgb,var(--meercat-gold,#c99a1f) 26%,transparent);}
.prof{display:flex;flex-direction:column;gap:5px;width:170px;flex:0 0 auto;}
.prof-big{width:100%;max-width:520px;margin-top:15px;}
.prof-h{font-size:.68em;font-weight:800;letter-spacing:.05em;text-transform:uppercase;
  opacity:.5;}
.prof-track{height:9px;border-radius:999px;overflow:hidden;
  background:color-mix(in srgb,currentColor 12%,transparent);}
.prof-big .prof-track{height:14px;}
.prof-fill{display:block;height:100%;border-radius:999px;
  background:var(--meercat-gold,#c99a1f);transition:width .35s ease,background .35s ease;}
.prof-cap{font-size:.76em;font-weight:700;opacity:.62;}
.prof-big .prof-cap{font-size:.9em;opacity:.75;}
.prof-nodata .prof-track{background:transparent;
  border:1px dashed color-mix(in srgb,currentColor 22%,transparent);}
.prof-nodata .prof-fill{display:none;}
.prof-nodata .prof-cap{font-style:italic;font-weight:600;opacity:.5;}
.hub-nld{display:flex;gap:13px;align-items:center;flex:0 0 auto;}
.hub-nld .nld{display:flex;flex-direction:column;align-items:center;min-width:30px;
  line-height:1;}
.hub-nld .nld b{font-size:1.04em;font-weight:800;}
.hub-nld .nld span{font-size:.6em;font-weight:700;text-transform:uppercase;
  letter-spacing:.04em;opacity:.5;margin-top:3px;}
.hub-nld .nld b.muted{color:inherit;opacity:.25;}
.nld-new{color:#2b6cb0;}
.nld-learn{color:#c0392b;}
.nld-due{color:#2e9e5b;}
.nightMode .nld-new{color:#63b3ed;}
.nightMode .nld-learn{color:#f0836f;}
.nightMode .nld-due{color:#68d391;}
.hub-empty{opacity:.6;text-align:center;padding:34px 0;}
.hub-acc{margin-bottom:10px;}
.hub-acc .hub-row{margin-bottom:0;}
summary.hub-row-sum{list-style:none;cursor:pointer;}
summary.hub-row-sum::-webkit-details-marker{display:none;}
summary.hub-row-sum::marker{content:"";}
.hub-caret{flex:0 0 auto;font-size:1.4em;line-height:1;opacity:.4;
  transition:transform .15s;margin:-2px 2px 0 -2px;}
details[open]>summary .hub-caret{transform:rotate(90deg);opacity:.65;}
.hub-sublist{margin:-2px 0 0 26px;padding:6px 0 4px 16px;
  border-left:2px solid color-mix(in srgb,var(--meercat-gold,#c99a1f) 32%,transparent);}
.hub-subrow{display:flex;align-items:center;gap:16px;padding:11px 14px;margin:7px 0;
  background:color-mix(in srgb,currentColor 3%,transparent);
  border:1px solid var(--border,#ececec);border-radius:11px;
  transition:border-color .12s;}
.hub-subrow:hover{border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 40%,transparent);}
.hub-subname{font-weight:650;font-size:.97em;display:flex;align-items:center;gap:8px;
  min-width:0;overflow:hidden;text-overflow:ellipsis;}
</style>
"""

    def _open_hub(self, deck_id: DeckId) -> None:
        self._hub_deck_id = deck_id
        self._hub_cars = False
        self.refresh()

    def _open_cars_hub(self) -> None:
        self._hub_deck_id = None
        self._hub_cars = True
        self.refresh()

    def _deck_subject(self, did: DeckId) -> str | None:
        """The MileDown subject label (humanized 2nd tag segment) that this
        topic deck's cards belong to — derived from the cards themselves so it
        is robust to deck renames (e.g. deck 'Physics and Math' -> 'Physics',
        'Organic Chemistry' -> 'OChem')."""
        col = self.mw.col
        db = col.db
        if db is None:
            return None
        try:
            dids = col.decks.deck_and_child_ids(did)
            tag_rows: list[str] = db.list(
                "SELECT n.tags FROM cards c JOIN notes n ON n.id = c.nid "
                f"WHERE c.did IN {ids2str(dids)}"
            )
        except Exception:
            return None
        counts: dict[str, int] = {}
        for tags in tag_rows:
            for t in tags.split():
                if "::" in t:
                    parts = [p for p in t.split("::") if p]
                    if len(parts) >= 2:
                        subj = parts[1].replace("_", " ")
                        counts[subj] = counts.get(subj, 0) + 1
                    break  # first hierarchical tag only (matches the engine)
        if not counts:
            return None
        return max(counts, key=lambda k: counts[k])

    def _render_hub(self, node: DeckTreeNode) -> str:
        subject = self._deck_subject(DeckId(node.deck_id))

        subs: list[Any] = []
        try:
            data = self.mw.dashboard._collect()
            if subject is not None:
                key = subject.strip().lower()
                subs = [c for c in data.concepts if c.subject.strip().lower() == key]
        except Exception:
            subs = []

        # Weakest first: lowest (reddest) Elo on top, unmeasured topics last.
        subs.sort(key=self._elo_sort_key)

        mastered = sum(1 for c in subs if c.mastered)
        elos = [c.elo for c in subs if c.elo is not None]
        overall_elo = sum(elos) / len(elos) if elos else None
        nld = self._bucket_nld()

        rows = "".join(self._hub_subtopic_row(c, nld) for c in subs)
        if not rows:
            rows = "<div class='hub-empty'>No tagged subtopics found for this topic yet.</div>"

        return (
            f"{self._HUB_CSS}"
            "<div class='hub-page'>"
            "<button class='hub-back' onclick=\"return pycmd('hubback')\">"
            "&larr; My Topics</button>"
            f"<div class='hub-hero' style='{self._prof_bg(overall_elo)}'>"
            "<div class='hub-hero-main'>"
            f"<div class='hub-title'>{html.escape(node.name)}</div>"
            f"<div class='hub-sub'>{len(subs)} subtopic{'s' if len(subs) != 1 else ''}"
            f" &middot; {mastered} mastered</div>"
            f"{self._prof_bar_html(overall_elo, '', big=True)}</div>"
            f"<button class='hub-study' onclick=\"return pycmd('open:{node.deck_id}')\">"
            "Start studying</button></div>"
            "<div class='hub-sec'>Subtopics</div>"
            f"{rows}"
            "</div>"
        )

    @staticmethod
    def _nld_slot(queue: int, due: int, today: int) -> int | None:
        """Map a card's queue/due to a New(0)/Learn(1)/Due(2) slot, or None when
        it isn't waiting today (scheduled ahead / suspended / buried)."""
        if queue == 0:
            return 0
        if queue == 1 or (queue == 3 and due <= today):
            return 1
        if queue == 2 and due <= today:
            return 2
        return None

    @staticmethod
    def _bucket_keys(tags: str) -> set[str]:
        """Engine bucket keys a card belongs to: its topic ('tag:MileDown::S::T')
        and each full leaf ('tag:MileDown::S::T::Sub')."""
        keys: set[str] = set()
        for t in tags.split():
            if not t.startswith("MileDown::"):
                continue
            parts = [p for p in t.split("::") if p]
            if len(parts) < 3:
                continue
            keys.add("tag:" + "::".join(parts[:3]))
            keys.add("tag:" + t)
        return keys

    def _bucket_nld(self) -> dict[str, tuple[int, int, int]]:
        """(new, learn, due) card counts per topic and sub-concept tag bucket so
        each hub row/dropdown can show its own breakdown. One query, aggregated."""
        col = self.mw.col
        db = col.db
        if db is None:
            return {}
        try:
            today = int(getattr(col.sched, "today", 0) or 0)
            rows = db.all(
                "SELECT c.queue, c.due, n.tags FROM cards c JOIN notes n ON n.id = c.nid"
            )
        except Exception:
            return {}
        acc: dict[str, list[int]] = {}
        for queue, due, tags in rows:
            slot = self._nld_slot(queue or 0, due or 0, today)
            if slot is None:
                continue
            for k in self._bucket_keys(tags or ""):
                acc.setdefault(k, [0, 0, 0])[slot] += 1
        return {k: (v[0], v[1], v[2]) for k, v in acc.items()}

    @staticmethod
    def _prof_frac(elo: float) -> float:
        return max(0.0, min(1.0, (elo - 1000.0) / (1550.0 - 1000.0)))

    def _prof_bg(self, elo: float | None) -> str:
        """Inline style tinting a tab/row background on a muted red->green scale
        by score, mixed into the card base so it reads in light and dark themes.
        Empty string when there's no data (keep the default background)."""
        if elo is None:
            return ""
        hue = 12 + self._prof_frac(elo) * (134 - 12)  # red -> gold -> green
        return (
            f"background:color-mix(in srgb,hsl({hue:.0f} 68% 47%) 18%,"
            "var(--canvas-elevated,#fff));"
        )

    def _prof_bar_html(
        self, elo: float | None, level: str, big: bool = False, show_cap: bool = True
    ) -> str:
        """Proficiency as a gold progress bar whose fill length tracks the
        (topic/sub-concept) Elo. The red->green scale lives on the row/tab
        background (see _prof_bg). No data -> an empty, clearly-labelled bar."""
        cls = "prof prof-big" if big else "prof"
        head = "<div class='prof-h'>Proficiency</div>" if big else ""
        if elo is None:
            return (
                f"<div class='{cls} prof-nodata'>{head}"
                "<div class='prof-track'><span class='prof-fill' style='width:50%'>"
                "</span></div><div class='prof-cap'>Not enough data yet</div></div>"
            )
        pct = max(6, round(self._prof_frac(elo) * 100))
        cap_html = ""
        if show_cap:
            if big and level:
                text = f"{html.escape(level)} &middot; Elo {round(elo)}"
            elif big:
                text = f"Elo {round(elo)}"
            else:
                text = html.escape(level) if level else f"Elo {round(elo)}"
            cap_html = f"<div class='prof-cap'>{text}</div>"
        return (
            f"<div class='{cls}'>{head}"
            f"<div class='prof-track'><span class='prof-fill' "
            f"style='width:{pct}%'></span></div>"
            f"{cap_html}</div>"
        )

    @staticmethod
    def _nld_html(nld: tuple[int, int, int]) -> str:
        new, learn, due = nld

        def cell(v: int, kind: str, label: str) -> str:
            muted = " muted" if not v else ""
            return (
                f"<div class='nld'><b class='nld-{kind}{muted}'>{v}</b>"
                f"<span>{label}</span></div>"
            )

        return (
            "<div class='hub-nld'>"
            f"{cell(new, 'new', 'New')}{cell(learn, 'learn', 'Learn')}"
            f"{cell(due, 'due', 'Due')}</div>"
        )

    @staticmethod
    def _elo_sort_key(x: Any) -> tuple[bool, float, str]:
        """Order weakest first: measured buckets by ascending Elo (lowest/reddest
        on top), unmeasured ones last, name as a stable tiebreak. Works for both
        topic (ConceptStat.topic) and sub-concept (SubStat.name) rows."""
        elo = getattr(x, "elo", None)
        name = getattr(x, "topic", None) or getattr(x, "name", "") or ""
        return (elo is None, elo if elo is not None else 0.0, name.lower())

    def _hub_row_tail(
        self, nld: tuple[int, int, int], elo: float | None, level: str, tag: str
    ) -> str:
        return (
            f"{self._nld_html(nld)}{self._prof_bar_html(elo, level)}"
            f"<button class='hub-row-study' onclick=\"event.stopPropagation();"
            f"return pycmd('hubstudy:{html.escape(tag)}')\">Study &rarr;</button>"
        )

    def _hub_subtopic_row(self, c: Any, nld: dict[str, tuple[int, int, int]]) -> str:
        badge = "<span class='hub-badge'>Mastered</span>" if c.mastered else ""
        subs = sorted(self.mw.dashboard._visible_subconcepts(c), key=self._elo_sort_key)
        parts = [f"{c.cards} card{'s' if c.cards != 1 else ''}"]
        if subs:
            parts.append(f"{len(subs)} sub-concept{'s' if len(subs) != 1 else ''}")
        meta = " &middot; ".join(parts)

        main = (
            "<div class='hub-row-main'>"
            f"<div class='hub-row-name'>{html.escape(c.topic)}{badge}</div>"
            f"<div class='hub-row-meta'>{meta}</div></div>"
        )
        tail = self._hub_row_tail(nld.get(c.bucket, (0, 0, 0)), c.elo, c.level, c.tag)
        mastered_cls = "mastered" if c.mastered else ""
        bg = self._prof_bg(c.elo)

        if not subs:
            return (
                f"<div class='hub-row {mastered_cls}' style='{bg}'>{main}{tail}</div>"
            )

        sub_rows = "".join(self._hub_subconcept_row(s, nld) for s in subs)
        return (
            "<details class='hub-acc'>"
            f"<summary class='hub-row hub-row-sum {mastered_cls}' style='{bg}'>"
            "<span class='hub-caret' aria-hidden='true'>&rsaquo;</span>"
            f"{main}{tail}</summary>"
            f"<div class='hub-sublist'>{sub_rows}</div>"
            "</details>"
        )

    def _hub_subconcept_row(self, s: Any, nld: dict[str, tuple[int, int, int]]) -> str:
        tag = s.bucket[4:] if s.bucket.startswith("tag:") else s.bucket
        name = html.escape(s.name.replace("_", " "))
        badge = "<span class='hub-badge'>Mastered</span>" if s.mastered else ""
        return (
            f"<div class='hub-subrow' style='{self._prof_bg(s.elo)}'>"
            f"<div class='hub-row-main'><div class='hub-subname'>{name}{badge}</div></div>"
            f"{self._hub_row_tail(nld.get(s.bucket, (0, 0, 0)), s.elo, s.level, tag)}"
            "</div>"
        )

    def _study_subtopic(self, tag: str) -> None:
        """Study just this subtopic's cards: (re)build a single reusable
        filtered deck from the subtopic tag and drop the student into it. Uses
        the supported filtered-deck flow with rescheduling on, so FSRS memory
        state is preserved exactly as in normal review."""
        col = self.mw.col
        name = "MeerCAT Study"
        existing = col.decks.id_for_name(name)
        try:
            deck = col.sched.get_or_create_filtered_deck(deck_id=existing or DeckId(0))
        except Exception as exc:
            showInfo(f"Couldn't start studying that subtopic: {exc}")
            return
        deck.name = name
        deck.allow_empty = True
        cfg = deck.config
        cfg.reschedule = True
        del cfg.search_terms[:]
        cfg.search_terms.append(
            FilteredDeckConfig.SearchTerm(
                search=f'"tag:{tag}" OR "tag:{tag}::*"',
                limit=9999,
                order=FilteredDeckConfig.SearchTerm.Order.OLDEST_REVIEWED_FIRST,
            )
        )

        def on_success(out: Any) -> None:
            set_current_deck(parent=self.mw, deck_id=DeckId(out.id)).success(
                lambda _: self.mw.onOverview()
            ).run_in_background(initiator=self)

        add_or_update_filtered_deck(parent=self.mw, deck=deck).success(
            on_success
        ).run_in_background()

    def _today_deck_has_cards(self, deck_id: DeckId) -> bool:
        """Whether the (filtered) 'MeerCAT Today' deck still holds cards, i.e. a
        run is in progress and can be resumed rather than rebuilt."""
        db = self.mw.col.db
        if db is None:
            return False
        try:
            return (
                db.scalar("SELECT count() FROM cards WHERE did = ?", deck_id) or 0
            ) > 0
        except Exception:
            return False

    def start_flashcards(self) -> None:
        """Build today's focus filtered deck (weakest subtopics of the focus
        subject + a spaced review term) with FSRS rescheduling on, and drop the
        student into study. Sets the plan stage to 'test' so the dashboard flips
        to the mini-test when they return. CARS is a focus subject like any
        other (its skill flashcards are tagged MileDown::CARS::*)."""
        from aqt import study_plan

        col = self.mw.col
        plan = study_plan.ensure_today_plan(col)
        if plan is None:
            showInfo("Finish onboarding first.")
            return
        # This day's CURRENT focus cycle (a near-exam day has several).
        focus = plan.current_focus or (plan.focus_subjects[0] if plan.focus_subjects else None)

        name = "MeerCAT Today"
        existing = col.decks.id_for_name(name)
        # Resume an in-progress run instead of rebuilding it. Rebuilding a
        # filtered deck restarts the session from the top and re-gathers cards
        # already studied today (which then get re-counted). If today's deck for
        # this focus is already built and still has cards, just drop back into it.
        # (Once flashcards are finished the plan advances to the mini-test, so we
        # only reach here mid-run or when a fresh focus/day needs a new deck.)
        if (
            existing
            and study_plan.flashcards_in_progress(col, focus)
            and self._today_deck_has_cards(existing)
        ):
            set_current_deck(parent=self.mw, deck_id=existing).success(
                lambda _: self.mw.onOverview()
            ).run_in_background(initiator=self)
            return

        weak = plan.weak_subtopics.get(focus, []) if focus else []
        try:
            deck = col.sched.get_or_create_filtered_deck(deck_id=existing or DeckId(0))
        except Exception as exc:
            showInfo(f"Couldn't start today's session: {exc}")
            return
        deck.name = name
        deck.allow_empty = True
        cfg = deck.config
        cfg.reschedule = True
        del cfg.search_terms[:]
        # Term 1: the focus subject, skewed to its weakest subtopics (falls back
        # to the whole subject before there is per-subtopic Elo data).
        if weak:
            focus_search = " OR ".join(f'"tag:{t}" OR "tag:{t}::*"' for t in weak)
        elif focus:
            focus_search = f'"tag:MileDown::{focus}" OR "tag:MileDown::{focus}::*"'
        else:
            focus_search = "deck:*"
        cfg.search_terms.append(
            FilteredDeckConfig.SearchTerm(
                search=focus_search,
                limit=max(1, plan.tier.flashcards),
                order=FilteredDeckConfig.SearchTerm.Order.OLDEST_REVIEWED_FIRST,
            )
        )
        # Term 2: spaced review from OTHER subjects (due only), day 2 onward.
        if plan.day_index > 1 and focus:
            cfg.search_terms.append(
                FilteredDeckConfig.SearchTerm(
                    search=f'is:due -("tag:MileDown::{focus}" OR "tag:MileDown::{focus}::*")',
                    limit=max(1, plan.tier.review_cards),
                    order=FilteredDeckConfig.SearchTerm.Order.OLDEST_REVIEWED_FIRST,
                )
            )

        def on_success(out: Any) -> None:
            # Remember this focus/day so re-entering the plan resumes this deck
            # instead of rebuilding it. Stay on the flashcards stage: we only
            # advance to the mini-test once the "MeerCAT Today" deck is actually
            # finished (see _on_meercat_review_ended), so exiting early resumes
            # the flashcards.
            study_plan.mark_flashcards_started(col, focus)
            set_current_deck(parent=self.mw, deck_id=DeckId(out.id)).success(
                lambda _: self.mw.onOverview()
            ).run_in_background(initiator=self)

        add_or_update_filtered_deck(parent=self.mw, deck=deck).success(
            on_success
        ).run_in_background()

    def start_random_practice(self) -> None:
        """Ad-hoc extra study: a filtered deck of cards drawn from across every
        subject in random order. Independent of the daily plan (never touches its
        stage or focus), but reviews still feed FSRS + memory Elo like any study,
        which is expected — extra practice affects your schedule."""
        col = self.mw.col
        name = "Extra Practice"
        existing = col.decks.id_for_name(name)
        try:
            deck = col.sched.get_or_create_filtered_deck(deck_id=existing or DeckId(0))
        except Exception as exc:
            showInfo(f"Couldn't start extra practice: {exc}")
            return
        deck.name = name
        deck.allow_empty = True
        cfg = deck.config
        cfg.reschedule = True
        del cfg.search_terms[:]
        cfg.search_terms.append(
            FilteredDeckConfig.SearchTerm(
                search="-is:suspended",
                limit=60,
                order=FilteredDeckConfig.SearchTerm.Order.RANDOM,
            )
        )

        def on_success(out: Any) -> None:
            set_current_deck(parent=self.mw, deck_id=DeckId(out.id)).success(
                lambda _: self.mw.onOverview()
            ).run_in_background(initiator=self)

        add_or_update_filtered_deck(parent=self.mw, deck=deck).success(
            on_success
        ).run_in_background()

    def _renderDeckTree(self, top: DeckTreeNode) -> str:
        buf = """
<tr><th colspan=5 align=start style="padding-left: calc(12px + 1em)">{}</th>
<th class=count>{}</th>
<th class=count>{}</th>
<th class=count>{}</th>
<th class=optscol></th></tr>""".format(
            tr.decks_deck(),
            tr.actions_new(),
            tr.decks_learn_header(),
            tr.decks_review_header(),
        )
        buf += self._topLevelDragRow()

        ctx = RenderDeckNodeContext(current_deck_id=self._render_data.current_deck_id)

        for child in top.children:
            buf += self._render_deck_node(child, ctx)

        return buf

    def _render_deck_node(self, node: DeckTreeNode, ctx: RenderDeckNodeContext) -> str:
        if node.collapsed:
            prefix = "+"
        else:
            prefix = "−"

        def indent() -> str:
            return "&nbsp;" * 6 * (node.level - 1)

        if node.deck_id == ctx.current_deck_id:
            klass = "deck current"
        else:
            klass = "deck"

        buf = (
            "<tr class='%s' id='%d' onclick='if(event.shiftKey) return pycmd(\"select:%d\")'>"
            % (
                klass,
                node.deck_id,
                node.deck_id,
            )
        )
        # deck link
        if node.children:
            collapse = (
                "<a class=collapse href=# onclick='return pycmd(\"collapse:%d\")'>%s</a>"
                % (node.deck_id, prefix)
            )
        else:
            collapse = "<span class=collapse></span>"
        if node.filtered:
            extraclass = "filtered"
        else:
            extraclass = ""
        buf += """

        <td class=decktd colspan=5>%s%s<a class="deck %s"
        href=# onclick="return pycmd('open:%d')">%s</a></td>""" % (
            indent(),
            collapse,
            extraclass,
            node.deck_id,
            html.escape(node.name),
        )

        # due counts
        def nonzeroColour(cnt: int, klass: str) -> str:
            if not cnt:
                klass = "zero-count"
            return f'<span class="{klass}">{cnt}</span>'

        review = nonzeroColour(node.review_count, "review-count")
        learn = nonzeroColour(node.learn_count, "learn-count")

        buf += ("<td align=center class=count>%s</td>" * 3) % (
            nonzeroColour(node.new_count, "new-count"),
            learn,
            review,
        )
        # options
        buf += (
            "<td align=center class=opts><a onclick='return pycmd(\"opts:%d\");'>"
            "<img src='/_anki/imgs/gears.svg' class=gears></a></td></tr>" % node.deck_id
        )
        # children
        if not node.collapsed:
            for child in node.children:
                buf += self._render_deck_node(child, ctx)
        return buf

    def _topLevelDragRow(self) -> str:
        return "<tr class='top-level-drag-row'><td colspan='6'>&nbsp;</td></tr>"

    # Options
    ##########################################################################

    def _showOptions(self, did: str) -> None:
        # Per-deck menu. "Options" is intentionally gone — scheduling settings
        # (limits, FSRS) are managed for the student automatically — leaving the
        # deck-lifecycle actions plus a quick "Add" for a subtopic deck.
        m = QMenu(self.mw)
        m.setStyleSheet(_DECK_MENU_QSS)
        a = m.addAction(tr.actions_rename())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._rename(DeckId(int(did))))
        a = m.addAction(tr.actions_add())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._add(DeckId(int(did))))
        m.addSeparator()
        a = m.addAction(tr.actions_export())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._export(DeckId(int(did))))
        a = m.addAction(tr.actions_delete())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._delete(DeckId(int(did))))
        gui_hooks.deck_browser_will_show_options_menu(m, int(did))
        m.popup(QCursor.pos())

    def _add(self, did: DeckId) -> None:
        """Add cards to `did`: open the note adder aimed at this deck.

        (Not a subdeck-name prompt — that read like a second "Rename". This
        opens the real card adder with the deck preselected and unlocked.)
        """
        add = aqt.dialogs.open("AddCards", self.mw)
        add.target_deck(did)
        add.activateWindow()
        add.raise_()

    def _export(self, did: DeckId) -> None:
        self.mw.onExport(did=did)

    def _rename(self, did: DeckId) -> None:
        def prompt(name: str) -> None:
            new_name = getOnlyText(
                tr.decks_new_deck_name(), default=name, title=tr.actions_rename()
            )
            if not new_name or new_name == name:
                return
            else:
                rename_deck(
                    parent=self.mw, deck_id=did, new_name=new_name
                ).run_in_background()

        QueryOp(
            parent=self.mw, op=lambda col: col.decks.name(did), success=prompt
        ).run_in_background()

    def _collapse(self, did: DeckId) -> None:
        node = self.mw.col.decks.find_deck_in_tree(self._render_data.tree, did)
        if node:
            node.collapsed = not node.collapsed
            set_deck_collapsed(
                parent=self.mw,
                deck_id=did,
                collapsed=node.collapsed,
                scope=DeckCollapseScope.REVIEWER,
            ).run_in_background()
            self._renderPage(reuse=True)

    def _handle_drag_and_drop(self, source: DeckId, target: DeckId) -> None:
        reparent_decks(
            parent=self.mw, deck_ids=[source], new_parent=target
        ).run_in_background()

    def _delete(self, did: DeckId) -> None:
        deck = self.mw.col.decks.find_deck_in_tree(self._render_data.tree, did)
        assert deck is not None
        deck_name = deck.name
        remove_decks(
            parent=self.mw, deck_ids=[did], deck_name=deck_name
        ).run_in_background()

    # Top buttons
    ######################################################################

    # Single-deck mode: no "Create Deck"/"Get Shared" (those make new decks).
    # You can still add cards to the master deck and import notes.
    drawLinks = [
        ["", "addcard", "Add Card"],
        ["Ctrl+Shift+I", "import", tr.decks_import_file()],
    ]

    def _drawButtons(self) -> None:
        buf = ""
        drawLinks = deepcopy(self.drawLinks)
        for b in drawLinks:
            if b[0]:
                b[0] = tr.actions_shortcut_key(val=shortcut(b[0]))
            buf += """
<button title='%s' onclick='pycmd(\"%s\");'>%s</button>""" % tuple(b)
        self.bottom.draw(
            buf=buf,
            link_handler=self._linkHandler,
            web_context=DeckBrowserBottomBar(self),
        )

    def _onShared(self) -> None:
        openLink(f"{aqt.appShared}decks/")

    def _on_create(self) -> None:
        if op := add_deck_dialog(
            parent=self.mw, default_text=self.mw.col.decks.current()["name"]
        ):
            op.run_in_background()

    ######################################################################

    def _v1_upgrade_message(self, required: bool) -> str:
        if not required:
            return ""

        update_required = tr.scheduling_update_required().replace("V2", "v3")

        return f"""
<center>
<div class=callout>
    <div>
      {update_required}
    </div>
    <div>
      <button onclick='pycmd("v2upgrade")'>
        {tr.scheduling_update_button()}
      </button>
      <button onclick='pycmd("v2upgradeinfo")'>
        {tr.scheduling_update_more_info_button()}
      </button>
    </div>
</div>
</center>
"""

    def _confirm_upgrade(self) -> None:
        if self.mw.col.sched_ver() == 1:
            self.mw.col.mod_schema(check=True)
            self.mw.col.upgrade_to_v2_scheduler()
        self.mw.col.set_v3_scheduler(True)

        showInfo(tr.scheduling_update_done())
        self.refresh()
