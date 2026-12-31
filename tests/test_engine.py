"""Engine behaviour around reconnecting and muting this PC, with no audio or network."""

import subprocess
import sys
import time
import types

import pytest

from chromecast_audio import engine as engine_module
from chromecast_audio import pc_volume
from chromecast_audio.engine import MAX_RETRIES, RESTORE_PC_SOUND_AFTER, Engine
from chromecast_audio.settings import Settings

DEVICE = "Speakers (Test)"


class FakePc:
    """Stands in for the Windows endpoint mute."""

    def __init__(self, monkeypatch):
        self.muted = False
        monkeypatch.setattr(pc_volume, "mute", self.mute)
        monkeypatch.setattr(pc_volume, "unmute", self.unmute)
        monkeypatch.setattr(pc_volume, "default_output_name", lambda: DEVICE)

    def mute(self, _name):
        changed, self.muted = not self.muted, True
        return changed

    def unmute(self, _name):
        self.muted = False


class FakeCapture:
    device_name = DEVICE
    rate = 48000

    def is_alive(self):
        return True

    def stop(self):
        pass


class FakeSender:
    frames_sent = frames_dropped = retransmits = playout_delay_ms = 0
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

    def __init__(self):
        self.applied = []

    def apply(self, options):
        self.applied.append(options)


def casting_engine(tmp_path, monkeypatch, screen=None):
    from chromecast_audio.screen import ScreenOptions

    eng = make_engine(tmp_path, monkeypatch)
    eng._opts["screen"] = ScreenOptions() if screen is None else screen
    eng._screen = FakeScreen()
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


@pytest.mark.parametrize("change", [dict(height=1440), dict(fps=60), dict(bitrate=25), dict(codec="h264"),
                                    dict(ignore_limits=True)])
def test_resolution_rate_bitrate_codec_changes_need_a_new_stream(tmp_path, monkeypatch, pc, change):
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
    eng._do_update({"screen": replace(before["screen"], height=2160)})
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
    eng._video_sender.transport = types.SimpleNamespace(pace_bps=24e6)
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
