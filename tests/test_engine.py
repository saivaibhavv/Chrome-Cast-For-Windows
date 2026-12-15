"""Engine behaviour around reconnecting and muting this PC, with no audio or network."""

import subprocess
import sys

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
    frames_sent = frames_dropped = retransmits = 0
    rtt = 0.0

    def __init__(self):
        self.age = 0.1

    def seconds_since_progress(self):
        return self.age

    def seconds_since_feedback(self):
        return self.age

    def close(self):
        pass


class DeadSession:
    """A speaker that has gone: every new stream fails."""

    host = "192.0.2.1"
    volume = None

    def __init__(self):
        self.attempts = 0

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
    eng._connection_lost = False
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
    assert eng._retry_at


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
    eng._tick(500.0)                                   # the new stream fails (DeadSession)
    assert eng._opts == before, "must return to the settings that worked"
    assert eng._applying_from is None and eng._retry_at
    assert any("Couldn't apply the new settings" in d.get("message", "") for k, d in eng.events if k == "status")
    assert eng.state == "casting"
