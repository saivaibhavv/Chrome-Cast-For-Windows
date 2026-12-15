"""UI smoke tests: every icon the app references exists, and widgets paint in both themes."""

import glob
import os
import re

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_all_referenced_icons_exist(app):
    import qtawesome as qta

    names = set()
    for f in glob.glob("chromecast_audio/**/*.py", recursive=True):
        names |= set(re.findall(r'"(ph\.[a-z0-9-]+)"', open(f, encoding="utf-8").read()))
    missing = []
    for n in sorted(names):
        try:
            qta.icon(n)
        except Exception:
            missing.append(n)
    assert names and not missing, missing


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_widgets_render(app, mode):
    from PySide6.QtGui import QPixmap

    from chromecast_audio.ui import theme, widgets

    theme.apply(mode)
    theme.load_fonts()
    assert theme.stylesheet()
    stop = widgets.PrimaryButton("Stop")
    stop.set_variant("stop", "Stop casting", "ph.stop-fill")
    live = widgets.StatusPill()
    live.set_state("casting")
    live.set_level(0.7)
    slider = widgets.VolumeSlider()
    slider.setRange(0, 100)
    slider.setValue(62)
    off = widgets.PrimaryButton("Start")
    off.setEnabled(False)
    for w in (widgets.ToggleSwitch(True), widgets.ToggleSwitch(False), widgets.SegmentedControl(["a", "b", "c"], 1),
              widgets.StatusPill(), live, widgets.LevelMeter(lambda: [0.5] * 20), widgets.PrimaryButton("Start"),
              stop, off, widgets.IconButton("ph.arrows-clockwise"), slider):
        w.resize(w.sizeHint())
        pm = QPixmap(w.size())
        w.render(pm)
        assert not pm.isNull()
    seg = widgets.SegmentedControl(["a", "b", "c"], 0)
    seen = []
    seg.changed.connect(seen.append)
    seg._select(2)
    assert seg.index == 2 and seen == [2]


def test_source_picker_lists_every_source_and_returns_the_choice(app, monkeypatch):
    from chromecast_audio import screen
    from chromecast_audio.ui import source_picker, theme

    theme.apply("dark")
    infos = [
        screen.SourceInfo("display:primary", "display", "Mirror main display", "1366×768", (0, 0, 1366, 768)),
        screen.SourceInfo("window:99", "window", "A very long window title " * 6, "code.exe", (0, 0, 800, 600), 99),
    ]
    monkeypatch.setattr(screen, "list_source_infos", lambda: infos)
    dialog = source_picker.SourcePicker(None, current="window:99")
    assert set(dialog.tiles) == {"display:primary", "window:99"}
    assert dialog.tiles["window:99"].property("current") is True
    assert dialog.tiles["display:primary"].property("current") is False
    assert "…" in dialog.tiles["window:99"].text().split("\n")[0]          # long titles are shortened
    assert not dialog.tiles["display:primary"].icon().isNull()
    dialog.tiles["display:primary"].click()
    assert dialog.chosen == "display:primary" and dialog.result() == 1


def test_volume_slider_jumps_to_the_clicked_spot(app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from chromecast_audio.ui import widgets

    slider = widgets.VolumeSlider()
    slider.setRange(0, 100)
    slider.resize(300, 28)
    slider.show()
    seen = []
    slider.valueChanged.connect(seen.append)
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width() // 2, 14))
    assert 45 <= slider.value() <= 55 and seen
    QTest.keyClick(slider, Qt.Key.Key_Right)
    assert slider.value() > 50
    slider.close()


def test_meter_publishes_its_level_for_the_status_glow(app):
    from chromecast_audio.ui import widgets

    meter = widgets.LevelMeter(lambda: [0.5] * 40)
    levels = []
    meter.level.connect(levels.append)
    meter._tick()
    assert levels and 0 < levels[-1] <= 1


def test_refresh_button_spins_once_and_reduced_motion_skips_it(app, monkeypatch):
    from chromecast_audio.ui import motion, widgets

    monkeypatch.setattr(motion, "_reduced", False)
    btn = widgets.IconButton("ph.arrows-clockwise")
    btn.spin()
    assert btn._spin.state().name == "Running"
    btn._spin.stop()
    monkeypatch.setattr(motion, "_reduced", True)
    btn.spin()
    assert btn._spin.state().name != "Running"
