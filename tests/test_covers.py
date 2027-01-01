"""Finding the original of a small cover, and keeping it. Nothing here goes online: the web is a table of answers."""

import json
import os
import threading
import time
import urllib.error

import pytest

pytest.importorskip("PySide6.QtGui")

from PySide6.QtCore import QBuffer, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402

from chromecast_audio import covers  # noqa: E402
from chromecast_audio.covers import DAY, SAME, CoverFinder, Kept, likeness, read_image  # noqa: E402


def art(seed: int, size: int = 1000) -> QImage:
    """Three discs whose places and colours depend on ``seed``."""
    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(QColor.fromHsv(seed * 67 % 360, 200, 90))
    p = QPainter(image)
    for i in range(3):
        p.setBrush(QColor.fromHsv((seed * 101 + i * 80) % 360, 220, 250))
        at = [(seed * 37 + i * 53) % 60 / 100 * size, (seed * 59 + i * 31) % 60 / 100 * size]
        p.drawEllipse(int(at[0]), int(at[1]), int(size * 0.4), int(size * 0.4))
    p.end()
    return image


def data(image: QImage, size: int | None = None, kind: str = "PNG") -> bytes:
    if size:
        image = image.scaled(size, size, mode=Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, kind)
    return bytes(buffer.data())


def wait_for(check, seconds=15.0):
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        time.sleep(0.01)
    return check()


def google(seed: int) -> str:
    return f"https://lh3.googleusercontent.com/cover-number-{seed:08}="


class Web:
    """What the searches and picture servers answer. ``songs``: the covers found at YouTube Music, by words."""

    def __init__(self):
        self.songs: dict[str, list[int]] = {}
        self.apple: list[int] = []
        self.down = False
        self.hold = threading.Event()
        self.hold.set()
        self.asked: list[str] = []

    def fetch(self, address: str, body: dict | None = None) -> bytes:
        self.asked.append(address)
        self.hold.wait(10)
        if self.down:
            raise urllib.error.URLError("no network")
        if "youtubei" in address:
            seeds = self.songs.get(body["query"], []) if "music" in address else []
            return json.dumps({"any": [{"layout": {"url": f"{google(s)}w60-h60-l90-rj"}} for s in seeds]}).encode()
        if "itunes" in address:
            return json.dumps({"results": [{"artworkUrl100": f"https://is1.mzstatic.com/{s}/100x100bb.jpg"}
                                           for s in self.apple]}).encode()
        size = 1080 if "1080" in address else 120
        seed = int(address.split("/")[3]) if "mzstatic" in address else int(address.split("number-")[1][:8])
        return data(art(seed), size, "JPG")


@pytest.fixture
def web(monkeypatch):
    web = Web()
    monkeypatch.setattr(covers, "fetch", web.fetch)
    return web


@pytest.fixture
def finder(tmp_path):
    return CoverFinder(Kept(str(tmp_path / "covers")))


def look(finder, small, title="Song", artist="Artist"):
    wait_for(lambda: finder.get(small, title, artist) is not None)
    return finder.get(small, title, artist)


def small(seed: int) -> bytes:
    return data(art(seed), 120, "JPG")


# --------------------------------------------------------------------------------------- comparing
def test_the_same_picture_is_recognised_whatever_its_size():
    whole = art(1)
    for other in (small(1), data(whole, 60, "JPG"), data(whole, 300)):
        assert likeness(read_image(other), whole) > SAME
    assert max(likeness(read_image(small(i)), art(j)) for i in range(8) for j in range(8) if i != j) < SAME - 0.05


def test_a_video_is_recognised_by_its_middle_and_without_bars():
    video = art(3, 1280).copy(0, 280, 1280, 720)
    square = video.copy(280, 0, 720, 720).scaled(120, 120, mode=Qt.TransformationMode.SmoothTransformation)
    assert likeness(square, video) > SAME
    framed = QImage(480, 360, QImage.Format.Format_RGB32)
    framed.fill(Qt.GlobalColor.black)
    p = QPainter(framed)
    p.drawImage(0, 45, video.scaled(480, 270, mode=Qt.TransformationMode.SmoothTransformation))
    p.end()
    assert likeness(framed, video) > SAME


def test_a_plain_cover_proves_nothing():
    plain = QImage(120, 120, QImage.Format.Format_RGB32)
    for colour in ("white", "black", "red"):
        plain.fill(QColor(colour))
        assert likeness(plain, plain) == 0


# --------------------------------------------------------------------------------------- searching
def test_the_original_is_found_among_other_covers(web, finder):
    web.songs["Song Artist"] = [2, 3, 1, 4]
    original = look(finder, small(1))
    assert read_image(original).width() == 1080 and likeness(read_image(original), art(1)) > SAME
    assert sum("youtubei" in a for a in web.asked) == 1, "found: no need to ask further"


def test_other_searches_follow_if_the_first_finds_only_other_covers(web, finder):
    web.songs = {"Song Artist": [2, 3], "Song": [4, 1]}
    assert look(finder, small(1))
    web.apple = [6, 5]
    assert "mzstatic" not in "".join(web.asked) and look(finder, small(5))


def test_an_old_video_has_only_a_small_picture_with_bars(monkeypatch, finder):
    video = art(3, 1280).copy(0, 280, 1280, 720)
    framed = QImage(480, 360, QImage.Format.Format_RGB32)
    framed.fill(Qt.GlobalColor.black)
    p = QPainter(framed)
    p.drawImage(0, 45, video.scaled(480, 270, mode=Qt.TransformationMode.SmoothTransformation))
    p.end()

    def fetch(address, body=None):
        if "youtubei" in address:
            return b'"https://i.ytimg.com/vi/abcdefghijk/hq720.jpg"'
        if "mqdefault" in address:
            return data(video.scaled(320, 180, mode=Qt.TransformationMode.SmoothTransformation))
        if "hqdefault" in address:
            return data(framed, kind="JPG")
        raise urllib.error.HTTPError(address, 404, "Not Found", None, None)
    monkeypatch.setattr(covers, "fetch", fetch)
    found = read_image(look(finder, data(video.copy(280, 0, 720, 720), 120)))
    assert found.width() == 480 and abs(found.height() - 270) <= 4, "without the bars"


def test_a_black_frame_that_belongs_to_the_cover_stays(monkeypatch, web, finder):
    framed = QImage(1000, 1000, QImage.Format.Format_RGB32)
    framed.fill(Qt.GlobalColor.black)
    p = QPainter(framed)
    p.drawImage(100, 100, art(1, 800))
    p.end()
    monkeypatch.setattr(covers, "fetch", lambda address, body=None: web.fetch(address, body) if "youtubei" in address
                        else data(framed, 1080 if "1080" in address else 120))
    web.songs["Song Artist"] = [1]
    assert read_image(look(finder, data(framed, 120))).width() == 1080


def test_never_a_wrong_cover(web, finder, caplog):
    caplog.set_level("INFO")
    web.songs, web.apple = {"Song Artist": [2, 3], "Song": [4]}, [5]
    cover = small(1)
    assert look(finder, cover) == b"" and finder.kept._files() == []
    asked = len(web.asked)
    assert finder.get(cover, "Song", "Artist") == b"" and len(web.asked) == asked, "asked once per song"
    assert "Song" not in caplog.text and "Artist" not in caplog.text


@pytest.mark.parametrize("cover", [data(art(1), 600), b"", b"no picture", data(art(1), 20)])
def test_nothing_is_asked_about_other_covers(web, finder, cover):
    assert finder.get(cover, "Song", "Artist") == b"" and web.asked == []


def test_nothing_is_asked_if_not_allowed_but_kept_covers_are_used(web, finder):
    finder.allowed = False
    finder.kept.put(small(2), data(art(2)))
    assert finder.get(small(1), "Song", "Artist") == b"" and web.asked == []
    assert finder.get(small(2), "Song", "Artist") and web.asked == []


def test_without_a_network_it_is_tried_again(web, finder, monkeypatch):
    web.down, web.songs["Song Artist"] = True, [1]
    assert look(finder, small(1)) == b""
    web.down = False
    assert finder.get(small(1), "Song", "Artist") == b"", "not at once"
    monkeypatch.setattr(covers.time, "monotonic", lambda real=time.monotonic: real() + covers.RETRY_AFTER)
    assert look(finder, small(1))


def test_a_picture_that_could_not_be_downloaded_is_tried_again(web, finder, monkeypatch):
    web.songs["Song Artist"] = [1]

    def no_pictures(address, body=None):
        if "youtubei" in address or "itunes" in address:
            return web.fetch(address, body)
        raise urllib.error.URLError("no network")
    monkeypatch.setattr(covers, "fetch", no_pictures)
    assert look(finder, small(1)) == b""
    monkeypatch.setattr(covers, "fetch", web.fetch)
    monkeypatch.setattr(covers.time, "monotonic", lambda real=time.monotonic: real() + covers.RETRY_AFTER)
    assert look(finder, small(1))


def test_the_pauses_between_tries_grow(web, finder):
    web.down = True
    waits = []
    for _ in range(3):
        finder._missed.clear()
        look(finder, small(1))
        waits.append(next(iter(finder._missed.values())) - time.monotonic())
    assert [round(w / covers.RETRY_AFTER) for w in waits] == [1, 2, 4]


@pytest.mark.parametrize("end", [lambda f: setattr(f, "allowed", False), lambda f: f.rest()], ids=["off", "stop"])
def test_no_title_is_sent_after_switching_it_off_or_stopping(web, finder, end):
    web.hold.clear()
    assert finder.get(small(1), "Song", "Artist") is None            # its first search finds nothing at all
    assert wait_for(lambda: len(web.asked) == 1)
    end(finder)
    web.hold.set()
    assert wait_for(lambda: not finder._busy) and len(web.asked) == 1
    assert finder.get(small(2), "Next", "Artist") == b"" and len(web.asked) == 1
    finder.allowed, finder.resting, web.songs["Song Artist"] = True, False, [1]
    assert look(finder, small(1)), "looked up when it is wanted again"


def test_the_next_song_does_not_wait_for_the_one_before(web, finder):
    web.songs = {"One Artist": [1], "Two Artist": [2]}
    web.hold.clear()
    assert finder.get(small(1), "One", "Artist") is None
    assert finder.get(small(2), "Two", "Artist") is None
    assert wait_for(lambda: len(web.asked) == 2)
    web.hold.set()
    assert look(finder, small(2), "Two") and look(finder, small(1), "One"), "a skipped song can come back"


def test_a_song_played_before_has_it_at_once(web, finder):
    web.songs["Song Artist"] = [1]
    original = look(finder, small(1))
    finder.rest()
    web.asked.clear()
    later = CoverFinder(finder.kept)
    assert later.get(small(1), "Song", "Artist") == original and web.asked == []


# ----------------------------------------------------------------------------------------- the web
def test_pictures_are_read_out_of_youtubes_answers():
    answer = json.dumps({"a": google(7) + "w60-h60-l90-rj", "b": [google(7) + "w120-h120-l90-rj"],
                         "c": "https://i.ytimg.com/vi/abcdefghi-_/hq720.jpg?sqp=x", "d": "https://example.com/x=w60-h60"})
    song, video = covers._in_youtubes(answer.replace("/", "\\/").replace("=", "\\u003d").encode())
    assert song.large == (google(7) + "w1080-h1080-l90-rj",)
    assert video.large[0] == "https://i.ytimg.com/vi/abcdefghi-_/maxresdefault.jpg"


@pytest.mark.parametrize("address", ["http://i.ytimg.com/vi/x", "https://example.com/a", "file:///c:/x",
                                     "https://evilgoogleusercontent.com/a", "https://i.ytimg.com.example.com/a"])
def test_only_the_known_servers_are_asked(monkeypatch, address):
    monkeypatch.setattr(covers.urllib.request, "urlopen", lambda *a, **k: pytest.fail("asked"))
    with pytest.raises(ValueError):
        covers.fetch(address)


# ------------------------------------------------------------------------------------- kept on disk
def test_a_recipe_change_fetches_them_again(tmp_path, monkeypatch):
    kept = Kept(str(tmp_path))
    kept.put(b"small", data(art(1), 50))
    assert kept.get(b"small") and not kept.get(b"other")
    monkeypatch.setattr(covers, "RECIPE", "next")
    assert not kept.get(b"small")


def test_a_damaged_file_is_removed(tmp_path):
    kept = Kept(str(tmp_path))
    kept.put(b"small", b"half a pict")
    assert kept.get(b"small") == b"" and kept._files() == []


def test_playing_is_counted_once_per_time(tmp_path):
    kept = Kept(str(tmp_path))
    kept.put(b"small", data(art(1), 50))
    kept.played(b"small")
    assert [f[1] for f in kept._files()] == [1], "it was made a moment ago"
    for times in (2, 3):
        yesterday = time.time() - DAY
        os.utime(kept._files()[0][0], (yesterday, yesterday))
        kept.played(b"small")
        kept.played(b"small")
        assert [f[1] for f in kept._files()] == [times]
        assert time.time() - kept._files()[0][2] < 60 and kept.get(b"small")


def test_covers_not_played_for_long_are_deleted_favourites_later(tmp_path):
    kept = Kept(str(tmp_path))
    for name, times, days in ((b"new", 1, 10), (b"old", 1, 20), (b"liked", 3, 50), (b"forgotten", 3, 60),
                              (b"favourite", 30, 170), (b"long ago", 30, 190)):
        kept.put(name, b"x")
        path = os.path.join(str(tmp_path), f"{kept._fingerprint(name)}.{times}.cover")
        os.replace(os.path.join(str(tmp_path), f"{kept._fingerprint(name)}.1.cover"), path)
        os.utime(path, (time.time() - days * DAY,) * 2)
    (tmp_path / "something else.txt").write_text("stays")
    kept.tidy()
    assert [n for n in (b"new", b"old", b"liked", b"forgotten", b"favourite", b"long ago") if kept._find(n)] == [
        b"new", b"liked", b"favourite"]
    assert (tmp_path / "something else.txt").exists()


def test_together_they_stay_below_a_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(covers, "KEEP_BYTES", 250)
    kept = Kept(str(tmp_path))
    for i in range(4):
        kept.put(b"%d" % i, b"x" * 100)
        os.utime(kept._find(b"%d" % i)[0], (time.time() - (4 - i) * 3600,) * 2)
    assert [i for i in range(4) if kept._find(b"%d" % i)] == [2, 3], "the ones played last, without waiting for tidy()"


def test_a_disk_that_cannot_be_written_does_no_harm(tmp_path):
    (tmp_path / "file").write_text("")
    kept = Kept(str(tmp_path / "file" / "covers"))
    kept.put(b"small", b"x")
    kept.played(b"small")
    kept.tidy()
    assert kept.get(b"small") == b""
