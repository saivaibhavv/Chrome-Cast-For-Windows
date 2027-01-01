"""What's playing: which player is followed, where the song is, and the picture drawn of it."""

import dataclasses
import os
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from chromecast_audio import now_playing as np_module
from chromecast_audio.now_playing import PAUSED, PLAYING, MediaWatcher, Progress, Song, choose, tidy, tidy_artist

pytest.importorskip("PySide6.QtGui")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from chromecast_audio.covers import read_image  # noqa: E402
from chromecast_audio.ui import now_playing_card as card_module  # noqa: E402
from chromecast_audio.ui import theme  # noqa: E402
from chromecast_audio.ui.now_playing_card import LOOKS, NowPlayingCard, Sound, clock, compose, fitted, wrap  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def app():
    app = QApplication.instance() or QApplication([])       # the same kind as the window tests: there can be only one
    theme.load_fonts()
    return app


def cover(color="#c03060", width=300, height=300) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


# ------------------------------------------------------------------------------------- which player
def test_the_player_that_plays_is_shown_and_windows_choice_comes_first():
    assert choose([("a", PAUSED), ("b", PLAYING)], "a", None) == 1
    assert choose([("a", PLAYING), ("b", PLAYING)], "b", "a") == 1
    assert choose([("a", PLAYING), ("b", PLAYING)], None, "b") == 1


def test_a_paused_player_stays_only_if_it_was_the_one_shown():
    assert choose([("a", PAUSED)], "a", "a") == 0
    assert choose([("a", PAUSED)], "a", None) is None, "a tab paused long before casting isn't what's playing"
    assert choose([], None, "a") is None


def test_text_is_tidied():
    assert tidy("  A\n title\t here ") == "A title here" and tidy(None) == ""
    assert tidy_artist("Someone - Topic") == "Someone"


# ------------------------------------------------------------------------------------- position
def test_position_runs_on_from_the_last_report():
    p = Progress()
    p.update(60, 1000, True, 1.0, now=50, wall=1010)             # reported 10 s ago
    song = Song("t", position=p.position, anchor=p.anchor, length=200)
    assert song.position_at(50) == 70 and song.position_at(55) == 75
    assert song.position_at(5000) == 200, "never past the end"


def test_position_stands_still_while_paused_without_a_new_report():
    p = Progress()
    p.update(60, 1000, True, 1.0, now=50, wall=1000)
    p.update(60, 1000, False, 1.0, now=55, wall=1005)
    p.update(60, 1000, False, 1.0, now=80, wall=1030)
    assert p.position == 65
    p.update(60, 1000, True, 1.0, now=90, wall=1040)
    assert Song("t", position=p.position, anchor=p.anchor, length=200).position_at(91) == 66


def test_position_without_a_usable_report_time_or_with_a_wrong_clock():
    for stamp in (0.0, 5000.0):                                  # never set, and in the future
        p = Progress()
        p.update(30, stamp, True, 1.0, now=10, wall=1_000_000.0 if not stamp else 1000.0)
        assert p.position == 30


# ------------------------------------------------------------------------------------- reading Windows
class FakeSession:
    source_app_user_model_id = "player"

    def __init__(self, title="Song", status=PLAYING, thumbnail=b"cover"):
        self.title, self.status, self.thumbnail = title, status, thumbnail

    def get_playback_info(self):
        return types.SimpleNamespace(playback_status=self.status, playback_rate=None)

    def try_get_media_properties_async(self):
        return types.SimpleNamespace(title=self.title, artist="Artist", album_artist="", album_title="Album",
                                     thumbnail=self.thumbnail)

    def get_timeline_properties(self):
        return types.SimpleNamespace(start_time=timedelta(0), end_time=timedelta(seconds=200),
                                     position=timedelta(seconds=20),
                                     last_updated_time=datetime(1601, 1, 1, tzinfo=timezone.utc))


@pytest.fixture
def poll(monkeypatch):
    monkeypatch.setattr(np_module, "finish", lambda op: op)
    monkeypatch.setattr(np_module, "read_cover", lambda ref: ref or b"")
    watcher = MediaWatcher()
    watcher.finder = FakeFinder()

    def run(*sessions):
        manager = types.SimpleNamespace(get_sessions=lambda: sessions,
                                        get_current_session=lambda: sessions[0] if sessions else None)
        watcher._poll(manager, threading.Event())
        return watcher.song

    run.watcher = watcher
    return run


def test_a_song_is_read_whole(poll):
    song = poll(FakeSession())
    assert (song.title, song.artist, song.album, song.cover, song.length) == ("Song", "Artist", "Album", b"cover", 200)
    assert 20 <= song.position_at(time.perf_counter()) < 21
    assert poll() is None


def test_the_next_song_waits_a_moment_for_its_cover(poll, monkeypatch):
    poll(FakeSession("One"))
    assert poll(FakeSession("Two", thumbnail=None)).title == "One"
    song = poll(FakeSession("Two", thumbnail=b"two"))
    assert (song.title, song.cover) == ("Two", b"two")
    poll(FakeSession("Three", thumbnail=None))
    monkeypatch.setattr(np_module, "COVER_WAIT", 0.0)
    song = poll(FakeSession("Three", thumbnail=None))
    assert (song.title, song.cover) == ("Three", b""), "an app without covers is shown as well"


class FakeFinder:
    def __init__(self):
        self.result = b""

    def get(self, small, title, artist):
        assert (title, artist) == ("Song", "Artist") or self.result == b""
        return self.result


def test_the_players_cover_is_shown_until_the_original_is_found(poll):
    poll.watcher.finder.result = None
    song = poll(FakeSession())
    assert (song.cover, song.sharp, poll.watcher._waiting) == (b"cover", False, True)
    poll.watcher.finder.result = b"original"
    song = poll(FakeSession())
    assert (song.cover, song.sharp, poll.watcher._waiting) == (b"original", True, False)


def test_titles_never_reach_the_log(poll, caplog):
    caplog.set_level("DEBUG")
    poll(FakeSession("Very private title"))
    assert "private" not in caplog.text


# ------------------------------------------------------------------------------------- the picture
class FakeWatcher:
    def __init__(self, song=None):
        self.song = song
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


def card_for(song=None, style="poster"):
    return NowPlayingCard(style, FakeWatcher(song))


def tone(at, hz=440.0, level=0.3, rate=48000, seconds=0.01):
    t = at + np.arange(round(rate * seconds)) / rate
    return np.repeat((np.sin(2 * np.pi * hz * t) * level * 32767).astype(np.int16), 2)


def play(card, start, seconds, level=0.3, hz=440.0):
    """What the engine's audio thread does, 10 ms at a time."""
    for i in range(round(seconds * 100)):
        card.hear(start + i / 100, tone(start + i / 100, hz, level), level * 0.7, 48000)


@pytest.mark.parametrize(("style", "spot"), [("poster", (300, 1100)), ("flow", (280, 270)), ("pulse", (277, 640))])
def test_each_look_shows_the_cover_and_its_colours(style, spot):
    red = card_for(Song("Song", "Artist", cover=cover("#c03060")), style).picture(1280, 720, 100.0).copy()
    blue = card_for(Song("Song", "Artist", cover=cover("#3060c0")), style).picture(1280, 720, 100.0)
    assert red.shape == (720, 1280, 4)
    assert abs(red[spot][:3].astype(int) - [0x60, 0x30, 0xC0]).max() < 9                 # B, G, R in the cover
    assert red[15, 500, 2] > red[15, 500, 0] and blue[15, 500, 0] > blue[15, 500, 2]     # and in the background


@pytest.mark.parametrize("style", list(LOOKS))
@pytest.mark.parametrize("color", ["#ffffff", "#ffff00", "#00ffff"])
def test_white_text_stays_readable_on_a_bright_cover(style, color):
    look = compose(Song("Song", cover=cover(color)), style, 640, 360)
    b, g, r = (float((look.fluid.at(40.0, 1.0) * look.shade)[..., i].max()) / 255 for i in range(3))
    light = sum(k * (c / 12.92 if c <= 0.04 else ((c + 0.055) / 1.055) ** 2.4)
                for k, c in ((0.2126, r), (0.7152, g), (0.0722, b)))
    assert 1.05 / (light + 0.05) > 4.5


def test_a_white_cover_does_not_light_up_the_room():
    assert card_for(Song("Song", cover=cover("#ffffff"))).picture(640, 360, 100.0)[..., :3].max(2)[:200, 500:].max() < 170


@pytest.mark.parametrize("style", [*LOOKS, "unknown"])
@pytest.mark.parametrize("song", [
    None,
    Song("No cover"),
    Song("Damaged cover", cover=b"not a picture"),
    Song("A very long title " * 15, "An artist " * 30, "An album " * 30, cover=cover(width=480, height=270), length=100),
    Song("\u092c\u093f\u0928\u093e \u0928\u093e\u092e \u591c \U0001f3b5", "\u0623\u063a\u0646\u064a\u0629", cover=cover(width=20, height=900)),
])
def test_any_song_can_be_drawn(song, style):
    card = card_for(song, style)
    for size in ((1280, 720), (854, 480)):
        assert card.picture(*size, 100.0).shape == (size[1], size[0], 4)


def test_long_titles_get_smaller_and_then_are_cut():
    font = card_module._font(72, card_module.Bold)
    lines = wrap("One two three four five six seven eight nine ten eleven twelve \U0001f3b5 thirteen", font, 500, 2)
    assert len(lines) == 2 and lines[0].startswith("One two") and lines[1].endswith("…")
    assert wrap("Short", font, 500, 2) == ["Short"]
    sizes = ((176, 1), (90, 2))
    assert fitted("Short", sizes, 880) == (["Short"], 176)
    assert fitted("Several words that take two lines", sizes, 880)[1] == 90
    assert fitted("Donaudampfschifffahrtsgesellschaft", ((176, 2), (40, 1)), 880)[1] == 40, "no word is broken in two"


def test_emoji_are_drawn_in_their_place():
    image = QImage(600, 120, QImage.Format.Format_RGB32)
    ends = []
    for text in ("Song", "Song \U0001f3b5", "Song \U0001f3b5 x"):
        image.fill(Qt.GlobalColor.black)
        p = card_module.QPainter(image)
        card_module._write(p, 20, 90, text, 72, card_module.Bold, 255)
        p.end()
        lit = np.flatnonzero(card_module._pixels(image)[..., :3].any((0, 2)))
        ends.append(int(lit.max()))
        assert 15 <= lit.min() < 35
    assert ends[0] < ends[1] < ends[2] < 599


def settle(card, now, seconds=5.0):
    """Let the card draw the next picture's still parts and show it."""
    card.picture(640, 360, now)
    if card._making is not None:
        card._making.join(20)
    card.picture(640, 360, now)
    return card.picture(640, 360, now + seconds)


def test_a_new_song_or_look_fades_in():
    watcher = FakeWatcher(Song("One", cover=cover("#c03060")))
    card = NowPlayingCard("poster", watcher)
    card.picture(640, 360, 100.0)
    assert not card._next
    watcher.song = Song("Two", cover=cover("#3060c0"))
    early = settle(card, 100.1, 0.05)[150, 560].copy()
    assert early[2] > early[0] and card._next                                  # still the red cover
    late = card.picture(640, 360, 104.0)[150, 560]
    assert late[0] > late[2] and not card._next
    card.style = "pulse"
    settle(card, 105.0)
    assert isinstance(card._shown.look, LOOKS["pulse"])


def test_a_song_skipped_while_its_picture_is_made_never_appears():
    watcher = FakeWatcher(Song("One", cover=cover()))
    card = NowPlayingCard("flow", watcher)
    card.picture(640, 360, 100.0)
    for title in ("Two", "Three"):
        watcher.song = Song(title, cover=cover())
        card.picture(640, 360, 100.1)
    settle(card, 100.2)
    settle(card, 110.0)
    assert card._shown.look.words.title == "Three"


def test_the_original_cover_appears_through_a_blur():
    lines = QImage(120, 120, QImage.Format.Format_RGB32)
    lines.fill(Qt.GlobalColor.black)
    p = card_module.QPainter(lines)
    for x in range(0, 120, 12):
        p.fillRect(x, 0, 6, 120, Qt.GlobalColor.gray)
    p.end()

    def file(image):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        return bytes(buffer.data())
    small = Song("Song", cover=file(lines), position=50, anchor=100.0, length=100)
    watcher = FakeWatcher(small)
    card = NowPlayingCard("poster", watcher)

    def contrast(picture):
        return float(picture[100:200, 480:630, 1].astype(float).std())
    before = contrast(card.picture(640, 360, 100.0))
    watcher.song = dataclasses.replace(small, cover=file(lines.scaled(480, 480)), sharp=True)
    settle(card, 100.0, 0.0)
    assert [s.same for s in card._next] == [True, True]
    white = (card.picture(640, 360, 100.0)[180:280, 40:200, :3] > 250).all(2)            # the title
    assert white.sum() > 500
    blurred = card.picture(640, 360, 100.0 + card_module.SOFTEN)
    assert contrast(blurred) < before * 0.5
    for share in (0.3, 0.5, 0.7):
        between = card.picture(640, 360, 100.0 + card_module.SOFTEN + card_module.CLEAR_UP * share)
        assert between[180:280, 40:200][white].min() > 245, "the words don't flicker"
    after = card.picture(640, 360, 100.0 + card_module.SOFTEN + card_module.CLEAR_UP + 0.01)
    assert contrast(after) > before * 0.95 and not card._next


def test_the_position_appears_with_the_songs_length():
    """Some players report the length a moment after the title."""
    watcher = FakeWatcher(Song("One", cover=cover()))
    card = NowPlayingCard("flow", watcher)
    card.picture(640, 360, 100.0)
    watcher.song = Song("One", cover=cover(), position=50, anchor=100.0, length=100)
    settle(card, 100.1)
    assert card._shown.look.words.timed


def test_low_and_high_notes_move_their_own_bands():
    for hz, low, high in ((80, 0, 16), (6000, 45, 64)):
        card = card_for()
        play(card, 99.0, 1.0, hz=hz)
        for i in range(10):
            card.sound.listen(99.7 + i / 33)
        assert low <= int(card.sound.heights.argmax()) < high
        assert card.sound.heights.max() > 0.9


def test_the_shapes_fall_when_the_sound_stops():
    card = card_for()
    play(card, 99.0, 1.0)
    card.sound.listen(100.0)
    card.sound.listen(100.03)
    assert card.sound.heights.max() > 0.5
    play(card, 100.0, 2.0, level=0.0)
    for i in range(60):
        card.sound.listen(100.1 + i / 33)
    assert card.sound.heights.max() == 0 and card.sound.beat < 0.01


def test_a_capture_that_stops_delivering_counts_as_silence():
    card = card_for()
    play(card, 99.0, 1.0)
    assert card.sound._spectrum(100.0) is not None and card.sound._spectrum(101.0) is None


def test_quiet_music_fills_the_height_but_noise_does_not():
    quiet, noise = Sound(), Sound()
    for i in range(1500):
        at = i / 100
        quiet.hear(at, tone(at, level=0.9 if i < 10 else 0.02), 0.014, 48000)
        noise.hear(at, tone(at, level=0.0005), 0.0003, 48000)
        if i % 4 == 0:
            quiet.listen(at)
            noise.listen(at)
    assert quiet.heights.max() > 0.8 and noise.heights.max() == 0


def test_other_sample_rates_are_understood():
    sound = Sound()
    for i in range(100):
        sound.hear(i / 100, tone(i / 100, 1000, rate=44100), 0.2, 44100)
    sound.hear(1.0, tone(1.0, 1000, rate=48000), 0.2, 48000)                   # the device was switched
    assert sound._spectrum(1.0) is not None


def test_a_paused_song_gives_way_to_other_sound_only():
    song = Song("Paused", playing=False, anchor=100.0)
    card = card_for(song)
    play(card, 95.0, 5)
    play(card, 100.0, 10, 0.0)
    assert card._song(110.0) is song, "it stays while nothing else is heard"
    play(card, 110.0, 1)
    assert card._song(111.0) is song, "a short sound (a notification) doesn't replace it"
    play(card, 111.0, 6)
    assert card._song(117.0) is None


def test_a_long_silence_dims_the_picture_until_there_is_sound():
    card = card_for()
    play(card, 0.0, 0.01, 0.0)
    bright = card.picture(640, 360, 10.0)[..., :3].mean()
    assert card.moving
    dim = card.picture(640, 360, card_module.DIM_AFTER + 60)[..., :3].copy()
    assert dim.mean() < bright * 0.4 and not card.moving
    assert np.array_equal(dim, card.picture(640, 360, card_module.DIM_AFTER + 61)[..., :3]), "nothing moves any more"
    play(card, card_module.DIM_AFTER + 61, 0.02)
    assert card.picture(640, 360, card_module.DIM_AFTER + 61.03)[..., :3].mean() > bright * 0.8 and card.moving


def test_times():
    assert [clock(s) for s in (0, 65.9, 3600, 3725)] == ["0:00", "1:05", "1:00:00", "1:02:05"]


def test_it_is_drawn_from_another_thread():
    card = card_for(Song("Song", "Artist", cover=cover(), length=100))
    got = []
    thread = threading.Thread(target=lambda: got.append(card.picture(1280, 720).any()))
    thread.start()
    thread.join(20)
    assert got == [True]


def test_a_transparent_cover_gets_a_dark_back():
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    assert read_image(bytes(buffer.data())).pixelColor(5, 5) == QColor(24, 24, 28)


def test_the_cover_for_songs_without_one_is_there():
    assert card_module.app_cover().width() > 500
