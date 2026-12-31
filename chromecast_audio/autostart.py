"""'Start with Windows': a per-user Run registry entry (no admin needed)."""

from __future__ import annotations

import logging
import os
import sys
import winreg

log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "ChromecastAudio"
TRAY_FLAG = "--tray"


def launch_command() -> str:
    """Command Windows runs at sign-in: start hidden in the tray."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {TRAY_FLAG}'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    app = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
    return f'"{pythonw}" "{app}" {TRAY_FLAG}'


def _current() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, VALUE_NAME)[0]
    except OSError:
        return None


def is_enabled() -> bool:
    return _current() is not None


def set_enabled(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
    log.info("Start with Windows: %s", enabled)


def repair() -> None:
    """If enabled but the app moved (or was updated elsewhere), point it here."""
    if os.environ.get("CHROMECAST_AUDIO_HOME"):
        return                       # a second copy for testing must not take over the installed one's entry
    cur = _current()
    if cur is not None and cur != launch_command():
        try:
            set_enabled(True)
        except OSError as e:
            log.warning("Could not update startup entry: %s", e)
