"""Engine behaviour around reconnecting and muting this PC, with no audio or network."""

import subprocess
import sys
import time
import types

import pytest

from chromecast_audio import engine as engine_module
from chromecast_audio import pc_volume
from chromecast_audio import screen as screen_module
from chromecast_audio.engine import MAX_RETRIES, RESTORE_PC_SOUND_AFTER, Engine
from chromecast_audio.settings import Settings

DEVICE = "Speakers (Test)"


class FakePc:
    """Stands in for the Windows endpoint mute."""

    def __init__(self, monkeypatch):
        self.muted = False
        self.unplugged: set[str] = set()
        monkeypatch.setattr(pc_volume, "mute", self.mute)
        monkeypatch.setattr(pc_volume, "unmute", self.unmute)
        monkeypatch.setattr(pc_volume, "default_output_name", lambda: DEVICE)

    def mute(self, _name):
        changed, self.muted = not self.muted, True
        return changed

    def unmute(self, name):
        if name in self.unplugged:
            return False
        self.muted = False
        return True


class FakeCapture:
    device_name = DEVICE
    rate = 48000

    def is_alive(self):
        return True

    def stop(self):
        pass


class FakeSender:
    frames_sent = frames_dropped = retransmits = playout_delay_ms = 0
    transport = types.SimpleNamespace(pace_bps=24e6)
    rtt = 0.0

    def __init__(self):
        self.age = 0.1

    def seconds_since_progress(self):
        return self.age

    def seconds_since_feedback(self):
        return self.age

    def backlog(self):
        return 0.0

    def close(self):
        pass


class DeadSession:
    """A speaker that has gone: every new stream fails."""

    host = "192.0.2.1"
    volume = None
    session_id = "ours"
    connected = still_ours = app_running = True
    connection_ended = False
    other_app = None

    def __init__(self):
        self.attempts = 0

    def in_use_by_other(self, _ours):
        return self.other_app

    def cancel(self):
        pass

    def start_stream(self, _config):
        self.attempts += 1
        raise TimeoutError("The speaker didn't answer the stream offer")

    def stop(self, quit_app=True):
        pass


@pytest.fixture
def pc(monkeypatch):
    return FakePc(monkeypatch)


def make_engine(tmp_path, monkeypatch):
    """An engine in the 'casting' state, driven by calling _tick() directly."""
    # The control thread exits at once: the tests call the engine's methods themselves.
    monkeypatch.setattr(Engine, "_control_loop", lambda self: None)
    eng = Engine(Settings(str(tmp_path / "settings.json")), on_update=lambda *a, **k: None)
    eng.state = "casting"
    eng.speaker_name = "Office speaker"
    eng._opts = {"silence_pc": True, "bitrate": 192000, "delay_ms": 200, "source": ""}
    eng._session = DeadSession()
    eng._sender = FakeSender()
    eng._capture = FakeCapture()
    return eng


def test_failed_reconnect_keeps_retrying_then_gives_up(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    session = eng._session
    eng._tick(100.0)
    assert pc.muted
    eng._sender.age = 10.0                  # the speaker stops acknowledging audio
    now = 101.0
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: now)
    while eng.state == "casting" and now < 300:
        eng._tick(now)
        now += 0.25
    assert eng.state == "idle", "stuck 'casting' after a failed reconnect"
    assert session.attempts == MAX_RETRIES
    assert not pc.muted


def test_pc_sound_returns_when_the_speaker_drops_off(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    eng._tick(100.0)
    assert pc.muted
    eng._on_session_event(eng._session, "connection", {"status": "LOST"})
    eng._sender.age = 10.0
    eng._tick(100.0 + RESTORE_PC_SOUND_AFTER - 1)
    assert pc.muted, "a short blip must not blast audio out of the PC"
    eng._tick(100.0 + RESTORE_PC_SOUND_AFTER + 1)
    assert not pc.muted
    assert eng.state == "casting", "still trying to reconnect"
    eng._sender.age = 0.1                   # audio is acknowledged again
    eng._on_session_event(eng._session, "connection", {"status": "CONNECTED"})
    eng._tick(200.0)
    assert pc.muted, "muted again once the speaker is back"


def mute_record(tmp_path):
    settings = Settings(str(tmp_path / "settings.json"))
    settings.update(pc_muted_device=DEVICE)
    return settings


def test_mute_left_by_a_crash_is_restored(tmp_path, monkeypatch, pc):
    pc.muted = True
    mute_record(tmp_path)
    eng = make_engine(tmp_path, monkeypatch)
    assert not pc.muted
    assert eng.settings["pc_muted_device"] is None


def test_mute_held_by_a_running_copy_is_left_alone(tmp_path, monkeypatch, pc):
    pc.muted = True
    settings = mute_record(tmp_path)
    # Another process (the window, while casting) holds the mute.
    code = ("import sys; from chromecast_audio.pc_volume import MuteClaim;"
            "c = MuteClaim(sys.argv[1]); c.hold(); print('held', flush=True); sys.stdin.read()")
    other = subprocess.Popen([sys.executable, "-c", code, settings.path],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "held"
        eng = make_engine(tmp_path, monkeypatch)
        assert pc.muted, "a command-line run unmuted the PC while the window was casting"
        assert eng.settings["pc_muted_device"] == DEVICE
    finally:
        other.communicate(timeout=10)
    assert not pc_volume.MuteClaim(settings.path).held(), "released when that process exits"


# ------------------------------------------------------- changing settings while casting
class FakeScreen:
    level = 0
    nothing_to_show = False
    width, height = 1920, 1080
    fps, bitrate = 30, 8_000_000
    frames_held = frames_skipped = 0
    encode_ms = 5.0

    def __init__(self):
        self.applied = []
        self.tuned = []

    def retune(self, fps, bitrate):
        self.tuned.append((fps, bitrate))

    def apply(self, options):
        self.applied.append(options)


def casting_engine(tmp_path, monkeypatch, screen=None):
    from chromecast_audio.screen import ScreenOptions

    monkeypatch.setattr(screen_module, "primary_screen_size", lambda: (1920, 1080))
    eng = make_engine(tmp_path, monkeypatch)
    eng._opts["screen"] = ScreenOptions() if screen is None else screen
    eng._screen = FakeScreen()
    eng._codec = "vp8"
    eng._delay = eng._delay_for(eng._opts)
    eng._transport = types.SimpleNamespace(allow_bitrate=lambda _bps: None, close=lambda: None)
    eng.events = []
    eng.on_update = lambda kind, **data: eng.events.append((kind, data))
    return eng


def test_fit_margin_source_and_adapt_switch_on_the_fly(tmp_path, monkeypatch, pc):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    base = eng._opts["screen"]
    for change in (dict(fit="fill"), dict(margin=5), dict(source="window:42"), dict(adapt=False)):
        eng._do_update({"screen": replace(base, **change)})
        assert eng._screen.applied[-1] == replace(base, **change)
        assert not eng._retry_at, f"{change} must not restart the stream"
        base = eng._opts["screen"]
    assert len(eng._screen.applied) == 4


@pytest.mark.parametrize("change, tuned", [(dict(fps=60), (60, 12125732)), (dict(bitrate=25), (30, 25_000_000)),
                                           (dict(height=1080), (30, 8_000_000)),       # what Auto sends anyway
                                           (dict(height=2160), (30, 8_000_000)),       # taller than the PC's screen
                                           (dict(codec="vp8"), (30, 8_000_000))])      # what Auto uses anyway
def test_changes_the_device_need_not_know_about_do_not_interrupt_the_stream(tmp_path, monkeypatch, pc, change, tuned):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    eng._do_update({"screen": replace(eng._opts["screen"], **change)})
    assert not eng._retry_at and eng._screen.tuned == [tuned]


def test_with_a_picture_the_delay_is_at_least_300_ms_and_safe_after_trouble(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    picture = eng._opts["screen"]
    delays = [eng._delay_for({"delay_ms": d, "screen": picture}) for d in (100, 200, 400)]
    assert delays == [300, 300, 400]
    assert eng._delay_for({"delay_ms": 100, "screen": None}) == 100
    eng._video_sender = FakeSender()
    eng._sender.age = eng._video_sender.age = 9.0                # the stream broke down
    eng._check_stream(1000.0)
    assert eng._retry_at and eng._delay_for(eng._opts) == 400
    eng._retry_at, eng._delay = 0.0, 400
    eng._do_update({"delay_ms": 100})
    assert eng._delay_for(eng._opts) == 300 and eng._retry_at, "chosen again by hand: try it"


def test_choosing_the_delay_that_already_runs_changes_nothing(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    eng._play_safe, eng._delay = True, 400
    eng._do_update({"delay_ms": 400})
    assert not eng._retry_at


@pytest.mark.parametrize("answers", [True, False])
def test_a_stream_that_never_starts_is_only_blamed_on_the_picture_if_the_device_answers(tmp_path, monkeypatch, pc,
                                                                                        answers):
    from chromecast_audio.screen import ScreenOptions

    eng = casting_engine(tmp_path, monkeypatch, ScreenOptions(codec="h264"))
    eng._codec, eng._video_sender = "h264", FakeSender()
    eng._sender.age = eng._video_sender.age = float("inf")
    eng._sender.seconds_since_feedback = lambda: 0.1 if answers else float("inf")
    eng._stream_started = time.monotonic() - 6
    for _ in range(2):                                       # the second try is judged the same way
        eng._retry_at = 0.0
        eng._check_stream(time.monotonic())
        assert eng._retry_at and eng._play_safe == eng._no_h264 == answers


def test_a_lasting_change_of_the_windows_resolution_changes_the_picture_size(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    for size, checks in (((1920, 1080), 5), ((1280, 720), 2), ((1920, 1080), 5)):      # a game, for a moment
        monkeypatch.setattr(screen_module, "primary_screen_size", lambda size=size: size)
        for _ in range(checks):
            eng._check_picture_size()
        assert not eng._retry_at
    monkeypatch.setattr(screen_module, "primary_screen_size", lambda: (1280, 720))
    for _ in range(engine_module.SIZE_CHECKS):
        eng._check_picture_size()
    assert eng._retry_at


def test_ignoring_the_limits_also_lifts_what_was_learned(tmp_path, monkeypatch, pc):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    eng._cap = (720, 30)
    eng._do_update({"screen": replace(eng._opts["screen"], ignore_limits=True)})
    assert eng._cap is None


@pytest.mark.parametrize("after, codecs", [(4.0, ("vp8", "h264")), (60.0, ("h264", "vp8"))])
def test_a_device_that_takes_h264_but_does_not_play_it_gets_vp8(tmp_path, monkeypatch, pc, after, codecs):
    """Seen on a TV: it acknowledged 8 pictures, then nothing, and every retry sent H.264 again."""
    from chromecast_audio.screen import ScreenOptions

    eng = casting_engine(tmp_path, monkeypatch, ScreenOptions(codec="h264"))
    eng._codec, eng._video_sender = "h264", FakeSender()
    eng._stream_started = time.monotonic() - after
    eng._sender.age = eng._video_sender.age = 3.5
    eng._check_stream(time.monotonic())
    assert eng._retry_at and eng._codecs(eng._opts["screen"]) == codecs


@pytest.mark.parametrize("change", [dict(height=720), dict(codec="h264"), dict(height=1440, ignore_limits=True)])
def test_picture_size_and_codec_changes_need_a_new_stream(tmp_path, monkeypatch, pc, change):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    before = eng._opts["screen"]
    eng._do_update({"screen": replace(before, **change)})
    assert eng._retry_at, "a new stream should be scheduled"
    assert eng._applying_from["screen"] == before
    assert not eng._screen.applied


def test_turning_the_screen_on_or_off_and_audio_settings_need_a_new_stream(tmp_path, monkeypatch, pc):
    from chromecast_audio.screen import ScreenOptions

    eng = casting_engine(tmp_path, monkeypatch, screen=None)
    eng._opts["screen"] = None
    eng._do_update({"screen": ScreenOptions()})
    assert eng._retry_at and eng._opts["screen"] is not None
    eng._retry_at = 0.0
    eng._do_update({"screen": None})
    assert eng._retry_at
    eng._retry_at = 0.0
    eng._do_update({"delay_ms": 400})
    assert eng._retry_at
    eng._retry_at = 0.0
    eng._do_update({"bitrate": 64000})
    assert not eng._retry_at, "the audio bitrate changes without interrupting the sound"


def test_an_unchanged_update_does_nothing(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    eng._do_update({"screen": eng._opts["screen"], "bitrate": eng._opts["bitrate"]})
    assert not eng._retry_at and not eng._screen.applied and not eng.events


def test_a_device_that_refuses_new_settings_goes_back_to_the_old_ones(tmp_path, monkeypatch, pc):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    before = dict(eng._opts)
    monkeypatch.setattr(engine_module.time, "monotonic", lambda: 500.0)
    eng._do_update({"screen": replace(before["screen"], height=720)})
    eng._tick(501.0)                                   # the new stream fails (DeadSession)
    assert eng._opts == before, "must return to the settings that worked"
    assert eng._applying_from is None and eng._retry_at
    assert any("Couldn't apply the new settings" in d.get("message", "") for k, d in eng.events if k == "status")
    assert eng.state == "casting"


# ------------------------------------------------------------- connection trouble (from real logs)
class Clock:
    def __init__(self, monkeypatch, now=1000.0):
        self.now = now
        monkeypatch.setattr(engine_module.time, "monotonic", lambda: self.now)


def run_for(eng, clock, seconds):
    end = clock.now + seconds
    while clock.now < end and eng.state == "casting":
        clock.now += 0.25
        eng._tick(clock.now)


def failing_connects(eng, monkeypatch):
    calls = []

    def open_session(_uuid, timeout=15):
        calls.append(timeout)
        raise TimeoutError("unreachable")

    monkeypatch.setattr(eng, "_open_session", open_session)
    eng._opts["uuid"] = "u"
    return calls


def test_an_offline_speaker_is_waited_for_without_using_up_the_retries(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock, connects = Clock(monkeypatch), failing_connects(eng, monkeypatch)
    eng._tick(clock.now)
    session = eng._session
    session.connected = False
    eng._sender.age = 10.0
    eng._on_session_event(session, "connection", {"status": "LOST"})
    run_for(eng, clock, 240)                             # Wi-Fi is away for four minutes
    assert eng.state == "casting" and session.attempts == 0 and eng._retries == 0
    assert len(connects) > 10, "must keep trying by itself: pychromecast waits up to 5 minutes"
    session.connected = True
    eng._on_session_event(session, "connection", {"status": "CONNECTED"})
    run_for(eng, clock, 1)
    assert session.attempts == 1, "a new stream straight after the connection is back"


def test_a_speaker_that_never_returns_ends_the_cast(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    failing_connects(eng, monkeypatch)
    eng._session.connected = False
    eng._sender.age = 10.0
    eng._on_session_event(eng._session, "connection", {"status": "LOST"})
    run_for(eng, clock, engine_module.OFFLINE_GIVE_UP + 60)
    assert eng.state == "idle"


def test_after_sleep_it_connects_afresh(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    eng._opts["uuid"], eng._retries = "u", 7
    fresh = DeadSession()

    def open_session(_uuid, timeout=15):
        eng._session = fresh

    monkeypatch.setattr(eng, "_open_session", open_session)
    eng._sender.age = 30000.0
    eng._after_sleep()
    assert eng._session is None, "the old connection is dead, whatever it says"
    run_for(eng, clock, 1)
    assert fresh.attempts == 1 and eng.state == "casting" and eng._retries <= 1


def test_after_sleep_a_device_used_by_someone_else_is_left_alone(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    eng._opts["uuid"] = "u"
    busy = DeadSession()
    busy.other_app = "Netflix"
    monkeypatch.setattr(eng, "_open_session", lambda _uuid, timeout=15: setattr(eng, "_session", busy))
    eng._after_sleep()
    run_for(eng, clock, 1)
    assert eng.state == "idle" and busy.attempts == 0


def test_a_receiver_that_times_out_is_restarted_but_a_stop_on_the_device_is_obeyed(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    eng._sender.age = 5.0                                # nothing got through lately: it gave up on us
    eng._on_session_event(eng._session, "app_closed", {"app": "Backdrop"})
    assert eng.state == "casting" and eng._retry_at
    eng._retry_at = 0.0
    eng._sender.age = 0.1                                # all was well: somebody pressed stop
    eng._on_session_event(eng._session, "app_closed", {"app": ""})
    assert eng.state == "idle"


def test_losing_the_network_twice_is_not_taken_for_another_sender(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    for _ in range(2):
        eng._sender.age = 0.1
        eng._tick(clock.now)
        eng._sender.age = 5.0
        eng._tick(clock.now + 1)
        assert eng.state == "casting" and eng._retry_at
        eng._retry_at = 0.0
        clock.now += 5
    eng._session.still_ours = False                      # ...but a different session running there is
    eng._tick(clock.now)
    assert eng.state == "idle"


def test_stuck_sound_is_noticed_while_the_picture_still_moves(tmp_path, monkeypatch, pc):
    """Seen on a TV: 2366 of 2548 sound frames never got through, and nothing reacted."""
    eng = make_engine(tmp_path, monkeypatch)
    eng._video_sender = FakeSender()
    eng._sender.age = 6.0
    eng._check_stream(1000.0)
    assert eng._retry_at


def test_a_speaker_without_a_screen_gets_the_sound(tmp_path, monkeypatch, pc):
    from chromecast_audio.screen import ScreenOptions
    from chromecast_audio.streaming import NoScreenError

    eng = make_engine(tmp_path, monkeypatch)
    eng._opts["screen"] = ScreenOptions()
    streams = []

    def negotiate():
        streams.append(eng._opts["screen"])
        if eng._opts["screen"]:
            raise NoScreenError("no screen")

    monkeypatch.setattr(eng, "_negotiate_stream", negotiate)
    eng._negotiate()
    assert streams[0] is not None and streams[1] is None
    assert "no screen" in eng._casting_message()
    eng._do_update({"screen": ScreenOptions()})          # the window sends its settings again: still sound only
    assert not eng._retry_at


def test_changes_in_quick_succession_share_one_new_stream(tmp_path, monkeypatch, pc):
    from dataclasses import replace

    eng = casting_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    before = dict(eng._opts)
    for height in (480, 720, 1080):
        eng._do_update({"screen": replace(before["screen"], height=height)})
    assert eng._applying_from == before, "a refusal goes back to the settings that worked"
    run_for(eng, clock, engine_module.APPLY_SETTLE + 0.3)
    assert eng.events and eng._applying_from is None


def test_a_missing_audio_device_is_waited_for(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    monkeypatch.setattr(eng, "_start_capture", lambda: (_ for _ in ()).throw(OSError("no device")))
    eng._restart_capture("unplugged")
    assert eng.state == "casting"

    def works():
        eng._capture = FakeCapture()

    monkeypatch.setattr(eng, "_start_capture", works)
    clock.now += 4
    eng._check_capture_device()
    assert eng._capture is not None and eng.state == "casting"


def test_discovery_is_repeated_until_a_speaker_shows_up(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    clock = Clock(monkeypatch)
    eng.state, eng._searching = "idle", True
    refreshes, found = [], []
    monkeypatch.setattr(eng.discovery, "refresh", lambda new_sockets=False: refreshes.append(new_sockets))
    monkeypatch.setattr(eng, "speakers", lambda: found)
    for _ in range(480):
        clock.now += 0.25
        eng._tick_search(clock.now)
    assert 3 <= len(refreshes) <= 6 and all(refreshes), "on new sockets: Wi-Fi may have connected since"
    found.append("Office speaker")
    clock.now += 100
    eng._tick_search(clock.now)
    count = len(refreshes)
    for _ in range(400):
        clock.now += 0.25
        eng._tick_search(clock.now)
    assert len(refreshes) == count


def test_the_user_is_told_when_the_chosen_window_is_gone(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(eng, "_check_stream", lambda now: None)
    monkeypatch.setattr(eng, "_check_capture_device", lambda: None)
    eng._screen.nothing_to_show = True
    eng._tick(time.monotonic())
    eng._tick(time.monotonic())
    told = [d["message"] for k, d in eng.events if k == "status"]
    assert len(told) == 1 and "closed or hidden" in told[0]


class Recorder(FakeSender):
    """A stream that remembers what it was given."""

    def __init__(self, *_a, video=None, **_k):
        super().__init__()
        self.is_video, self.frames = video is not None, []
        self.sock = types.SimpleNamespace(getsockname=lambda: ("0.0.0.0", 1))

    def send_frame(self, _data, rtp_ts, ref, key=True):
        self.frames.append((rtp_ts, ref))
        return True


def test_after_changing_settings_sound_and_picture_start_together_again(tmp_path, monkeypatch, pc):
    """Seen on a TV: each change left the sound's clock running while the picture's began at 0, so the TV held the
    sound back ("the sound got stuck") and every retry did the same."""
    import threading

    from chromecast_audio.streaming import Negotiated

    streams = []

    def sender(*a, **k):
        streams.append(Recorder(*a, **k))
        return streams[-1]

    class Picture(FakeScreen):
        """Its first picture is ready a little later than the first sound."""

        def __init__(self, video, *_a, timeline=None, **_k):
            super().__init__()
            self.video, self.line = video, timeline

        def start(self):
            threading.Timer(0.15, self.show).start()

        def show(self):
            at = time.perf_counter()
            self.video.send_frame(b"", round((at - self.line.begin(at)) * 90000), at)

        def stop(self):
            pass

    monkeypatch.setattr(engine_module, "CastStreamingSender", sender)
    monkeypatch.setattr(engine_module, "CastTransport", lambda: types.SimpleNamespace(
        allow_bitrate=lambda _b: None, close=lambda: None))
    monkeypatch.setattr(engine_module, "ScreenMirror", Picture)
    eng = casting_engine(tmp_path, monkeypatch)
    eng._screen = None
    eng._session = types.SimpleNamespace(host="192.0.2.1", start_stream=lambda cfg: Negotiated(
        1, 1, answer={}, video_codec="vp8", video_ssrc=2))
    pump = threading.Thread(target=eng._pump, daemon=True)
    pump.start()
    try:
        for _ in range(3):                                   # the first stream, then two changes
            eng._negotiate_stream()
            until = time.perf_counter() + 0.4
            while time.perf_counter() < until:
                eng._pcm.put((b"\0" * 1920, time.perf_counter()))
                time.sleep(0.01)
    finally:
        eng._pump_stop.set()
        pump.join(2)
    assert len(streams) == 6
    for sound, picture in zip(streams[::2], streams[1::2], strict=True):
        (sound_rtp, sound_ref), (picture_rtp, picture_ref) = sound.frames[0], picture.frames[0]
        assert picture_rtp == 0
        assert sound_rtp / 48000 < 0.05, f"the sound starts {sound_rtp / 48000:.2f} s into the picture"
        assert sound_rtp / 48000 == pytest.approx(sound_ref - picture_ref, abs=0.02)


def test_stuck_sound_is_not_retried_with_the_same_picture_forever(tmp_path, monkeypatch, pc):
    eng = casting_engine(tmp_path, monkeypatch)
    eng._screen.fps, eng._opts["screen"].fps = 60, 60
    eng._video_sender = FakeSender()
    eng._sender.age = 6.0
    plans = []
    for _ in range(5):
        eng._retry_at = 0.0
        eng._check_stream(1000.0)
        w, h, fps, _ = eng._plan(eng._opts["screen"], None)
        plans.append((h, fps))
        eng._screen.height, eng._screen.fps = h, fps
    assert plans == [(1080, 60), (1080, 30), (720, 30), (480, 30), (480, 30)]


def test_a_device_too_busy_to_play_the_sound_gets_a_lighter_picture(tmp_path, monkeypatch, pc):
    """Seen on a TV at 1080p and 60 fps: two thirds of the sound lost for a minute, but never quite stuck."""
    eng = casting_engine(tmp_path, monkeypatch)
    eng._screen.fps = 60
    eng._video_sender = FakeSender()
    for second in range(20):
        eng._sender.frames_sent += 40
        eng._sender.frames_dropped += 60
        eng._check_stream(1000.0 + second)
        if eng._retry_at:
            break
    assert second == engine_module.SOUND_WINDOW and eng._cap == (1080, 30)
    from dataclasses import replace

    eng._do_update({"screen": replace(eng._opts["screen"], height=720)})
    assert eng._cap is None, "choosing another size gives it a fresh try"


def test_a_device_unplugged_while_muted_is_unmuted_when_it_is_back(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    eng._mute_pc()
    pc.unplugged.add(DEVICE)
    eng._unmute_pc()
    assert eng.settings["pc_muted_away"] == [DEVICE] and eng.settings["pc_muted_device"] is None
    eng._unmute_returned(1000.0)
    assert pc.muted and eng.settings["pc_muted_away"] == [DEVICE]
    pc.unplugged.clear()
    eng._unmute_returned(1001.0)
    assert pc.muted, "not looked for all the time"
    eng._unmute_returned(1000.0 + engine_module.UNMUTE_AWAY_EVERY)
    assert not pc.muted and eng.settings["pc_muted_away"] == []


def test_a_device_plugged_in_again_while_casting_is_ours_to_unmute(tmp_path, monkeypatch, pc):
    eng = make_engine(tmp_path, monkeypatch)
    eng.settings.update(pc_muted_away=[DEVICE])
    pc.muted = True                                          # Windows kept it muted
    eng._mute_pc()
    eng._unmute_returned(1000.0)
    assert pc.muted and eng._muted_device == DEVICE, "it stays muted while casting"
    eng._unmute_pc()
    assert not pc.muted and eng.settings["pc_muted_away"] == []


@pytest.mark.parametrize("cancelled, error", [(True, "Cancelled"), (False, "TimeoutError")])
def test_giving_up_on_a_connection_reports_the_real_reason(monkeypatch, cancelled, error):
    """Seen in a log: Cancel right after Start gave "cannot join thread before it is started"."""
    from uuid import uuid4

    import pychromecast
    from pychromecast.models import CastInfo

    from chromecast_audio.caster import Discovery

    uuid = uuid4()
    info = CastInfo(set(), uuid, "m", "Office", "192.0.2.1", 8009, "audio", "maker")
    made = []

    def connect(*a, **k):
        cast = pychromecast.Chromecast(info, tries=1, timeout=1, retry_wait=1, zconf=None)
        monkeypatch.setattr(cast.socket_client, "run", lambda: cast.socket_client.stop.wait(5))    # no network
        made.append(cast)
        return cast

    monkeypatch.setattr(pychromecast, "get_chromecast_from_cast_info", connect)
    discovery = Discovery()
    monkeypatch.setattr(discovery, "_cast_infos", lambda: {uuid: info})
    with pytest.raises(Exception) as raised:
        discovery.connect(str(uuid), timeout=0.3, cancelled=lambda: cancelled)
    assert type(raised.value).__name__ == error and "join" not in str(raised.value)
    assert made[0].socket_client.stop.is_set()


# ------------------------------------------------------------------------------------- Now Playing
def card_engine(tmp_path, monkeypatch):
    """Casting the sound to a TV, which shows what's playing."""
    eng = casting_engine(tmp_path, monkeypatch)
    eng.card = types.SimpleNamespace(hear=lambda *a: None, prepare=lambda: None)
    eng._opts.update(screen=None, now_playing=True)
    eng._screen.width, eng._screen.height = 1280, 720
    eng._delay = eng._delay_for(eng._opts)
    eng._video_sender = FakeSender()
    return eng


def test_a_tv_shows_whats_playing_unless_the_screen_is_shared(tmp_path, monkeypatch, pc):
    from chromecast_audio.screen import NOW_PLAYING, ScreenOptions

    eng = card_engine(tmp_path, monkeypatch)
    screen = ScreenOptions()
    assert eng._picture(eng._opts) is NOW_PLAYING
    assert eng._picture({**eng._opts, "screen": screen}) is screen
    assert eng._picture({**eng._opts, "now_playing": False}) is None
    assert eng._delay == 300 and "what's playing" in eng._casting_message()
    monkeypatch.setattr(engine_module, "screen_height_limit", lambda: 480)
    assert eng._plan(NOW_PLAYING, None)[:3] == (1280, 720, 30), "the PC's own screen doesn't matter"
    eng.card = None
    assert eng._picture(eng._opts) is None


def test_a_speaker_keeps_its_short_delay(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    eng._screen = eng._video_sender = None
    eng._send_sound_only()
    assert eng._picture(eng._opts) is None and eng._delay_for(eng._opts) == 200
    assert "no screen" not in eng._casting_message(), "nobody asked to show one"


def test_switching_the_card_off_and_on_takes_a_new_stream(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    eng._do_update({"now_playing": False})
    assert eng._retry_at
    eng._retry_at, eng._screen, eng._card_dropped = 0.0, None, True
    eng._do_update({"now_playing": True})
    assert eng._retry_at and eng._picture(eng._opts) is not None, "switched on by hand: it gets another try"


def test_sharing_the_screen_replaces_the_card(tmp_path, monkeypatch, pc):
    from chromecast_audio.screen import ScreenOptions

    eng = card_engine(tmp_path, monkeypatch)
    held = []
    eng._power = types.SimpleNamespace(hold=lambda screen: held.append(screen), release=lambda: None)
    eng._do_update({"screen": ScreenOptions(height=720)})
    assert not eng._retry_at and eng._screen.applied[-1].source == "display:primary", "the same size: switches live"
    eng._do_update({"screen": None})
    assert held == [True, False], "a display that is shown must stay on"
    eng._do_update({"screen": ScreenOptions(height=1080)})
    assert eng._retry_at


def test_the_card_never_costs_the_sound(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    eng._picture_trouble()
    assert eng._picture(eng._opts) is not None
    eng._picture_trouble()
    assert eng._picture(eng._opts) is None and eng._delay_for(eng._opts) == 200
    eng._codec = "h264"
    eng._stream_started = time.monotonic()
    eng._picture_trouble()                                   # the old stream still winds down: no screen options


def test_a_tv_too_slow_for_the_smallest_card_gets_the_sound_alone(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    assert eng._lighten_picture() and eng._cap == (480, 30)
    eng._screen.height = 480
    assert eng._lighten_picture() and eng._picture(eng._opts) is None


@pytest.mark.parametrize("sound_works", [True, False])
def test_a_stream_refused_with_the_card_is_tried_without_it(tmp_path, monkeypatch, pc, sound_works):
    eng = card_engine(tmp_path, monkeypatch)
    tried = []

    def negotiate():
        tried.append(eng._picture(eng._opts))
        if tried[-1] or not sound_works:
            raise RuntimeError("refused")

    monkeypatch.setattr(eng, "_negotiate_stream", negotiate)
    if sound_works:
        eng._negotiate()
    else:
        with pytest.raises(RuntimeError):
            eng._negotiate()
    assert tried[0] and tried[1] is None
    assert eng._card_dropped == sound_works, "if the sound fails too, the picture wasn't the reason"


def test_the_pc_screen_may_sleep_while_the_card_is_shown(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    held = []
    eng._close_streams = lambda: None
    eng._power = types.SimpleNamespace(hold=lambda screen: held.append(screen), release=lambda: None)
    with pytest.raises(TimeoutError):
        eng._negotiate_stream()
    assert held == [False]


def test_the_card_hears_what_is_sent(tmp_path, monkeypatch, pc):
    eng = card_engine(tmp_path, monkeypatch)
    heard = []
    eng.card = types.SimpleNamespace(hear=lambda *a: heard.append(a))
    eng._measure_level(b"\x00\x40" * 960, 12.5, 44100)
    at, samples, level, rate = heard[0]
    assert (at, len(samples), round(level, 2), rate) == (12.5, 960, 0.5, 44100)
