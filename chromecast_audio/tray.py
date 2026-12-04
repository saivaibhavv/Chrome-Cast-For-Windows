"""Notification-area (system tray) icon with quick controls."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import pystray
from PIL import Image, ImageDraw, ImageEnhance

from . import APP_NAME, resource_path

log = logging.getLogger(__name__)


def _icons() -> tuple[Image.Image, Image.Image]:
    """(idle, casting) tray images."""
    try:
        base = Image.open(resource_path("assets/icon.png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
    except OSError:
        base = Image.new("RGBA", (64, 64), (26, 115, 232, 255))
    alpha = base.getchannel("A")
    idle = ImageEnhance.Color(base).enhance(0.0)
    idle = ImageEnhance.Brightness(idle).enhance(0.9)
    idle.putalpha(alpha)
    casting = base.copy()
    d = ImageDraw.Draw(casting)
    d.ellipse([40, 40, 63, 63], fill=(52, 199, 89, 255), outline=(255, 255, 255, 255), width=3)
    return idle, casting


class Tray:
    """Reads state from ``view`` (plain attributes, safe to read from any
    thread) and reports clicks through ``post(action, arg)``, which the
    window handles on its own thread."""

    def __init__(self, view, post: Callable[[str, object], None]):
        self.view = view
        self.post = post
        self._idle_img, self._cast_img = _icons()
        self.icon = pystray.Icon("ChromecastAudio", self._idle_img, APP_NAME, self._menu())
        self._thread: threading.Thread | None = None

    # --- menu --------------------------------------------------------------
    def _menu(self) -> pystray.Menu:
        v = self.view
        item = pystray.MenuItem

        def act(action, arg=None):
            return lambda _icon, _item: self.post(action, arg)

        def cast_text(_):
            if v.state == "casting":
                return f"Stop casting to {v.speaker_name}"
            if v.state == "starting":
                return "Cancel connecting"
            return f"Start casting to {v.speaker_name}" if v.speaker_name else "Start casting"

        def speaker_items():
            if not v.speakers:
                yield item("No speakers found", None, enabled=False)
                return
            for s in v.speakers:
                yield item(s.label, act("select_speaker", s.uuid),
                           checked=lambda _i, u=s.uuid: v.selected_uuid == u, radio=True)
            yield pystray.Menu.SEPARATOR
            yield item("Search again", act("refresh"))

        def volume_items():
            for pct in range(100, -1, -10):
                yield item(f"{pct}%", act("volume", pct),
                           checked=lambda _i, p=pct: v.state == "casting" and round(v.volume / 10) * 10 == p,
                           radio=True)

        return pystray.Menu(
            item(f"Open {APP_NAME}", act("show"), default=True),
            pystray.Menu.SEPARATOR,
            item(cast_text, act("toggle"), enabled=lambda _: bool(v.speakers) or v.state != "idle"),
            item("Speaker", pystray.Menu(speaker_items)),
            item("Speaker volume", pystray.Menu(volume_items), enabled=lambda _: v.state == "casting"),
            item("Mute this PC while casting", act("silence_pc"), checked=lambda _: v.silence_on),
            pystray.Menu.SEPARATOR,
            item("Start with Windows", act("start_with_windows"), checked=lambda _: v.start_with_windows),
            item("Start casting when the app opens", act("autostart_cast"), checked=lambda _: v.autostart_on),
            pystray.Menu.SEPARATOR,
            item("Help && updates (GitHub)", act("help")),
            item("More apps by PiCode Development", act("more_apps")),
            item("Quit", act("quit")),
        )

    # --- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        self._thread.start()

    def refresh(self, tooltip: str) -> None:
        try:
            self.icon.icon = self._cast_img if self.view.state == "casting" else self._idle_img
            self.icon.title = tooltip[:120]
            self.icon.update_menu()
        except Exception as e:
            log.debug("Tray refresh failed: %s", e)

    def notify(self, message: str, title: str = APP_NAME) -> None:
        try:
            self.icon.notify(message, title)
        except Exception as e:
            log.debug("Tray notify failed: %s", e)

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
