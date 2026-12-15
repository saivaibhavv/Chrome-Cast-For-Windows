"""The settings choosers (drop-ins for a combo box) and the Insights charts."""

import os

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from chromecast_audio.ui import theme

    theme.apply("dark")
    theme.load_fonts()
    return app


@pytest.fixture(autouse=True)
def calm(monkeypatch):
    from chromecast_audio.ui import motion

    monkeypatch.setattr(motion, "_reduced", True)


def fill(box, n=3):
    for i in range(n):
        box.addItem(f"Item {i}", f"help {i}")
    return box


@pytest.mark.parametrize("name", ["StepSlider", "ChoiceCards", "ChipGroup"])
def test_choosers_behave_like_a_combo_box(app, name):
    from chromecast_audio.ui import choices

    box = fill(getattr(choices, name)())
    seen, user = [], []
    box.currentIndexChanged.connect(seen.append)
    box.changed.connect(user.append)
    assert box.count() == 3 and box.currentIndex() == 0 and box.currentText() == "Item 0"
    box.setCurrentIndex(2)                       # programmatic: signals the index, not a user change
    assert box.currentIndex() == 2 and box.index == 2 and seen == [2] and user == []
    box._select(1)                               # a user change signals both
    assert seen == [2, 1] and user == [1]
    box.setCurrentIndex(9)                       # out of range is ignored
    assert box.currentIndex() == 1
    box.resize(420, box.sizeHint().height())
    box.grab()                                   # paints without error
    box.clear()
    assert box.count() == 0


def test_step_slider_snaps_to_the_nearest_stop(app):
    from chromecast_audio.ui.choices import StepSlider

    s = fill(StepSlider(), 5)
    s.resize(400, 60)
    assert s._nearest(s._x(3) + 4) == 3 and s._nearest(-50) == 0 and s._nearest(900) == 4


def test_chips_wrap_and_grow_taller_when_narrow(app):
    from chromecast_audio.ui.choices import ChipGroup

    c = fill(ChipGroup(), 8)
    assert c.heightForWidth(150) > c.heightForWidth(900)


def test_chart_keeps_a_rolling_window_and_reads_values_on_hover(app):
    from chromecast_audio.ui.charts import Chart

    c = Chart("area", points=10)
    c.resize(200, 60)
    got = []
    c.hovered.connect(got.append)
    for v in range(25):
        c.push(v)
    assert len(c.values) == 10 and c.values[-1] == 24
    c._hover = 199
    assert c._nearest() == 9
    c.grab()
    c.kind = "bars"
    c.grab()


def test_insights_feed_sets_badges_and_stability(app):
    from chromecast_audio.ui.charts import Insights, unit_level

    ins = Insights()
    ins.resize(480, 150)
    ins.feed(30, 0.5, 0)
    assert ins.latency.badge.text() == "Good" and ins.stability.value.text() == "Steady"
    ins.feed(400, 0.0, 3)
    assert ins.latency.badge.text() == "Slow" and ins.level.value.text() == "Silent"
    assert ins.stability.value.text() == "Recovering"
    ins.clear()
    assert ins.latency.chart.values == [] and ins.latency.value.text() == "—"
    assert unit_level(1.0) == 1.0 and unit_level(0.0) == 0.0
    ins.grab()
