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

CLI_FLAGS = ("--list", "--list-sources", "--list-screens", "--speaker")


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


def between(low: int, high: int):
    """An argparse type: a whole number from low to high."""
    def number(text: str) -> int:
        value = int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low} to {high}")
        return value
    return number


def screen_options(args):
    """The screen options from the command line, or None for sound only."""
    from .screen import ScreenOptions

    if not args.screen:
        return None
    return ScreenOptions(source=args.screen_source, height=0 if args.screen == "auto" else int(args.screen),
                         fit=args.screen_fit, margin=args.screen_margin, adapt=not args.no_adapt,
                         fps=args.screen_fps, bitrate=args.screen_bitrate, codec=args.screen_codec,
                         ignore_limits=args.ignore_device_limits)


def run_cli(args) -> int:
    from .capture import list_output_devices
    from .engine import Engine

    if args.list_screens:
        from .screen import list_sources

        for spec, label in list_sources():
            print(f"{spec:28} {label}")
        return 0
    if args.list_sources:
        default, names = list_output_devices()
        for n in names:
            print(("* " if n == default else "  ") + n)
        return 0

    settings = Settings()
    idle = threading.Event()
    casting = threading.Event()
    failed = threading.Event()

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
            failed.set()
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
        engine.start(speaker.uuid, args.source or "", args.bitrate * 1000, args.delay, args.silence_pc,
                     screen=screen_options(args))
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
                st = engine.stats()
                print("  stats: {frames} sent, {dropped} dropped, {retransmits} resent, rtt {rtt_ms:.1f} ms, "
                      "feedback {feedback_age:.2f}s ago".format(**st), flush=True)
                if "video_frames" in st:
                    print("  video: {video_frames} sent, {video_dropped} dropped, {video_retransmits} resent, "
                          "{encode_ms:.1f} ms/frame to encode".format(**st), flush=True)
            time.sleep(0.25)
        st = engine.stats()
        if "video_frames" in st:
            print("Screen: {video_frames} frames sent, {video_dropped} dropped, {video_retransmits} resent".format(**st))
        if st:
            print("Stream: {frames} frames sent, {dropped} dropped, {retransmits} resent, "
                  "round-trip {rtt_ms:.1f} ms, speaker playout delay {delay_ms} ms".format(**st))
        return 1 if failed.is_set() else 0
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
    p.add_argument("--bitrate", type=int, default=192, choices=[32, 64, 128, 192, 256, 320], help="Opus kbps")
    p.add_argument("--delay", type=between(50, 1000), default=200, metavar="MS",
                   help="playout delay, the speaker's buffer: 50 to 1000 ms (default: 200)")
    p.add_argument("--silence-pc", action="store_true", help="mute this PC while casting")
    p.add_argument("--screen", nargs="?", const="auto", metavar="HEIGHT",
                   choices=["auto", "480", "720", "1080", "1440", "2160"],
                   help="also show the screen on a TV or set-top box: auto, or at most this many pixels tall")
    p.add_argument("--screen-source", default="display:primary", metavar="WHAT",
                   help="display:primary (default) or window:<handle> (see --list-screens)")
    p.add_argument("--screen-fit", default="fit", choices=["fit", "fill", "stretch"],
                   help="how the screen is fitted to the TV when their shapes differ")
    p.add_argument("--screen-margin", type=int, default=0, choices=[0, 2, 3, 4, 5, 6, 8, 10], metavar="PERCENT",
                   help="black border on each side of the screen picture, if your TV cuts off its edges")
    p.add_argument("--screen-fps", type=int, default=0, choices=[0, 15, 24, 30, 60], metavar="FPS",
                   help="screen frame rate (default: 30)")
    p.add_argument("--screen-bitrate", type=between(0, 100), default=0, metavar="MBIT",
                   help="screen video bitrate in Mbit/s (default: follows the picture size)")
    p.add_argument("--screen-codec", default="auto", choices=["auto", "vp8", "h264"], help="screen video codec")
    p.add_argument("--ignore-device-limits", action="store_true",
                   help="send the screen at the size and frame rate chosen even if the device says it shows less")
    p.add_argument("--no-adapt", action="store_true", help="don't lower the screen quality when Wi-Fi struggles")
    p.add_argument("--list-screens", action="store_true", help="list the displays and windows that can be shown")
    p.add_argument("--volume", type=between(0, 100), help="set speaker volume 0-100")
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
