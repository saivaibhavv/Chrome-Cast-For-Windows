"""The original of a cover. Browsers hand Windows a tiny one: Chromium asks the page for 150 pixels (kDesiredImageSize in
content/browser/media/system_media_controls/system_media_controls_notifier.cc), and YouTube Music then gives 120.

So the song is looked up by title and artist, first at YouTube Music, then also at YouTube and Apple's iTunes Search API
(https://performance-partners.apple.com/resources/documentation/itunes-store-web-service-search-api/). Titles are often
ambiguous, but the tiny cover isn't: an original is used only if it is the same picture. YouTube has no public search
without a key; this is the one its own pages use, and it may change. Then the small cover stays, and nothing else.

Titles are private: they go to these searches, only if the user allows it, and never to the log. Originals are kept on
disk, longer the more often they are played.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QBuffer, QIODevice, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from . import APP_ID, __version__
from .settings import data_dir

log = logging.getLogger(__name__)

SMALLEST, SHARP = 48, 400        # pixels: below there is nothing to compare, from here on it is sharp enough
LARGEST = 2000                   # pixels: a cover larger than this only takes time
WANTED = 1080                    # pixels: what is asked for

TIMEOUT = 6.0                    # seconds for one answer
MOST_BYTES = 8_000_000
MOST_CANDIDATES = 24             # compared per search
RETRY_AFTER = 20.0               # seconds, if the network failed; twice as long each further time

SAME = 0.96                      # likeness (-1 to 1): the same cover from another shop has 0.98, other covers below 0.93
SURE = 0.99                      # no need to look at the rest
FLAT = 6.0                       # a cover with less contrast than this (0-255) fits too many others

KEEP_DAYS, KEEP_DAYS_AT_MOST = 14, 180       # a cover played once; twice as long for each further time
PLAYED_AGAIN_AFTER = 30 * 60.0   # seconds: until then it is still the same time
KEEP_BYTES = 100_000_000         # all covers together
KEPT_NAME = re.compile(r"[0-9a-f]{40}\.(\d{1,4})\.cover")
RECIPE = "2"                     # change it when the result would be different: kept covers are then fetched again
DAY = 24 * 3600.0


def read_image(data: bytes) -> QImage | None:
    image = QImage.fromData(data) if data else QImage()
    if image.isNull() or min(image.width(), image.height()) < 8:
        return None
    if max(image.width(), image.height()) > LARGEST:
        image = image.scaled(LARGEST, LARGEST, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    flat = QImage(image.size(), QImage.Format.Format_RGB32)          # a see-through cover gets a dark back
    flat.fill(QColor(24, 24, 28))
    p = QPainter(flat)
    p.drawImage(0, 0, image)
    p.end()
    return flat


def is_small(image: QImage) -> bool:
    width, height = image.width(), image.height()
    return SMALLEST <= min(width, height) < SHARP


# ------------------------------------------------------------------------------------ kept on disk
class Kept:
    """Originals on disk. A file is named after a fingerprint of the small cover, not the song, and the number of
    times it was played; its date says when that was last."""

    def __init__(self, folder: str | None = None):
        self._folder = folder
        self._writing = threading.Lock()

    @property
    def folder(self) -> str:
        if self._folder is None:
            self._folder = os.path.join(data_dir(), "covers")
        return self._folder

    @staticmethod
    def _fingerprint(small: bytes) -> str:
        return hashlib.sha256(RECIPE.encode() + small).hexdigest()[:40]

    def _files(self) -> list[tuple[str, int, float, int]]:
        """(path, times played, last played, bytes)"""
        found = []
        try:
            with os.scandir(self.folder) as entries:
                for e in entries:
                    if match := KEPT_NAME.fullmatch(e.name):
                        about = e.stat()
                        found.append((e.path, int(match[1]), about.st_mtime, about.st_size))
        except OSError:
            pass
        return found

    def _find(self, small: bytes) -> tuple[str, int, float, int] | None:
        name = self._fingerprint(small)
        return next((f for f in self._files() if os.path.basename(f[0]).startswith(name)), None)

    def get(self, small: bytes) -> bytes:
        """The original, or empty."""
        found = self._find(small)
        if found is None:
            return b""
        try:
            with open(found[0], "rb") as f:
                data = f.read()
            if QImage.fromData(data).isNull():                       # damaged
                os.remove(found[0])
                return b""
            return data
        except OSError:
            return b""

    def played(self, small: bytes) -> None:
        """Remember that its song is played (again)."""
        found = self._find(small)
        if found is None or abs(time.time() - found[2]) < PLAYED_AGAIN_AFTER:
            return
        again = os.path.join(self.folder, f"{self._fingerprint(small)}.{min(found[1] + 1, 9999)}.cover")
        try:
            os.replace(found[0], again)
            os.utime(again)
        except OSError:
            pass

    def put(self, small: bytes, large: bytes) -> None:
        path = os.path.join(self.folder, f"{self._fingerprint(small)}.1.cover")
        with self._writing:
            try:
                os.makedirs(self.folder, exist_ok=True)
                with open(path + ".tmp", "wb") as f:
                    f.write(large)
                os.replace(path + ".tmp", path)
            except OSError as e:                                     # a full disk: it is fetched again next time
                log.info("A cover can't be kept: %s", type(e).__name__)
            self._tidy()

    def tidy(self) -> None:
        """Delete what hasn't been played for long, and if all is too much, what would go next."""
        with self._writing:
            self._tidy()

    def _tidy(self) -> None:
        now = time.time()

        def left(times: int, last: float) -> float:
            return min(last, now) + min(KEEP_DAYS_AT_MOST, KEEP_DAYS * 2 ** min(times - 1, 10)) * DAY - now
        total = 0
        for path, times, last, size in sorted(self._files(), key=lambda f: left(f[1], f[2]), reverse=True):
            total += size
            if left(times, last) <= 0 or total > KEEP_BYTES:
                try:
                    os.remove(path)
                except OSError:
                    pass


# ----------------------------------------------------------------------------------- the same picture?
def _without_bars(image: QImage) -> QImage:
    """Without black bars: video pictures are often handed on in a 4:3 frame."""
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)[..., :3].max(2)
    box = []
    for lit, size in (((pixels > 24).mean(1) > 0.02, image.height()), ((pixels > 24).mean(0) > 0.02, image.width())):
        found = np.flatnonzero(lit)
        if not len(found):
            return image
        bar = min(int(found[0]), size - 1 - int(found[-1]))          # the same on both sides, or it is the picture
        box.append((bar, size - 2 * bar) if bar >= size * 0.04 else (0, size))
    (y, h), (x, w) = box
    return image.copy(QRect(x, y, w, h))


def _middle(image: QImage, shape: float) -> QImage:
    """Its middle, cropped to this width / height."""
    w, h = image.width(), image.height()
    cw, ch = min(w, max(1, round(h * shape))), min(h, max(1, round(w / shape)))
    return image.copy(QRect((w - cw) // 2, (h - ch) // 2, cw, ch))


def _tiny(image: QImage) -> np.ndarray:
    size = 24
    image = image.scaled(size * 4, size * 4, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(size * 4, size * 4, 4)[..., :3]
    return pixels.reshape(size, 4, size, 4, 3).mean((1, 3))


def likeness(one: QImage, other: QImage) -> float:
    """1: the same picture, whatever its size and brightness; other pictures are around 0. Either may be cropped to the
    middle of the other, as square covers are made from videos."""
    one, other = _without_bars(one), _without_bars(other)
    shapes = one.width() / one.height(), other.width() / other.height()
    shape = min(shapes, key=lambda s: abs(np.log(s)))                # the one closer to a square
    a, b = _tiny(_middle(one, shape)), _tiny(_middle(other, shape))
    if min(a.std(), b.std()) < FLAT:
        return 0.0
    a, b = a - a.mean((0, 1)), b - b.mean((0, 1))
    return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def _file(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPG", 94)
    return bytes(buffer.data())


# ------------------------------------------------------------------------------------------- the web
HOSTS = ("music.youtube.com", "www.youtube.com", "itunes.apple.com", "i.ytimg.com", "yt3.ggpht.com",
         ".googleusercontent.com", ".mzstatic.com")
GOOGLE = re.compile(r"(https://(?:lh3\.googleusercontent|yt3\.googleusercontent|yt3\.ggpht)\.com/[\w/-]{20,}=)[ws]\d+")
VIDEO = re.compile(r"https://i\.ytimg\.com/vi(?:_webp)?/([\w-]{11})/")
VIDEOS_ONLY = "EgWKAQIQAWoKEAMQBBAJEAoQBQ%3D%3D"                    # YouTube Music's own filter


def fetch(url: str, body: dict | None = None) -> bytes:
    host = urllib.parse.urlsplit(url).hostname or ""
    if not url.startswith("https://") or not any(host == h or h[0] == "." and host.endswith(h) for h in HOSTS):
        raise ValueError("not a cover's address")
    headers = {"User-Agent": f"{APP_ID}/{__version__} gzip", "Accept-Encoding": "gzip"}     # Google wants it twice
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        data = answer.read(MOST_BYTES + 1)
        if answer.headers.get("Content-Encoding") == "gzip":
            data = zlib.decompressobj(31).decompress(data, MOST_BYTES + 1)
    if len(data) > MOST_BYTES:
        raise ValueError("too large")
    return data


class Found(NamedTuple):
    small: str                   # addresses of a picture
    large: tuple[str, ...]       # the best first; not every video has it


def _in_youtubes(answer: bytes) -> list[Found]:
    """The pictures in it, in order. Reading only their addresses survives changes to the rest of the page."""
    text = answer.decode("utf-8", "replace").replace("\\/", "/").replace("\\u003d", "=")
    found: OrderedDict[str, Found] = OrderedDict()
    for match in re.finditer(f"{GOOGLE.pattern}|{VIDEO.pattern}", text):
        if base := match[1]:
            found.setdefault(base, Found(f"{base}w120-h120-l90-rj", (f"{base}w{WANTED}-h{WANTED}-l90-rj",)))
        else:
            at = f"https://i.ytimg.com/vi/{match[2]}/"
            found.setdefault(at, Found(at + "mqdefault.jpg", tuple(
                f"{at}{name}.jpg" for name in ("maxresdefault", "hq720", "sddefault", "hqdefault"))))
    return list(found.values())


def _youtube_music(words: str, only: str = "") -> list[Found]:
    body = {"context": {"client": {"clientName": "WEB_REMIX", "clientVersion": "1.20261215.01.00"}}, "query": words}
    return _in_youtubes(fetch("https://music.youtube.com/youtubei/v1/search?prettyPrint=false",
                              {**body, "params": only} if only else body))


def _youtube(words: str) -> list[Found]:
    return _in_youtubes(fetch("https://www.youtube.com/youtubei/v1/search?prettyPrint=false", {
        "context": {"client": {"clientName": "WEB", "clientVersion": "2.20261215.01.00"}}, "query": words}))


def _apple(words: str) -> list[Found]:
    answer = json.loads(fetch("https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": words, "media": "music", "entity": "song", "limit": 10})))
    found = OrderedDict()
    for song in answer.get("results", ()):
        address = str(song.get("artworkUrl100") or "")
        if address.endswith("/100x100bb.jpg"):
            base = address.removesuffix("100x100bb.jpg")
            found[base] = Found(address, (f"{base}{WANTED}x{WANTED}bb.jpg",))
    return list(found.values())


def searches(title: str, artist: str) -> list[list[Callable[[], list[Found]]]]:
    """What to ask, in rounds: the next one only if the one before didn't find it."""
    both = f"{title} {artist}".strip()[:200]
    return [[lambda: _youtube_music(both)],
            [lambda: _youtube_music(title), lambda: _youtube_music(both, VIDEOS_ONLY),
             lambda: _youtube_music(title, VIDEOS_ONLY), lambda: _youtube(both), lambda: _apple(both)]]


def _at_once(jobs: Iterable[Callable[[], object]]) -> Iterator[object]:
    """Their results as they come in; an exception counts as one. In daemon threads, so that quitting needn't wait."""
    results: queue.SimpleQueue = queue.SimpleQueue()

    def do(job) -> None:
        try:
            results.put(job())
        except Exception as e:
            results.put(e)
    jobs = list(jobs)
    for job in jobs:
        threading.Thread(target=do, args=(job,), name="cover-download", daemon=True).start()
    for _ in jobs:
        yield results.get()


class Early(threading.Thread):
    """A large picture that is probably the right one, downloaded while that is still being checked."""

    def __init__(self, address: str):
        super().__init__(name="cover-download", daemon=True)
        self.address = address
        self._data: bytes | Exception = b""
        self.start()

    def run(self) -> None:
        try:
            self._data = fetch(self.address)
        except Exception as e:
            self._data = e

    def result(self) -> bytes:
        self.join()
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


def _is_offline(e: Exception) -> bool:
    return isinstance(e, OSError) and not (isinstance(e, urllib.error.HTTPError) and e.code in (400, 404, 410))


class CoverFinder:
    """Looks for originals in the background. ``allowed`` is set by the window, ``get`` is called by the watcher."""

    def __init__(self, kept: Kept | None = None):
        self.allowed = True
        self.resting = False                                         # no cast: nothing may be looked up
        self.kept = kept or Kept()
        self._lock = threading.Lock()
        self._found: OrderedDict[bytes, bytes] = OrderedDict()       # small -> original
        self._missed: OrderedDict[tuple, float] = OrderedDict()      # not found; when to try again (time.monotonic())
        self._failures: OrderedDict[tuple, int] = OrderedDict()      # of the network, in a row
        self._busy: set[tuple] = set()
        self._last: bytes | None = None                              # the song's small cover
        self._latest: tuple | None = None                            # what is wanted now

    def get(self, small: bytes, title: str, artist: str) -> bytes | None:
        """The original; empty: there is none, or the cover is fine; None: it is being looked for."""
        with self._lock:
            if small != self._last:
                self._last = small
                self._look_on_disk(small)
            if small in self._found:
                self._found.move_to_end(small)
                return self._found[small]
            if not self.allowed or self.resting:
                return b""
            wanted = self._latest = (small, title, artist)
            if time.monotonic() < self._missed.get(wanted, 0.0):
                return b""
            if wanted not in self._busy:
                image = read_image(small)
                if image is None or not is_small(image):
                    self._remember(self._missed, wanted, float("inf"))
                    return b""
                self._busy.add(wanted)
                threading.Thread(target=self._look, args=(wanted, image), name="covers", daemon=True).start()
        return None

    def prepare(self) -> None:
        """Casting starts."""
        threading.Thread(target=self.kept.tidy, name="covers-tidy", daemon=True).start()

    def rest(self) -> None:
        """Casting is over."""
        with self._lock:
            self.resting = True
            self._last = self._latest = None

    def _is_over(self, wanted: tuple) -> bool:
        """Another song, switched off, or no longer casting: its title must not be sent any more."""
        return self._latest != wanted or not self.allowed or self.resting

    def _look_on_disk(self, small: bytes) -> None:
        self.kept.played(small)
        if small not in self._found and (original := self.kept.get(small)):
            self._remember(self._found, small, original)

    @staticmethod
    def _remember(where: OrderedDict, key, value) -> None:
        where[key] = value
        where.move_to_end(key)
        while len(where) > 16:
            where.popitem(last=False)

    def _look(self, wanted: tuple, image: QImage) -> None:
        small, title, artist = wanted
        original, again = b"", float("inf")
        began = time.monotonic()
        try:
            original, offline = self._search(wanted, image)
            took = time.monotonic() - began
            if original:
                log.info("Found the original of a cover of %d x %d in %.1f s", image.width(), image.height(), took)
                self.kept.put(small, original)
            elif self._is_over(wanted):
                again = 0.0                                          # look when it comes back
            else:
                log.info("No original for a cover of %d x %d after %.1f s%s", image.width(), image.height(), took,
                         ": network trouble" if offline else "")
                if offline:
                    failures = self._failures.get(wanted, 0)
                    self._remember(self._failures, wanted, failures + 1)
                    again = time.monotonic() + RETRY_AFTER * 2 ** min(failures, 10)
        except Exception as e:                                       # its text may contain the title
            log.warning("Looking for a cover failed: %s", type(e).__name__)
        finally:
            with self._lock:
                self._busy.discard(wanted)
                if original:
                    self._remember(self._found, small, original)
                else:
                    self._remember(self._missed, wanted, again)

    def _search(self, wanted: tuple, image: QImage) -> tuple[bytes, bool]:
        """(the original or empty, whether network trouble may be why)"""
        offline = False
        early: Early | None = None
        seen: set[str] = set()
        for together in searches(*wanted[1:]):
            if self._is_over(wanted):
                break
            best: tuple[float, Found] | None = None
            for found in _at_once(together):
                if isinstance(found, Exception):
                    offline |= _is_offline(found)
                    continue
                new = [f for f in found[:MOST_CANDIDATES] if f.small not in seen]
                seen.update(f.small for f in new)
                if new and early is None:
                    early = Early(new[0].large[0])
                for result in self._compared(image, new):
                    if self._is_over(wanted):
                        return b"", offline
                    if isinstance(result, Exception):
                        offline |= _is_offline(result)
                        continue
                    like, candidate = result
                    if like >= SAME and (best is None or like > best[0]):
                        best = like, candidate
                    if like >= SURE:
                        break
                if best and best[0] >= SURE:
                    break
            if best:
                original, failed = self._large(image, best[1], early)
                offline |= failed
                if original:
                    return original, offline
        return b"", offline

    @staticmethod
    def _compared(image: QImage, candidates: list[Found]) -> Iterator[tuple[float, Found] | Exception]:
        def compare(candidate: Found) -> tuple[float, Found]:
            other = read_image(fetch(candidate.small))
            return (likeness(image, other) if other is not None else 0.0), candidate
        return _at_once(lambda c=c: compare(c) for c in candidates)

    @staticmethod
    def _large(image: QImage, found: Found, early: Early | None) -> tuple[bytes, bool]:
        """(the picture or empty, whether network trouble may be why)"""
        offline = False
        for address in found.large:
            try:
                data = early.result() if early and early.address == address else fetch(address)
            except (OSError, ValueError) as e:
                offline |= _is_offline(e)
                continue
            large = read_image(data)
            if large is None:
                continue
            whole = _without_bars(large) if VIDEO.match(address) else large    # YouTube's smaller sizes have bars
            if (min(whole.width(), whole.height()) > min(image.width(), image.height()) * 1.3
                    and likeness(image, whole) >= SAME):
                return (data if whole.size() == large.size() else _file(whole)), offline
        return b"", offline
