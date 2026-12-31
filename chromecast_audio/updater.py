"""Self-update: ask GitHub for the newest release, download the right installer, check it, install it.

No Qt in here, so it is easy to test. ``Updater`` runs the network work on a thread and reports through
``emit(stage, **data)``; the window turns those into what you see.

What happens depends on how the app was installed:

* **installer** (the setup.exe): the new setup.exe is run silently over the old install, then the app is
  started again. Per-user, so no admin prompt.
* **portable** (the single .exe): the new .exe replaces the running one once it has closed.
* **manual** (MSI, or running from source): only tells you a new version is out and opens the download page.

Safety: only the project's own GitHub release URLs are accepted, and a download is used only if its SHA-256
matches ``SHA256SUMS.txt`` from the same release. (That catches a damaged or swapped file, but both files come
from the same release, so it does not protect against someone who controls the release itself.)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from . import APP_ID, REPO_URL, __version__

log = logging.getLogger(__name__)

REPO = REPO_URL.rstrip("/").split("github.com/")[-1]            # "owner/name"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
RELEASES_PAGE = f"{REPO_URL.rstrip('/')}/releases/latest"
CHECK_EVERY = 2 * 3600                  # seconds between background checks
CHECK_ON_OPEN = 10 * 60                 # starting the app or opening its window checks again after this long
MAX_SETUP_BYTES = 400 * 1024 * 1024     # refuse anything absurd
SUMS_NAME = "SHA256SUMS.txt"
TIMEOUT = 15


# ----------------------------------------------------------------------------------------- versions
def parse_version(text: str) -> tuple[int, ...]:
    """'v1.4.10' -> (1, 4, 10); anything after the numbers ('-beta') is ignored. () if it is not a version."""
    m = re.match(r"\s*v?(\d+(?:\.\d+){0,3})", text or "")
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


def is_newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


# ------------------------------------------------------------------------------------ how we're installed
def arch() -> str:
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"


def install_kind() -> str:
    """'installer', 'portable' or 'manual' (see the module notes)."""
    if not getattr(sys, "frozen", False):
        return "manual"
    here = os.path.dirname(os.path.abspath(sys.executable))
    if os.path.exists(os.path.join(here, "unins000.exe")):
        return "installer"
    bundle = os.path.abspath(getattr(sys, "_MEIPASS", here))
    try:
        inside = os.path.commonpath([here, bundle]) == here
    except ValueError:                                           # different drives
        inside = False
    if not inside:                                               # unpacked to a temp folder: a one-file exe
        return "portable"
    return "manual"                                              # a one-folder build without our uninstaller: MSI


def updates_dir() -> str:
    from .settings import data_dir

    path = os.path.join(data_dir(), "updates")
    os.makedirs(path, exist_ok=True)
    return path


# ------------------------------------------------------------------------------------------ the release
@dataclass
class Release:
    version: str
    notes: str
    page: str
    asset_name: str = ""
    asset_url: str = ""
    sums_url: str = ""
    size: int = 0

    @property
    def downloadable(self) -> bool:
        return bool(self.asset_url and self.sums_url)


def _trusted(url: str) -> bool:
    return isinstance(url, str) and url.startswith(DOWNLOAD_PREFIX)


def asset_name_for(kind: str, architecture: str) -> str:
    if kind == "installer":
        return f"ChromecastAudio-{architecture}-setup.exe"
    if kind == "portable":
        return f"ChromecastAudio-{architecture}-portable.exe"
    return ""


def release_from_json(data: dict, kind: str, architecture: str) -> Release | None:
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    if not parse_version(tag):
        return None
    wanted = asset_name_for(kind, architecture)
    rel = Release(version=".".join(map(str, parse_version(tag))), notes=str(data.get("body") or ""),
                  page=str(data.get("html_url") or RELEASES_PAGE))
    if not rel.page.startswith(REPO_URL):
        rel.page = RELEASES_PAGE
    for a in data.get("assets") or []:
        name, url = a.get("name"), a.get("browser_download_url")
        if not _trusted(url):
            continue
        if wanted and name == wanted:
            rel.asset_name, rel.asset_url, rel.size = name, url, int(a.get("size") or 0)
        elif name == SUMS_NAME:
            rel.sums_url = url
    return rel


def _open(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_ID}/{__version__}",
                                               "Accept": "application/vnd.github+json, */*"})
    return urllib.request.urlopen(req, timeout=TIMEOUT)    # https only; certificates are checked


def fetch_latest(kind: str | None = None, architecture: str | None = None) -> Release | None:
    with _open(LATEST_URL) as r:
        data = json.loads(r.read(2_000_000).decode("utf-8", "replace"))
    return release_from_json(data, kind or install_kind(), architecture or arch())


def expected_hash(sums_text: str, name: str) -> str | None:
    for line in sums_text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m and m.group(2) == name:
            return m.group(1).lower()
    return None


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class UpdateError(Exception):
    pass


def download(rel: Release, folder: str, progress: Callable[[float], None] | None = None,
             cancel: threading.Event | None = None) -> str:
    """Download the release's file into ``folder`` and return its path once its SHA-256 is verified."""
    if not rel.downloadable or not (_trusted(rel.asset_url) and _trusted(rel.sums_url)):
        raise UpdateError("This release has no file for this PC.")
    with _open(rel.sums_url) as r:
        want = expected_hash(r.read(200_000).decode("utf-8", "replace"), rel.asset_name)
    if not want:
        raise UpdateError("The release has no checksum for the download.")
    dest = os.path.join(folder, f"{rel.version}-{rel.asset_name}")
    if os.path.exists(dest) and sha256_of(dest) == want:          # fetched earlier and still intact
        return dest
    part = dest + ".part"
    h = hashlib.sha256()
    done = 0
    try:
        with _open(rel.asset_url) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or rel.size or 0)
            if total > MAX_SETUP_BYTES:
                raise UpdateError("The download is larger than expected.")
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("Cancelled.")
                block = r.read(256 * 1024)
                if not block:
                    break
                f.write(block)
                h.update(block)
                done += len(block)
                if done > MAX_SETUP_BYTES:
                    raise UpdateError("The download is larger than expected.")
                if progress and total:
                    progress(min(1.0, done / total))
        if h.hexdigest() != want:
            raise UpdateError("The download did not match its checksum, so it was not used.")
        os.replace(part, dest)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    return dest


def prune(folder: str, keep: str | None = None) -> None:
    """Delete downloads left over from earlier versions."""
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if path != keep and os.path.isfile(path) and (name.endswith((".exe", ".part", ".cmd"))):
                os.remove(path)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------- installing
def _cmd_quote(path: str) -> str:
    return '"' + path.replace("%", "%%") + '"'


_FIND = '"%SystemRoot%\\System32\\find.exe"'       # full paths: never whatever else is first on PATH
_PING = '"%SystemRoot%\\System32\\PING.EXE"'


def build_script(kind: str, package: str, exe: str, relaunch: bool, keep_startup: bool | None = None,
                 tray: bool = True, wait_pid: int | None = None) -> str:
    """The small batch file that finishes the update once the app has closed."""
    lines = ["@echo off", "chcp 65001 >nul", "setlocal"]
    if wait_pid:         # up to a minute for this app to finish closing (it stops the cast first)
        lines += ["set waited=0", ":wait",
                  f'"%SystemRoot%\\System32\\tasklist.exe" /fi "PID eq {int(wait_pid)}" /nh 2>nul | {_FIND} "{int(wait_pid)}" >nul || goto closed',
                  "set /a waited+=1", "if %waited% geq 60 goto closed", f"{_PING} -n 2 127.0.0.1 >nul", "goto wait",
                  ":closed"]
    start = f'start "" {_cmd_quote(exe)}' + (" --tray" if tray else "")
    if kind == "installer":
        tasks = "" if keep_startup is None else f' /MERGETASKS="{"" if keep_startup else "!"}startup"'
        lines.append(f'{_cmd_quote(package)} /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS{tasks}')
        lines.append(f"del /f /q {_cmd_quote(package)} >nul 2>&1")
    elif kind == "portable":
        lines += ["set tries=0", ":again",
                  f"move /y {_cmd_quote(package)} {_cmd_quote(exe)} >nul 2>&1 && goto done",
                  "set /a tries+=1", "if %tries% geq 60 goto done",
                  f"{_PING} -n 2 127.0.0.1 >nul", "goto again", ":done"]
    else:
        raise UpdateError("This copy cannot update itself.")
    if relaunch:
        lines.append(start)
    lines.append('(goto) 2>nul & del /f /q "%~f0"')
    return "\r\n".join(lines) + "\r\n"


def launch_update(kind: str, package: str, relaunch: bool, exe: str | None = None,
                  keep_startup: bool | None = None, tray: bool = True, wait_pid: int | None = None) -> None:
    """Start the batch file detached, so it carries on after this process exits. Call it as the app quits."""
    exe = exe or sys.executable
    script = os.path.join(os.path.dirname(package), "apply-update.cmd")
    with open(script, "w", encoding="utf-8", newline="") as f:
        f.write(build_script(kind, package, exe, relaunch, keep_startup, tray, wait_pid))
    # A hidden console of its own (not DETACHED_PROCESS: the tools the script calls need a console to run in).
    flags = 0x08000000 | 0x00000200                     # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(["cmd.exe", "/d", "/c", script], creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------------------------- the worker
class Updater:
    """Checks, downloads and stages updates. ``emit(stage, **data)`` is called from a worker thread.

    stages: checking, current (up to date), available (data: release), downloading (progress 0-1),
    ready (release, path), error (message).
    """

    def __init__(self, emit: Callable[..., None], folder: str | None = None, kind: str | None = None,
                 current: str = __version__):
        self._emit = emit
        self.kind = kind or install_kind()
        self.current = current
        self.folder = folder
        self.release: Release | None = None
        self.path: str | None = None
        self.busy = False
        self._lock = threading.Lock()
        self.last_check = 0.0

    @property
    def can_install(self) -> bool:
        return self.kind in ("installer", "portable")

    @property
    def ready(self) -> bool:
        return bool(self.path and os.path.exists(self.path))

    def check(self, download: bool) -> bool:
        """Look for a newer release on a thread (and fetch it when ``download``). False if already busy."""
        with self._lock:
            if self.busy:
                return False
            self.busy = True
        threading.Thread(target=self._run, args=(download,), name="updater", daemon=True).start()
        return True

    def _run(self, download_it: bool) -> None:
        try:
            self._emit("checking")
            rel = fetch_latest(self.kind)
            self.last_check = time.time()
            if rel is None or not is_newer(rel.version, self.current):
                self._emit("current", release=rel)
                return
            self.release = rel
            if self.ready and self.path and os.path.basename(self.path).startswith(rel.version + "-"):
                self._emit("ready", release=rel, path=self.path)
                return
            self._emit("available", release=rel)
            if download_it and self.can_install and rel.downloadable:
                self.fetch(rel)
        except UpdateError as e:
            self._emit("error", message=str(e))
        except Exception as e:      # offline, DNS, timeouts, odd replies: never a crash
            log.info("update check failed: %s", e)
            self._emit("error", message="Couldn't reach GitHub. Check your internet connection.")
        finally:
            self.busy = False

    def fetch(self, rel: Release) -> None:
        folder = self.folder or updates_dir()
        last = [0.0]

        def progress(frac: float) -> None:
            now = time.monotonic()
            if frac >= 1.0 or now - last[0] > 0.25:
                last[0] = now
                self._emit("downloading", progress=frac)

        self._emit("downloading", progress=0.0)
        self.path = download(rel, folder, progress)
        prune(folder, keep=self.path)
        self._emit("ready", release=rel, path=self.path)

    def download_now(self) -> bool:
        """Download the release found earlier (for when automatic updates are off)."""
        rel = self.release
        if rel is None or not rel.downloadable or not self.can_install:
            return False
        with self._lock:
            if self.busy:
                return False
            self.busy = True

        def work():
            try:
                self.fetch(rel)
            except UpdateError as e:
                self._emit("error", message=str(e))
            except Exception as e:
                log.info("update download failed: %s", e)
                self._emit("error", message="The download failed. Check your internet connection.")
            finally:
                self.busy = False

        threading.Thread(target=work, name="updater-download", daemon=True).start()
        return True

    def apply(self, relaunch: bool, keep_startup: bool | None = None, tray: bool = True) -> bool:
        """Hand over to the installer. Call it once the app has shut down, then exit."""
        if not (self.ready and self.can_install and self.path):
            return False
        try:
            launch_update(self.kind, self.path, relaunch, keep_startup=keep_startup, tray=tray,
                          wait_pid=os.getpid())
        except (OSError, UpdateError) as e:
            log.warning("could not start the update: %s", e)
            return False
        return True
