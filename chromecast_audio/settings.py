"""Persistent settings stored in %APPDATA%\\ChromecastAudio\\settings.json."""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from . import APP_ID

DEFAULTS: dict[str, Any] = {
    "speaker_uuid": None,      # last used speaker
    "speaker_name": None,
    "speaker_host": None,      # remembered IP: lets us find the speaker even if mDNS is blocked
    "source": "",              # "" = Windows default output device, else device name
    "bitrate": 192000,         # Opus bitrate
    "delay_ms": 200,           # target playout delay negotiated with the speaker
    "silence_pc": True,
    "mirror_screen": False,    # also show the PC's screen (TVs and set-top boxes only)
    "now_playing": True,       # while the screen isn't shown, a TV shows the cover, title and live visuals
    "now_playing_style": "poster",       # poster | flow | pulse
    "find_covers": True,       # look the song up online if the player gives only a tiny cover
    "screen_source": "display:primary",  # a window is never remembered
    "screen_height": 0,        # tallest picture to send; 0 = Auto (the PC screen's own height, up to 1080p)
    "screen_fit": "fit",       # fit | fill | stretch
    "screen_margin": 0,        # percent of the picture to leave black on every side (TV overscan)
    "screen_fps": 0,           # 0 = Auto (30)
    "screen_bitrate": 0,       # Mbit/s; 0 = Auto (follows the picture size)
    "screen_codec": "auto",    # auto | vp8 | h264
    "screen_ignore_limits": False,  # send what was chosen even if the device says it shows less
    "screen_adapt": True,      # lower the picture quality automatically when the network struggles
    "theme": "system",         # system | light | dark
    "autostart": False,
    "auto_update": True,       # look for new versions and install them without asking
    "update_tried": "",        # the version we last handed to the installer (stops a failing update looping)
    "update_checked": 0.0,     # when we last asked GitHub (epoch seconds)
    "window_geometry": None,   # last window size/position (Qt saveGeometry, base64)
    "pc_muted_device": None,   # device name we muted; restored on next launch after a crash
    "pc_muted_away": [],       # devices unplugged while we had them muted; unmuted when they are back
}


def data_dir() -> str:
    # CHROMECAST_AUDIO_HOME lets a second copy (e.g. for testing) keep its own settings.
    path = os.environ.get("CHROMECAST_AUDIO_HOME") or os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), APP_ID)
    os.makedirs(path, exist_ok=True)
    return path


def _usable(key: str, value: Any) -> bool:
    """Whether a value from the file has the type the app expects (the file may be damaged, or edited by hand)."""
    default = DEFAULTS[key]
    if default is None:
        return value is None or isinstance(value, str)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return type(value) is type(default)


class Settings:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(data_dir(), "settings.json")
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self._data.update({k: v for k, v in loaded.items() if k in DEFAULTS and _usable(k, v)})
        except (OSError, ValueError):
            pass

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._data[key]

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def update(self, **values: Any) -> None:
        with self._lock:
            self._data.update(values)
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, indent=2)
                os.replace(tmp, self.path)
            except OSError:
                pass
