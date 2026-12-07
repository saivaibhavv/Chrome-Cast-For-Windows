"""Chromecast Audio: stream everything Windows plays to a Google Cast speaker."""

import os
import sys

APP_NAME = "Chromecast Audio"
APP_ID = "ChromecastAudio"
COMPANY = "PiCode Development"
AUTHOR = "Vaibhav Dewangan"
COPYRIGHT = f"Copyright (c) 2026 {COMPANY} ({AUTHOR})"
REPO_URL = "https://github.com/saivaibhavv/Chrome-Cast-For-Windows"
MORE_APPS_URL = "https://saivaibhavv.github.io/picode-apps/"   # all PiCode Development apps
__version__ = "1.2.1"


def resource_path(relative: str) -> str:
    """Path to a bundled file, both from source and inside the PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)
