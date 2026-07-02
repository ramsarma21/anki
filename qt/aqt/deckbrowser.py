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
from anki.decks import DeckCollapseScope, DeckId, DeckTreeNode
from aqt import AnkiQt, gui_hooks
from aqt.deckoptions import display_options_for_deck_id
from aqt.operations import QueryOp
from aqt.operations.deck import (
    add_deck_dialog,
    remove_decks,
    rename_deck,
    reparent_decks,
    set_current_deck,
    set_deck_collapsed,
)
from aqt.qt import *
from aqt.sound import av_player
from aqt.toolbar import BottomBar
from aqt.utils import getOnlyText, openLink, shortcut, showInfo, tr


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

    def show(self) -> None:
        av_player.stop_and_clear_queue()
        self.web.set_bridge_command(self._linkHandler, self)
        # redraw top bar for theme change
        self.mw.toolbar.redraw()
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
        if cmd == "dashboard":
            self.mw.moveToState("dashboard")
        elif cmd == "nav":
            self.mw.dashboard.view = arg or "home"
            self.mw.moveToState("dashboard")
        elif cmd == "study":
            self.mw.onOverview()
        elif cmd == "decks":
            self.refresh()
        elif cmd == "addcard":
            self.mw.onAddCard()
        elif cmd == "theme":
            from aqt.dashboard import toggle_theme

            toggle_theme(self.mw)
            self.refresh()
        elif cmd == "open":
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
.cc-banner{max-width:720px;margin:6px auto 18px;padding:14px 18px;border-radius:14px;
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
.dt-page{max-width:940px;margin:0 auto;padding:2px 18px 14px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  color:var(--fg);}
.dt-head{display:flex;align-items:baseline;gap:12px;margin:2px 4px 16px;}
.dt-title{font-size:1.45em;font-weight:800;letter-spacing:.01em;}
.dt-sub{opacity:.55;font-size:.9em;font-weight:600;}
.dt-grid{display:grid;gap:16px;
  grid-template-columns:repeat(auto-fill,minmax(238px,1fr));}
.dt-card{display:flex;flex-direction:column;gap:14px;text-align:left;cursor:pointer;
  font:inherit;color:inherit;border-radius:16px;padding:18px 18px 15px;
  background:var(--canvas-elevated,#fff);border:1px solid var(--border,#e6e6e6);
  box-shadow:0 6px 18px rgba(0,0,0,.04);
  transition:transform .1s ease,box-shadow .12s ease,border-color .12s ease;}
.dt-card:hover{transform:translateY(-3px);
  border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 50%,transparent);
  box-shadow:0 14px 30px rgba(0,0,0,.10);}
.dt-card.ready{border-left:4px solid var(--meercat-gold,#c99a1f);}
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
</style>
"""

    def _render_topic_grid(self, top: DeckTreeNode) -> str:
        # Single-deck mode: the one top-level deck is the master; its children
        # are the study topics. Render them as an intuitive card grid rather
        # than a New/Learn/Due spreadsheet.
        master = top.children[0] if top.children else None
        if master is None:
            return f"{self._GRID_CSS}<div class='dt-empty'>No topics yet.</div>"

        topics = list(master.children) if master.children else [master]
        cards = "".join(self._topic_card(node) for node in topics)
        label = "topic" if len(topics) == 1 else "topics"
        return (
            f"{self._GRID_CSS}"
            "<div class='dt-page'>"
            "<div class='dt-head'>"
            f"<span class='dt-title'>{html.escape(master.name)}</span>"
            f"<span class='dt-sub'>{len(topics)} {label}</span>"
            "</div>"
            f"<div class='dt-grid'>{cards}</div>"
            "</div>"
        )

    def _topic_card(self, node: DeckTreeNode) -> str:
        new, learn, due = node.new_count, node.learn_count, node.review_count
        ready = (new + learn + due) > 0

        def chip(count: int, name: str) -> str:
            hot = " hot" if count else ""
            return (
                f"<span class='dt-chip{hot}'><b>{count}</b>{name}</span>"
            )

        cta = (
            "Study &rarr;"
            if ready
            else "All caught up"
        )
        return (
            f"<button class='dt-card {'ready' if ready else ''}' "
            f"onclick=\"return pycmd('open:{node.deck_id}')\">"
            "<div class='dt-top'>"
            f"<span class='dt-name'>{html.escape(node.name)}</span>"
            f"<span class='dt-gear' title='Options' "
            f"onclick=\"event.stopPropagation();return pycmd('opts:{node.deck_id}')\">"
            "&#9881;</span>"
            "</div>"
            "<div class='dt-stats'>"
            f"{chip(new, 'New')}{chip(learn, 'Learn')}{chip(due, 'Due')}"
            "</div>"
            f"<div class='dt-cta'>{cta}</div>"
            "</button>"
        )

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
        m = QMenu(self.mw)
        a = m.addAction(tr.actions_rename())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._rename(DeckId(int(did))))
        a = m.addAction(tr.actions_options())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._options(DeckId(int(did))))
        a = m.addAction(tr.actions_export())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._export(DeckId(int(did))))
        a = m.addAction(tr.actions_delete())
        assert a is not None
        qconnect(a.triggered, lambda b, did=did: self._delete(DeckId(int(did))))
        gui_hooks.deck_browser_will_show_options_menu(m, int(did))
        m.popup(QCursor.pos())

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

    def _options(self, did: DeckId) -> None:
        display_options_for_deck_id(did)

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
