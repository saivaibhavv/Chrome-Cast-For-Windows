from chromecast_audio import APP_NAME, COMPANY, __version__, autostart
from chromecast_audio.settings import DEFAULTS, Settings


def test_version_is_semver():
    parts = __version__.split(".")
    assert len(parts) == 3 and all(p.isdigit() for p in parts)


def test_metadata():
    assert APP_NAME == "Chromecast Audio" and COMPANY == "PiCode Development"


def test_startup_command_starts_in_tray():
    cmd = autostart.launch_command()
    assert cmd.endswith(" --tray") and cmd.startswith('"')


def test_settings_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(str(path))
    assert s["bitrate"] == DEFAULTS["bitrate"]
    s.update(delay_ms=400, unknown_key=1)
    again = Settings(str(path))
    assert again["delay_ms"] == 400 and again.get("unknown_key") is None


def test_settings_tolerates_corrupt_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not json")
    assert Settings(str(path))["delay_ms"] == DEFAULTS["delay_ms"]
