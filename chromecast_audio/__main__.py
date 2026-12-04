"""Entry point. No arguments opens the window; see --help for command-line use."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from . import APP_NAME, __version__
from .settings import Settings, data_dir

CLI_FLAGS = ("--list", "--list-sources", "--speaker")


def setup_logging(console: bool, debug: bool = False) -> str:
    path = os.path.join(data_dir(), "app.log")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fh = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    if console and sys.stderr:
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(logging.Formatter("  log: %(message)s"))
        ch.setLevel(logging.DEBUG if debug else logging.WARNING)
        root.addHandler(ch)
    for noisy in ("pychromecast", "zeroconf", "comtypes"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path


def attach_parent_console() -> None:
    """The packaged exe has no console; borrow the one it was launched from."""
    if sys.stdout is not None and sys.stdout.isatty():
        return
    try:
        import ctypes

        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            print()
    except Exception:
        pass


def run_cli(args) -> int:
    from .capture import list_output_devices
    from .engine import Engine

    if args.list_sources:
        default, names = list_output_devices()
        for n in names:
            print(("* " if n == default else "  ") + n)
        return 0

    settings = Settings()
    idle = threading.Event()
    casting = threading.Event()

    def on_update(kind, **data):
        if kind == "state":
            print(f"[{data['state']}] {data['message']}", flush=True)
            if data["state"] == "casting":
                casting.set()
            elif data["state"] == "idle" and casting.is_set():
                idle.set()
        elif kind == "status":
            print(f"  {data['message']}", flush=True)
        elif kind == "error":
            print(f"ERROR: {data['message']}", flush=True)
            idle.set()
        elif kind == "firewall" and data.get("show"):
            print("  Hint: allow this program through Windows Firewall (run the app and click "
                  "'Allow in firewall').", flush=True)

    engine = Engine(settings, on_update, remember=False)
    engine.start_discovery()
    try:
        if args.list:
            time.sleep(args.wait)
            speakers = engine.speakers()
            if not speakers:
                print("No Cast speakers found.")
            for s in speakers:
                print(f"{s.label:40}  {s.model:28}  {s.host}")
            return 0

        deadline = time.monotonic() + 20
        speaker = None
        while speaker is None and time.monotonic() < deadline:
            speaker = engine.discovery.find(name=args.speaker)
            if speaker is None:
                time.sleep(0.5)
        if speaker is None:
            print(f"Speaker '{args.speaker}' not found.")
            return 2
        print(f"Found {speaker.name} ({speaker.host})")
        engine.start(speaker.uuid, args.source or "", args.bitrate * 1000, args.delay, args.silence_pc)
        if args.volume is not None:
            casting.wait(30)
            engine.set_volume(args.volume / 100)
        end = time.monotonic() + args.seconds if args.seconds else None
        print("Casting. Press Ctrl+C to stop.")
        next_stats = time.monotonic() + 5
        while not idle.is_set():
            now = time.monotonic()
            if end and now >= end:
                break
            if args.debug and now >= next_stats and engine.stats():
                next_stats = now + 5
                print("  stats: {frames} sent, {dropped} dropped, {retransmits} resent, rtt {rtt_ms:.1f} ms, "
                      "feedback {feedback_age:.2f}s ago".format(**engine.stats()), flush=True)
            time.sleep(0.25)
        st = engine.stats()
        if st:
            print("Stream: {frames} frames sent, {dropped} dropped, {retransmits} resent, "
                  "round-trip {rtt_ms:.1f} ms, speaker playout delay {delay_ms} ms".format(**st))
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        engine.shutdown()


def main() -> int:
    p = argparse.ArgumentParser(prog=APP_NAME, description="Cast all Windows audio to a Chromecast speaker.")
    p.add_argument("--list", action="store_true", help="list Cast speakers on the network")
    p.add_argument("--list-sources", action="store_true", help="list Windows output devices")
    p.add_argument("--speaker", help="cast to this speaker (name or part of it) without the window")
    p.add_argument("--source", help="output device to capture (default: Windows default device)")
    p.add_argument("--bitrate", type=int, default=192, choices=[64, 128, 192, 256], help="Opus kbps")
    p.add_argument("--delay", type=int, default=200, help="playout delay in ms (speaker buffer)")
    p.add_argument("--silence-pc", action="store_true", help="mute this PC while casting")
    p.add_argument("--volume", type=int, help="set speaker volume 0-100")
    p.add_argument("--seconds", type=float, help="stop after this many seconds")
    p.add_argument("--wait", type=float, default=5.0, help="discovery time for --list")
    p.add_argument("--tray", action="store_true", help="start hidden in the system tray")
    p.add_argument("--debug", action="store_true")
    p.add_argument("--version", action="version", version=__version__)

    cli = any(a.split("=")[0] in CLI_FLAGS + ("--help", "-h", "--version") for a in sys.argv[1:])
    if cli:
        attach_parent_console()
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    args = p.parse_args()
    setup_logging(console=cli, debug=args.debug)
    logging.getLogger(__name__).info("%s %s starting (%s)", APP_NAME, __version__, "cli" if cli else "gui")

    if cli:
        return run_cli(args)
    from .gui import run_gui

    return run_gui(start_hidden=args.tray)


if __name__ == "__main__":
    sys.exit(main())
