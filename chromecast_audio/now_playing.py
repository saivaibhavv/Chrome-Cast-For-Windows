"""What this PC is playing, as Windows knows it: title, artist, cover, position (the same information as in the
volume flyout). Any app that reports it works: music players, browsers, podcasts.

Titles are private: never write them to the log.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, replace

from .covers import CoverFinder

log = logging.getLogger(__name__)

POLL_EVERY, POLL_FAST = 0.5, 0.1
CALL_TIMEOUT = 3.0               # a player that hangs must not hang us
COVER_SETTLES = 10.0             # apps often send a new song's title first and its cover a moment later
COVER_WAIT = 1.5                 # ...so a new song without a cover waits this long before it is shown
MAX_COVER = 20_000_000           # bytes
MAX_LENGTH = 24 * 3600.0         # anything longer is a live stream with a made-up end
STALE_AFTER = 30.0               # a song seen this long ago says nothing about now
PLAYING, PAUSED = 4, 5           # GlobalSystemMediaTransportControlsSessionPlaybackStatus


@dataclass(frozen=True)
class Song:
    title: str
    artist: str = ""
    album: str = ""
    cover: bytes = b""           # an image file; empty if the app gives none
    sharp: bool = False          # the cover is the original found for the small one
    playing: bool = True
    position: float = 0.0        # seconds into the song at ``anchor`` (time.perf_counter())
    anchor: float = 0.0
    rate: float = 1.0
    length: float = 0.0          # seconds; 0 = unknown

    @property
    def name(self) -> tuple:
        return self.title, self.artist, self.album

    @property
    def look(self) -> tuple:
        """What the still part of the picture depends on."""
        return self.title, self.artist, self.album, self.cover, bool(self.length)

    def position_at(self, now: float) -> float:
        at = self.position + (max(0.0, now - self.anchor) * self.rate if self.playing else 0.0)
        return min(max(at, 0.0), self.length)


def tidy(text: str | None) -> str:
    return " ".join((text or "").split())[:300]


def tidy_artist(text: str | None) -> str:
    return re.sub(r" - Topic$", "", tidy(text))      # YouTube's name for an artist's automatic channel


class Progress:
    """Where in the song we are. Apps report the position now and then, with the time it was right."""

    def __init__(self):
        self._reported: tuple | None = None
        self.position, self.anchor, self.rate, self.playing = 0.0, 0.0, 1.0, False

    def update(self, position: float, stamp: float, playing: bool, rate: float, now: float, wall: float) -> None:
        """``stamp``: when the app reported it (epoch seconds); ``now``: perf_counter; ``wall``: epoch seconds."""
        rate = rate if rate > 0 else 1.0
        if (position, stamp) != self._reported:
            self._reported = (position, stamp)
            age = wall - stamp
            if not (playing and 0 <= age <= MAX_LENGTH):         # paused, or the app gives no usable time
                age = 0.0
            self.position = position + age * rate
        elif (playing, rate) != (self.playing, self.rate):       # paused or resumed without a new report
            self.position += max(0.0, now - self.anchor) * self.rate if self.playing else 0.0
        else:
            return
        self.anchor, self.playing, self.rate = now, playing, rate


def choose(states: list[tuple[str, int]], current: str | None, shown: str | None) -> int | None:
    """Which of the players (id, status) to show: one that plays, Windows' own choice first; else the one shown
    before, if it is only paused. A tab paused long before casting started is not what's playing."""
    playing = [i for i, (_app, status) in enumerate(states) if status == PLAYING]
    for wanted in (current, shown):
        for i in playing:
            if states[i][0] == wanted:
                return i
    if playing:
        return playing[0]
    return next((i for i, (app, status) in enumerate(states) if app == shown and status == PAUSED), None)


class MediaWatcher:
    """Follows the player in a thread of its own; ``song`` is the latest, or None if nothing is reported."""

    def __init__(self):
        self.song: Song | None = None
        self.finder = CoverFinder()
        self._stop: threading.Event | None = None
        self._stopped_at = 0.0
        self._reset()

    def _reset(self) -> None:
        self.song = None
        self._shown: str | None = None                       # the player shown
        self._key: tuple | None = None                       # its song
        self._since = 0.0
        self._cover = b""                                    # as the player gives it
        self._waiting = False                                # for the original
        self._progress = Progress()

    def prepare(self) -> None:
        self.finder.prepare()

    def start(self) -> None:
        if self._stop is not None:
            return
        if time.monotonic() - self._stopped_at > STALE_AFTER:
            self._reset()
        self._stop = threading.Event()
        self.finder.resting = False
        threading.Thread(target=self._run, args=(self._stop,), name="now-playing", daemon=True).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()                                 # not joined: a call into Windows may take a while
            self._stop = None
            self.finder.rest()
            self._stopped_at = time.monotonic()

    def _run(self, stop: threading.Event) -> None:
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
            from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

            init_apartment(ApartmentType.MULTI_THREADED)
        except Exception as e:                               # an older Python or Windows: the picture shows no song
            log.info("Windows' media information is unavailable: %s", e)
            return
        manager = None
        failing = False
        try:
            while not stop.is_set():
                try:
                    if manager is None:
                        manager = finish(Manager.request_async())
                    self._poll(manager, stop)
                    failing = False
                except Exception as e:                       # players come and go at any moment
                    if not failing:
                        log.info("Reading what's playing failed: %s", type(e).__name__)
                    failing, manager = True, None
                stop.wait(POLL_FAST if self._waiting else POLL_EVERY)
        finally:
            del manager
            uninit_apartment()

    def _poll(self, manager, stop: threading.Event) -> None:
        sessions = list(manager.get_sessions())
        infos = [s.get_playback_info() for s in sessions]
        states = [(s.source_app_user_model_id, int(i.playback_status) if i else 0)
                  for s, i in zip(sessions, infos, strict=True)]
        current = manager.get_current_session()
        self._waiting = False
        i = choose(states, current.source_app_user_model_id if current else None, self._shown)
        if i is None:
            song = None
            self._shown = self._key = None
        else:
            song = self._read(sessions[i], infos[i], *states[i])
        if not stop.is_set():                                # a newer thread may have taken over meanwhile
            self.song = song

    def _read(self, session, info, app: str, status: int) -> Song | None:
        properties = finish(session.try_get_media_properties_async())
        title = tidy(properties.title)
        artist = tidy_artist(properties.artist) or tidy(properties.album_artist)
        now = time.perf_counter()
        key = (app, title, artist, tidy(properties.album_title))
        if key != self._key:
            self._key, self._shown, self._since, self._cover = key, app, now, b""
            self._progress = Progress()
        if not title:
            return None
        if now - self._since < COVER_SETTLES:
            self._cover = read_cover(properties.thumbnail) or self._cover
        sharp = self.finder.get(self._cover, title, artist) if self._cover else b""
        self._waiting = sharp is None
        now = time.perf_counter()                            # that may have taken a moment
        times = session.get_timeline_properties()
        length = (times.end_time - times.start_time).total_seconds()
        try:
            stamp = times.last_updated_time.timestamp()
        except (OSError, OverflowError, ValueError):         # never set: a date in 1601
            stamp = 0.0
        self._progress.update((times.position - times.start_time).total_seconds(), stamp, status == PLAYING,
                              info.playback_rate or 1.0, now, time.time())
        p = self._progress
        song = Song(*key[1:], cover=sharp or self._cover, sharp=bool(sharp), playing=status == PLAYING,
                    position=p.position, anchor=p.anchor, rate=p.rate, length=length if 0 < length <= MAX_LENGTH else 0.0)
        last = self.song
        if not self._cover and last is not None and now - self._since < COVER_WAIT:
            return replace(last, playing=False, position=last.position_at(now))    # stays until the new cover is here
        return song


def finish(operation):
    """The result of a Windows call that runs in the background; raises if it takes too long."""
    if int(operation.wait(CALL_TIMEOUT)) != 1:               # AsyncStatus.COMPLETED
        operation.cancel()
        raise TimeoutError("Windows didn't answer")
    return operation.get_results()


def read_cover(reference) -> bytes:
    if reference is None:
        return b""
    try:
        from winrt.windows.storage.streams import Buffer, InputStreamOptions

        stream = finish(reference.open_read_async())
        try:
            if not 0 < stream.size <= MAX_COVER:
                return b""
            data = finish(stream.read_async(Buffer(stream.size), stream.size, InputStreamOptions.READ_AHEAD))
            return bytes(data)
        finally:
            stream.close()
    except Exception as e:
        log.debug("Reading the cover failed: %s", type(e).__name__)
        return b""
