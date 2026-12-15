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
    for w in (widgets.ToggleSwitch(True), widgets.SegmentedControl(["a", "b", "c"], 1),
              widgets.StatusPill(), widgets.LevelMeter(lambda: [0.5] * 20), widgets.PrimaryButton("Start")):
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
