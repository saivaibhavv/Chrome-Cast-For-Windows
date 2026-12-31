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


def test_a_test_copy_never_takes_over_the_startup_entry(monkeypatch):
    from chromecast_audio import autostart

    written = []
    monkeypatch.setattr(autostart, "_current", lambda: '"C:\\Installed\\Chromecast Audio.exe" --tray')
    monkeypatch.setattr(autostart, "set_enabled", written.append)
    monkeypatch.setenv("CHROMECAST_AUDIO_HOME", "C:\\somewhere\\else")
    autostart.repair()
    assert written == []
    monkeypatch.delenv("CHROMECAST_AUDIO_HOME")
    autostart.repair()
    assert written == [True]


def test_settings_ignores_values_of_the_wrong_type(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"delay_ms": "soon", "update_checked": "x", "theme": 3, "pc_muted_away": [1], "silence_pc": 0,'
                    ' "window_geometry": 5, "speaker_name": "Office", "bitrate": 64000}')
    s = Settings(str(path))
    assert s["speaker_name"] == "Office" and s["bitrate"] == 64000
    for key in ("delay_ms", "update_checked", "theme", "pc_muted_away", "silence_pc", "window_geometry"):
        assert s[key] == DEFAULTS[key], key


def test_a_failed_cast_on_the_command_line_is_an_error(tmp_path, monkeypatch):
    import argparse

    import pytest

    from chromecast_audio import __main__ as cli
    from chromecast_audio import engine

    class FailingEngine:
        def __init__(self, _settings, on_update, remember):
            self.on_update, self.discovery = on_update, self

        def find(self, name):
            return argparse.Namespace(name=name, host="192.0.2.1", uuid="u")

        def start(self, *_a, **_k):
            self.on_update("error", message="Couldn't start")

        def __getattr__(self, _name):
            return lambda *a, **k: {}

    monkeypatch.setenv("CHROMECAST_AUDIO_HOME", str(tmp_path))
    monkeypatch.setattr(engine, "Engine", FailingEngine)
    args = argparse.Namespace(list=False, list_screens=False, list_sources=False, speaker="x", source=None, bitrate=192,
                              delay=200, silence_pc=False, screen=None, volume=None, seconds=None, debug=False)
    assert cli.run_cli(args) == 1
    assert cli.between(50, 1000)("200") == 200
    with pytest.raises(argparse.ArgumentTypeError):
        cli.between(50, 1000)("5000")


def test_every_package_is_in_the_wheel():
    import pathlib
    import re

    root = pathlib.Path(__file__).parent.parent
    listed = re.search(r"^packages = \[(.*)\]", (root / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    for init in (root / "chromecast_audio").rglob("__init__.py"):
        name = ".".join(init.parent.relative_to(root).parts)
        assert f'"{name}"' in listed, name
