# Chromecast Audio for Windows

PySide6 tray app (Windows 10/11, x64 and ARM64) that sends this PC's sound, and optionally its screen, to Google
Cast devices over native Cast Streaming. See README.md ("How it works" and the module table) for the design.

## Commands

```powershell
pip install -r requirements-dev.txt
python app.py --debug            # run
python -m pytest                 # all tests; needs no speaker and no network
python -m pytest tests/test_engine.py -k offline
python -m ruff check .
.\build.ps1 -NoInstallers        # packaged app
```

Set `CHROMECAST_AUDIO_HOME` to a temporary folder before running the app: otherwise it uses the installed copy's
settings, and if that copy is running, only brings up its window. `CHROMECAST_AUDIO_NO_UPDATE=1` stops update checks.
For GUI scripts without a visible window, set `QT_QPA_PLATFORM=offscreen`.

## Rules that aren't obvious from the code

- **Threads.** `Engine` owns all session state on its control thread; other threads only put items on its queue.
  Its events reach the window through `Bridge.event`. Never touch Qt widgets from another thread, and never block in
  a pychromecast callback.
- **Protocol.** Google's Open Screen (`cast/streaming`) is the reference. Check behaviour against its source, not
  memory, and link the file when changing packet formats or timing.
- **Receiver limits.** A receiver ignores frames more than 120 ahead of the last one it played: 1.2 s of 10 ms audio.
  Sending faster does not help a stalled stream.
- **One timeline.** Receivers play frames by RTP time, so the sound and picture of a stream share one `Timeline`
  origin, and every new stream gets a new one. A clock that outlives its stream makes the TV hold the sound back.
- **GPU capture.** Windows allows one per display and process, and PyAV's filter graphs are reference cycles: run
  `gc.collect()` after closing one, or the next fails and falls back to GDI.
- **Video bitrate.** Changing `bit_rate` on a running PyAV encoder does nothing for VP8 or x264; rebuild the encoder.
- **H.264.** Some TVs accept it, acknowledge a few pictures and then go silent; `_picture_trouble` switches to VP8.
- **Local port.** Streams reuse one UDP port, because receivers stay bound to the last sender address for about 15 s.
- **Theme.** Read `theme.X` while painting. A widget that stores a colour, pixmap or stylesheet needs `retheme()`,
  or it keeps the old colours when the theme is switched.
- **Window mirroring is a privacy promise.** When the chosen window is closed, hidden or can't be drawn, show black;
  never fall back to the display.
- **Now Playing card.** A bonus that must never cost the sound: the engine drops it after repeated trouble. If it can't
  be drawn, show black, never the display. It is painted off the Qt thread, so only `QImage`/`QPainter`, no
  widgets or `QPixmap`. Song titles are private: don't log
  them, and don't send them anywhere but as described next.
- **Original covers.** `covers.py` is the only place titles leave the PC, and only while `find_covers` is on. Never show
  a cover that wasn't compared with the player's own: titles are ambiguous. YouTube's search is the one its pages use,
  so read only picture addresses from it, and expect it to change: then the small cover simply stays.
- **Settings.** Every key needs a default in `settings.DEFAULTS`; unknown keys are dropped on load.

## Working here

- Casting takes over a real device in someone's home and may show their screen. Ask before testing on one.
- Add a regression test with every fix. User-visible changes get a line under **Unreleased** in CHANGELOG.md, in
  plain words.
- Commits and pull requests carry no AI attribution lines.
- Releases: CONTRIBUTING.md. Don't bump the version or push a tag unless asked.
