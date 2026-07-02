# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
from __future__ import annotations

import enum
import re
from collections.abc import Callable
from typing import Any, cast

import aqt
from anki.sync import SyncStatus
from aqt import gui_hooks, props
from aqt.qt import *
from aqt.sync import get_sync_status
from aqt.theme import theme_manager
from aqt.utils import tr
from aqt.webview import AnkiWebView, AnkiWebViewKind

# MeerCAT theme: one elegant, fixed palette applied to every webview. A warm,
# gold-accented look layered over Anki's neutral base for both light and dark.
# It switches automatically with Anki's light/dark toggle (Anki adds the
# `night-mode` class to <html>), so there is no per-colour switching UI: the
# same stylesheet carries both palettes and the class picks which one is live.
MEERCAT_THEME_CSS = """
:root{
  --meercat-gold:#c99a1f; --meercat-gold-bright:#e8b923; --meercat-ink:#3a2d00;
  --canvas:#faf7f0; --canvas-elevated:#ffffff; --canvas-inset:#ffffff;
  --canvas-overlay:#fffdf7; --canvas-code:#f3eee2;
  --canvas-glass:rgba(255,255,255,0.55);
  --fg:#2b2620; --fg-subtle:#6f6658; --fg-faint:#b6ac98; --fg-disabled:#b6ac98;
  --fg-link:#b3860f;
  --border:#e7dfce; --border-subtle:#efe9db; --border-strong:#cebf9d;
  --border-focus:#c99a1f;
  --highlight-bg:#f0e2b8; --highlight-fg:#2b2620;
  --selected-bg:#f0e2b8; --selected-fg:#2b2620;
  --button-primary-bg:#c99a1f;
  --button-primary-gradient-start:#d8a726; --button-primary-gradient-end:#bd8c14;
  --shadow:rgba(80,66,30,0.16); --shadow-subtle:rgba(80,66,30,0.08);
  accent-color:#c99a1f;
}
:root.night-mode{
  --meercat-gold:#e8b923; --meercat-gold-bright:#f2c93b; --meercat-ink:#3a2d00;
  --canvas:#1b1915; --canvas-elevated:#26231c; --canvas-inset:#211e18;
  --canvas-overlay:#2a2620; --canvas-code:#161309;
  --canvas-glass:rgba(38,35,28,0.55);
  --fg:#ece5d6; --fg-subtle:#a89e8b; --fg-faint:#6b6353; --fg-disabled:#6b6353;
  --fg-link:#e8b923;
  --border:#39342a; --border-subtle:#2d2921; --border-strong:#4d4636;
  --border-focus:#e8b923;
  --highlight-bg:#4a3f1e; --highlight-fg:#f6efdf;
  --selected-bg:#4a3f1e; --selected-fg:#f6efdf;
  --button-primary-bg:#e8b923;
  --button-primary-gradient-start:#f0c53a; --button-primary-gradient-end:#d9a916;
  --shadow:rgba(0,0,0,0.5); --shadow-subtle:rgba(0,0,0,0.32);
  accent-color:#e8b923;
}
"""


def _on_webview_will_set_content(web_content: Any, context: Any) -> None:
    """Apply the MeerCAT theme to every page as it is built. The stylesheet is
    appended last so it overrides Anki's default palette variables, and it
    carries both light and dark values keyed on the `night-mode` class."""
    web_content.head += f"<style id='meercat-theme'>{MEERCAT_THEME_CSS}</style>"


# Top toolbar chrome: a full-width row with the Dashboard button on the left and
# the live study counts (new / learning / due) on the right. The counts are big
# and colour-coded, and the active queue gets a gold highlight.
_TOP_BAR_CSS = """
.header{display:flex !important;align-items:center !important;
  padding:6px 18px !important;background:transparent !important;
  border:0 !important;box-shadow:none !important;}
.left-tray,.right-tray{display:none !important;}
.toolbar{justify-self:stretch !important;width:100% !important;
  white-space:nowrap;background:transparent !important;}
#cc-toprow{display:flex;align-items:center;justify-content:space-between;
  width:100%;gap:16px;
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}
#cc-dashbtn{display:inline-flex;align-items:center;gap:8px;
  background:var(--meercat-gold,#c99a1f);color:var(--meercat-ink,#3a2d00);
  border-radius:12px;padding:7px 16px 7px 12px;font-weight:800;font-size:.95em;
  text-decoration:none;
  box-shadow:0 3px 12px color-mix(in srgb,var(--meercat-gold,#c99a1f) 40%,transparent);
  transition:filter .12s,transform .06s;}
#cc-dashbtn:hover{filter:brightness(1.06);}
#cc-dashbtn:active{transform:translateY(1px);}
#cc-dashbtn img{height:22px;width:auto;display:block;}
#cc-counts{display:flex;align-items:stretch;gap:8px;}
.cc-cnt{display:flex;flex-direction:column;align-items:center;justify-content:center;
  min-width:60px;padding:4px 13px;border-radius:11px;line-height:1.05;
  background:color-mix(in srgb,currentColor 6%,transparent);
  border:1px solid color-mix(in srgb,currentColor 10%,transparent);}
.cc-cnt b{font-size:1.34em;font-weight:800;letter-spacing:-.01em;
  color:var(--meercat-gold,#c99a1f);}
/* During review the toolbar takes on the (often dark) card background, so the
   labels are kept light in both app themes to stay readable. */
.cc-cnt small{font-size:.62em;font-weight:700;text-transform:uppercase;
  letter-spacing:.06em;color:rgba(255,255,255,.72);margin-top:2px;}
/* The active queue is emphasised: brighter gold number + gold pill. */
.cc-cnt.active b{color:var(--meercat-gold-bright,#e8b923);}
.cc-cnt.active{background:color-mix(in srgb,var(--meercat-gold,#c99a1f) 22%,transparent);
  border-color:color-mix(in srgb,var(--meercat-gold,#c99a1f) 55%,transparent);}
"""


class HideMode(enum.IntEnum):
    FULLSCREEN = 0
    ALWAYS = 1


# wrapper class for set_bridge_command()
class TopToolbar:
    def __init__(self, toolbar: Toolbar) -> None:
        self.toolbar = toolbar


# wrapper class for set_bridge_command()
class BottomToolbar:
    def __init__(self, toolbar: Toolbar) -> None:
        self.toolbar = toolbar


class ToolbarWebView(AnkiWebView):
    hide_condition: Callable[..., bool]

    def __init__(
        self, mw: aqt.AnkiQt, kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT
    ) -> None:
        AnkiWebView.__init__(self, mw, kind=kind)
        self.mw = mw
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        self.disable_zoom()
        self.hidden = False
        self.hide_timer = QTimer()
        self.hide_timer.setSingleShot(True)
        self.reset_timer()

    def reset_timer(self) -> None:
        self.hide_timer.stop()
        self.hide_timer.setInterval(2000)

    def hide(self) -> None:
        self.hidden = True

    def show(self) -> None:
        self.hidden = False


class TopWebView(ToolbarWebView):
    def __init__(self, mw: aqt.AnkiQt) -> None:
        super().__init__(mw, kind=AnkiWebViewKind.TOP_TOOLBAR)
        self.web_height = 0
        qconnect(self.hide_timer.timeout, self.hide_if_allowed)

    def eventFilter(self, obj, evt):
        if handled := super().eventFilter(obj, evt):
            return handled

        # prevent collapse of both toolbars if pointer is inside one of them
        if evt.type() == QEvent.Type.Enter:
            self.reset_timer()
            self.mw.bottomWeb.reset_timer()
            return True

        return False

    def on_body_classes_need_update(self) -> None:
        super().on_body_classes_need_update()

        if self.mw.state == "review":
            if self.mw.pm.hide_top_bar():
                self.eval("""document.body.classList.remove("flat"); """)
            else:
                self.flatten()

        self.adjustHeightToFit()
        self.show()

    def _onHeight(self, qvar: int | None) -> None:
        super()._onHeight(qvar)
        if qvar:
            self.web_height = int(qvar)

    def hide_if_allowed(self) -> None:
        if self.mw.state != "review":
            return

        # Invariant: The `hide_if_allowed` method ensures that the fullscreen state is checked
        # and the menubar will be hidden if necessary
        # Note: The `eventFilter` and `_reviewState` methods in `qt/aqt/main.py` rely on this invariant
        if self.mw.fullscreen:
            self.mw.hide_menubar()

        if self.mw.pm.hide_top_bar():
            if (
                self.mw.pm.top_bar_hide_mode() == HideMode.FULLSCREEN
                and not self.mw.windowState() & Qt.WindowState.WindowFullScreen
            ):
                self.show()
                return

            self.hide()

    def hide(self) -> None:
        super().hide()

        self.hidden = True
        self.eval(
            """document.body.classList.add("hidden"); """,
        )

    def show(self) -> None:
        super().show()

        self.eval("""document.body.classList.remove("hidden"); """)

    def flatten(self) -> None:
        self.eval("""document.body.classList.add("flat"); """)

    def elevate(self) -> None:
        self.eval(
            """
            document.body.classList.remove("flat");
            document.body.style.removeProperty("background");
            """
        )

    def update_background_image(self) -> None:
        if self.mw.pm.minimalist_mode():
            return

        def set_background(computed: str) -> None:
            # remove offset from copy
            background = re.sub(r"-\d+px ", "0%", computed)
            # ensure alignment with main webview
            background = re.sub(r"\sfixed", "", background)
            # change computedStyle px value back to 100vw
            background = re.sub(r"\d+px", "100vw", background)

            self.eval(
                f"""
                    document.body.style.setProperty("background", '{background}');
                """
            )
            self.set_body_height(self.mw.web.height())

            # offset reviewer background by toolbar height
            if self.web_height:
                self.mw.web.eval(
                    f"""document.body.style.setProperty("background-position-y", "-{self.web_height}px"); """
                )

        self.mw.web.evalWithCallback(
            """window.getComputedStyle(document.body).background; """,
            set_background,
        )

    def set_body_height(self, height: int) -> None:
        self.eval(
            f"""document.body.style.setProperty("min-height", "{self.mw.web.height()}px"); """
        )

    def adjustHeightToFit(self) -> None:
        self.eval("""document.body.style.setProperty("min-height", "0px"); """)
        self.evalWithCallback("document.documentElement.offsetHeight", self._onHeight)

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        super().resizeEvent(event)

        self.mw.web.evalWithCallback(
            """window.innerHeight; """,
            self.set_body_height,
        )


class BottomWebView(ToolbarWebView):
    def __init__(self, mw: aqt.AnkiQt) -> None:
        super().__init__(mw, kind=AnkiWebViewKind.BOTTOM_TOOLBAR)
        qconnect(self.hide_timer.timeout, self.hide_if_allowed)

    def eventFilter(self, obj, evt):
        if handled := super().eventFilter(obj, evt):
            return handled

        if evt.type() == QEvent.Type.Enter:
            self.reset_timer()
            self.mw.toolbarWeb.reset_timer()
            return True

        return False

    def on_body_classes_need_update(self) -> None:
        super().on_body_classes_need_update()
        if self.mw.state == "review":
            self.show()

    def animate_height(self, height: int) -> None:
        self.web_height = height

        if self.mw.pm.reduce_motion() or height == self.height():
            self.setFixedHeight(height)
        else:
            # Collapse/Expand animation
            self.setMinimumHeight(0)
            self.animation = QPropertyAnimation(
                self, cast(QByteArray, b"maximumHeight")
            )
            self.animation.setDuration(int(theme_manager.var(props.TRANSITION)))
            self.animation.setStartValue(self.height())
            self.animation.setEndValue(height)
            qconnect(self.animation.finished, lambda: self.setFixedHeight(height))
            self.animation.start()

    def hide_if_allowed(self) -> None:
        if self.mw.state != "review":
            return

        if self.mw.pm.hide_bottom_bar():
            if (
                self.mw.pm.bottom_bar_hide_mode() == HideMode.FULLSCREEN
                and not self.mw.windowState() & Qt.WindowState.WindowFullScreen
            ):
                self.show()
                return

            self.hide()

    def hide(self) -> None:
        super().hide()

        self.hidden = True
        self.animate_height(1)

    def show(self) -> None:
        super().show()

        self.hidden = False
        if self.mw.state == "review":
            # delay to account for reflow
            def cb(height: int | None):
                # "When QWebEnginePage is deleted, the callback is triggered with an invalid value"
                if height is not None:
                    self.animate_height(height)

            self.mw.progress.single_shot(
                50,
                lambda: self.evalWithCallback(
                    "document.documentElement.offsetHeight", cb
                ),
                False,
            )
        else:
            self.adjustHeightToFit()


class Toolbar:
    def __init__(self, mw: aqt.AnkiQt, web: AnkiWebView) -> None:
        self.mw = mw
        self.web = web
        self.link_handlers: dict[str, Callable] = {
            "study": self._studyLinkHandler,
        }
        self.web.requiresCol = False
        # Inject the accent color theme into every page that gets built.
        if (
            _on_webview_will_set_content
            not in gui_hooks.webview_will_set_content._hooks
        ):
            gui_hooks.webview_will_set_content.append(_on_webview_will_set_content)

    def draw(
        self,
        buf: str = "",
        web_context: Any | None = None,
        link_handler: Callable[[str], Any] | None = None,
    ) -> None:
        web_context = web_context or TopToolbar(self)
        link_handler = link_handler or self._linkHandler
        self.web.set_bridge_command(link_handler, web_context)
        body = self._body.format(
            toolbar_content=self._centerLinks(),
            left_tray_content=self._left_tray_content(),
            right_tray_content=self._right_tray_content(),
        )
        self.web.stdHtml(
            body,
            css=["css/toolbar.css"],
            js=["js/vendor/jquery.min.js", "js/toolbar.js"],
            context=web_context,
        )
        self.web.adjustHeightToFit()

    def redraw(self) -> None:
        self.set_sync_active(self.mw.media_syncer.is_syncing())
        self.update_sync_status()
        gui_hooks.top_toolbar_did_redraw(self)

    # Available links
    ######################################################################

    def create_link(
        self,
        cmd: str,
        label: str,
        func: Callable,
        tip: str | None = None,
        id: str | None = None,
    ) -> str:
        """Generates HTML link element and registers link handler

        Arguments:
            cmd {str} -- Command name used for the JS → Python bridge
            label {str} -- Display label of the link
            func {Callable} -- Callable to be called on clicking the link

        Keyword Arguments:
            tip {Optional[str]} -- Optional tooltip text to show on hovering
                                   over the link (default: {None})
            id: {Optional[str]} -- Optional id attribute to supply the link with
                                   (default: {None})

        Returns:
            str -- HTML link element
        """

        self.link_handlers[cmd] = func

        title_attr = f'title="{tip}"' if tip else ""
        id_attr = f'id="{id}"' if id else ""

        return (
            f"""<a class=hitem tabindex="-1" aria-label="{label}" """
            f"""{title_attr} {id_attr} href=# onclick="return pycmd('{cmd}')">"""
            f"""{label}</a>"""
        )

    def _centerLinks(self) -> str:
        # Single-deck study app: the cluttered native toolbar (My Decks / Add
        # Card / Stats / Theme / Sync) is replaced by a full-width row with the
        # on-brand "Dashboard" button on the left and the live study counts
        # (new / learning / due) on the right. The dashboard and deck list use
        # the in-page MeerCAT nav and hide this toolbar entirely; the reviewer
        # feeds the counts in via ccSetCounts().
        self.link_handlers["dashboard"] = self._dashboardLinkHandler
        tip = tr.actions_shortcut_key(val="H")
        row = (
            f"<style>{_TOP_BAR_CSS}</style>"
            "<div id='cc-toprow'>"
            "<a id='cc-dashbtn' class='hitem' tabindex='-1' href=# "
            f'title="{tip}" onclick="return pycmd(\'dashboard\')">'
            "<img src='/_anki/imgs/meercat-head.png' alt=''> Dashboard</a>"
            "<div id='cc-counts'></div>"
            "</div>"
            "<script>"
            "function ccSetCounts(h){var e=document.getElementById('cc-counts');"
            "if(e)e.innerHTML=h;}"
            "</script>"
        )
        links = [row]
        gui_hooks.top_toolbar_did_init_links(links, self)
        return "\n".join(links)

    # Add-ons
    ######################################################################

    def _left_tray_content(self) -> str:
        left_tray_content: list[str] = []
        gui_hooks.top_toolbar_will_set_left_tray_content(left_tray_content, self)
        return self._process_tray_content(left_tray_content)

    def _right_tray_content(self) -> str:
        right_tray_content: list[str] = []
        gui_hooks.top_toolbar_will_set_right_tray_content(right_tray_content, self)
        return self._process_tray_content(right_tray_content)

    def _process_tray_content(self, content: list[str]) -> str:
        return "\n".join(f"""<div class="tray-item">{item}</div>""" for item in content)

    # Sync
    ######################################################################

    def _create_sync_link(self) -> str:
        name = tr.qt_misc_sync()
        title = tr.actions_shortcut_key(val="Y")
        label = "sync"
        self.link_handlers[label] = self._syncLinkHandler

        return f"""
<a class=hitem tabindex="-1" aria-label="{name}" title="{title}" id="{label}" href=# onclick="return pycmd('{label}')"
>{name}<img id=sync-spinner src='/_anki/imgs/refresh.svg'>
</a>"""

    def set_sync_active(self, active: bool) -> None:
        method = "add" if active else "remove"
        # The sync button was removed from the toolbar; guard against its absence.
        self.web.eval(
            "(function(){var e=document.getElementById('sync-spinner');"
            f"if(e)e.classList.{method}('spin');}})()"
        )

    def set_sync_status(self, status: SyncStatus) -> None:
        self.web.eval(
            "(function(){if(typeof updateSyncColor==='function')"
            f"updateSyncColor({status.required});}})()"
        )

    def update_sync_status(self) -> None:
        get_sync_status(self.mw, self.mw.toolbar.set_sync_status)

    # Link handling
    ######################################################################

    def _linkHandler(self, link: str) -> bool:
        if link in self.link_handlers:
            self.link_handlers[link]()
        return False

    def _dashboardLinkHandler(self) -> None:
        self.mw.moveToState("dashboard")

    def _deckLinkHandler(self) -> None:
        self.mw.moveToState("deckBrowser")

    def _studyLinkHandler(self) -> None:
        # if overview already shown, switch to review
        if self.mw.state == "overview":
            self.mw.col.startTimebox()
            self.mw.moveToState("review")
        else:
            self.mw.onOverview()

    def _addLinkHandler(self) -> None:
        self.mw.onAddCard()

    def _browseLinkHandler(self) -> None:
        self.mw.onBrowse()

    def _statsLinkHandler(self) -> None:
        self.mw.onStats()

    def _syncLinkHandler(self) -> None:
        self.mw.on_sync_button_clicked()

    # HTML & CSS
    ######################################################################

    _body = """
<div class="header">
  <div class="left-tray">{left_tray_content}</div>
  <div class="toolbar">{toolbar_content}</div>
  <div class="right-tray">{right_tray_content}</div>
</div>
"""


# Bottom bar
######################################################################


class BottomBar(Toolbar):
    _centerBody = """
<center id=outer><table width=100%% id=header><tr><td align=center>
%s</td></tr></table></center>
"""

    def draw(
        self,
        buf: str = "",
        web_context: Any | None = None,
        link_handler: Callable[[str], Any] | None = None,
    ) -> None:
        # note: some screens may override this
        web_context = web_context or BottomToolbar(self)
        link_handler = link_handler or self._linkHandler
        self.web.set_bridge_command(link_handler, web_context)
        self.web.stdHtml(
            self._centerBody % buf,
            css=["css/toolbar.css", "css/toolbar-bottom.css"],
            context=web_context,
        )
        self.web.adjustHeightToFit()
