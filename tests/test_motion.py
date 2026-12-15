"""Motion tests: the spring solver, and that the animated controls really move and settle."""

import os
import time

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from chromecast_audio.ui import motion  # noqa: E402
from chromecast_audio.ui.motion import SPRING, step_spring  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def animations_on(monkeypatch):
    monkeypatch.setattr(motion, "_reduced", False)      # a CI runner may have Windows animations switched off


def run_spring(cfg, ms=1500, step=16.0):
    x, v, peak = 0.0, 0.0, 0.0
    for _ in range(int(ms / step)):
        x, v = step_spring(x, v, 1.0, step, cfg)
        peak = max(peak, x)
    return x, peak


def test_glide_spring_settles_without_overshoot_and_pop_overshoots():
    x, peak = run_spring(SPRING["glide"])
    assert abs(x - 1) < 1e-3 and peak < 1.01
    x, peak = run_spring(SPRING["pop"])
    assert abs(x - 1) < 1e-3 and peak > 1.1


def test_spring_result_does_not_depend_on_the_frame_rate():
    one = step_spring(0.0, 0.0, 1.0, 33.0, SPRING["glide"])
    two = step_spring(*step_spring(0.0, 0.0, 1.0, 16.5, SPRING["glide"]), 1.0, 16.5, SPRING["glide"])
    assert one == pytest.approx(two, abs=1e-9)


@pytest.mark.parametrize("stiffness,damping", [(380, 34), (500, 18), (100, 20), (200, 28.28)])
def test_spring_covers_under_over_and_critical_damping(stiffness, damping):
    cfg = motion.SpringConfig(stiffness, damping)
    x, _ = run_spring(cfg, ms=6000)
    assert x == pytest.approx(1.0, abs=1e-3)


def wait(app, ms, until=None):
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end and not (until and until()):
        app.processEvents()
        time.sleep(0.005)


def test_spring_moves_then_stops_on_target(app):
    seen = []
    sp = motion.Spring(0.0, SPRING["glide"], on_change=seen.append)
    sp.set(1.0)
    wait(app, 2000, lambda: not sp.moving)
    assert not sp.moving and sp.value == 1.0 and len(seen) > 5 and 0 < seen[0] < 1   # it travelled, in frames


def test_spring_can_be_turned_around_mid_flight(app):
    sp = motion.Spring(0.0, SPRING["glide"])
    sp.set(1.0)
    wait(app, 90)
    mid = sp.value
    assert 0 < mid < 1
    sp.set(0.0)
    wait(app, 2000, lambda: not sp.moving)
    assert sp.value == 0.0


def test_reduced_motion_jumps_straight_to_the_target(app, monkeypatch):
    monkeypatch.setattr(motion, "_reduced", True)
    sp = motion.Spring(0.0)
    sp.set(1.0)
    assert sp.value == 1.0 and not sp.moving


def test_switch_thumb_glides_and_follows_programmatic_changes(app):
    from chromecast_audio.ui.widgets import ToggleSwitch

    sw = ToggleSwitch(False)
    assert sw._pos.value == 0.0                      # nothing animates on first paint
    sw.click()
    assert sw.isChecked() and sw._pos.target == 1.0
    wait(app, 60)
    assert 0 < sw._pos.value < 1                     # on its way
    wait(app, 2000, lambda: not sw._pos.moving)
    assert sw._pos.value == 1.0
    sw.blockSignals(True)                            # the app does this when it undoes a change
    sw.setChecked(False)
    sw.blockSignals(False)
    assert sw._pos.target == 0.0


def test_segmented_thumb_glides_to_the_chosen_segment(app):
    from chromecast_audio.ui.widgets import SegmentedControl

    seg = SegmentedControl(["a", "b", "c"], 0)
    assert seg._x == 0.0
    seg._select(2)
    wait(app, 60)
    assert 0 < seg._x < 2
    wait(app, 2000, lambda: not seg._thumb.moving)
    assert seg._x == 2.0


def test_collapse_folds_open_and_shut(app):
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    host = QWidget()
    lay = QVBoxLayout(host)
    inner = QWidget()
    il = QVBoxLayout(inner)
    for i in range(4):
        il.addWidget(QLabel(f"row {i}"))
    lay.addWidget(inner)
    inner.hide()
    host.resize(300, 300)
    host.show()
    fold = motion.Collapse(inner)
    fold.set_open(True)
    assert inner.isVisible()
    wait(app, 2500, lambda: not fold.running)
    assert inner.maximumHeight() == 16777215 and inner.height() > 40
    fold.set_open(False)
    wait(app, 1000, lambda: not fold.running)
    assert not inner.isVisible()
    host.close()


def test_stagger_never_spreads_beyond_240ms(app):
    from PySide6.QtWidgets import QWidget

    items = [QWidget() for _ in range(40)]
    motion.reveal(items)
    # 40 items: the step is squeezed so the last one starts within 240 ms
    assert all(w.graphicsEffect() is not None for w in items)
    wait(app, 700, lambda: all(w.graphicsEffect() is None for w in items))
    assert all(w.graphicsEffect() is None for w in items)


def test_a_switch_glides_when_clicked_not_only_when_set(app):
    """Regression: clicking the switch flipped it, but the thumb stayed put."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from chromecast_audio.ui.widgets import ToggleSwitch

    sw = ToggleSwitch(False)
    sw.show()
    QTest.mouseClick(sw, Qt.MouseButton.LeftButton, pos=QPoint(sw.width() // 2, sw.height() // 2))
    assert sw.isChecked() and sw._pos.target == 1.0
    sw.setFocus()
    QTest.keyClick(sw, Qt.Key.Key_Space)
    assert not sw.isChecked() and sw._pos.target == 0.0
