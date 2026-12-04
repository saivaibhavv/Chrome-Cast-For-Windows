"""Launcher used by run.bat and the PyInstaller build."""

import sys

from chromecast_audio.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
