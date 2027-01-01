"""The main window with the kit components: it is driven through its states with the system calls stubbed out."""

import os
import types

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
QtCore = pytest.importorskip("PySide6.QtCore")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def speaker(name, uuid, group=False):
    return types.SimpleNamespace(name=name, uuid=uuid, label=name + (" (group)" if group else ""), is_group=group)


@pytest.fixture
def win(app, monkeypatch, tmp_path):
    """A MainWindow that never touches the registry, the network or the audio devices."""
    monkeypatch.setenv("CHROMECAST_AUDIO_HOME", str(tmp_path))
    monkeypatch.setenv("CHROMECAST_AUDIO_REDUCED_MOTION", "1")
    monkeypatch.setenv("CHROMECAST_AUDIO_NO_UPDATE", "1")     # never reach for the network from a test
    from chromecast_audio import autostart, gui
    from chromecast_audio.engine import Engine
    from chromecast_audio.ui import motion, theme

    monkeypatch.setattr(motion, "_reduced", True)
    monkeypatch.setattr(Engine, "start_discovery", lambda self: None)
    monkeypatch.setattr(Engine, "shutdown", lambda self: None)
    monkeypatch.setattr(autostart, "repair", lambda: None)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(gui, "promote_tray_icon", lambda: None)
    monkeypatch.setattr(gui, "list_output_devices", lambda: ("Speakers", ["Speakers", "Headphones"]))
    monkeypatch.setattr(gui, "list_source_infos", lambda: [])
    theme.apply("dark")
    theme.load_fonts()
    app.setStyleSheet(theme.stylesheet())
    w = gui.MainWindow(gui.Bridge(), start_hidden=True)
    w.engine.speakers = lambda: []
    yield w
    w.quitting = True
    w.tray.hide()
    w.close()
    w.deleteLater()                                          # or every later restyle redraws the old windows too
    app.sendPostedEvents(w, QtCore.QEvent.Type.DeferredDelete)


def test_no_speakers_shows_the_empty_card_not_a_switcher(win):
    win._update_speakers()
    assert win.empty.isHidden() is False and win.speaker_row.isHidden() is True
    assert win.speaker_box.count() == 0                      # no fake "Searching..." row any more
    assert not win.cast_btn.isEnabled()


def test_found_speakers_fill_the_switcher_with_subtitles(win):
    from chromecast_audio.ui.kit import SpeakerSelect

    win.engine.speakers = lambda: [speaker("Living Room", "a"), speaker("Whole home", "b", group=True)]
    win._update_speakers()
    assert win.empty.isHidden() and not win.speaker_row.isHidden()
    box = win.speaker_box
    assert box.count() == 2
    assert box.itemData(0, SpeakerSelect.SUB_ROLE) == "Cast speaker"
    assert box.itemData(1, SpeakerSelect.SUB_ROLE) == "Speaker group"
    assert box.itemData(1, SpeakerSelect.GROUP_ROLE) is True
    assert win.cast_btn.isEnabled() and win.selected_speaker().name == "Living Room"
    assert "Living Room" in win.activity.detail.text()


def test_casting_runs_the_clock_and_idle_stops_it(win):
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    win._on_event("state", {"state": "casting", "message": "Casting to Living Room"})
    assert win.state == "casting" and win.cast_started is not None and win._elapsed.isActive()
    assert win.status.text() == "Casting to Living Room"
    assert win.pill.state == "casting" and win.activity.state == "casting"
    win.cast_started -= 3725                                      # an hour, two minutes, five seconds
    win._tick_elapsed()
    assert win.activity.value.text() == "1:02:05" and not win.activity.value.isHidden()
    win._on_event("state", {"state": "idle", "message": "Stopped"})
    assert win.cast_started is None and not win._elapsed.isActive() and win.activity.value.isHidden()


def test_changes_while_casting_report_applying_then_applied(win):
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    sent = []
    win.engine.update = lambda **kw: sent.append(kw)
    win._on_event("state", {"state": "casting", "message": "Casting"})
    win.delay_seg._select(2)
    assert win.activity.detail.text() == "Applying changes…"      # Save State: saving
    win._apply_live()
    assert sent and "Changes applied" in win.activity.detail.text()
    win.activity._show_detail()                                    # the line goes back after a moment
    assert "Living Room" in win.activity.detail.text()


def test_an_error_tints_the_activity_and_the_alert_folds_open_and_shut(win):
    win._on_event("error", {"message": "The speaker didn't answer."})
    assert win.pill.state == "error" and win.activity.state == "error"
    assert win.status.property("role") == "error" and win.status_is_error
    win._on_event("firewall", {"show": True})
    assert win.banner_open and not win.banner.isHidden()
    win._on_event("firewall", {"show": False})
    assert not win.banner_open and win.banner.isHidden()


def test_advanced_accordion_opens_and_shuts_with_its_chevron(win):
    assert win.advanced.isHidden() and not win.advanced_open
    win.advanced_btn.click()
    assert win.advanced_open and not win.advanced.isHidden() and win.advanced_btn._angle == 180.0
    win.advanced_btn.click()
    assert not win.advanced_open and win.advanced.isHidden() and win.advanced_btn._angle == 0.0


def test_window_renders_in_both_layouts_and_themes(win):
    from chromecast_audio.ui import theme

    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    for mode in ("dark", "light"):
        theme.apply(mode)
        for width in (420, 540, 1000):
            win.resize(width, 900)
            win.show()
            pm = win.grab()
            assert not pm.isNull() and pm.width() >= width - 1
    theme.apply("dark")


def test_clicking_the_settings_controls_drives_what_is_cast(app, win):
    """Real mouse clicks on the tabs, chips, cards and the quality slider end up in the cast options."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    def click(widget, x, y=None):
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPoint(int(x), int(y if y is not None else widget.height() / 2)))

    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    win.resize(540, 900)
    win.show()
    app.processEvents()
    assert win.c2.isVisible() and not win.c4.isVisible()            # Audio first
    click(win.tabs_seg, win.tabs_seg.width() * 0.5)                 # the Screen tab
    app.processEvents()
    assert win.pages.index == 1 and win.c4.isVisible() and not win.c2.isVisible()
    win.screen_switch.setChecked(True)
    chips = win.screen_height_box
    rects, _ = chips._layout(chips.width())
    click(chips, *rects[[item[0] for item in chips.items].index("1080p")].center().toTuple())
    assert win.settings["screen_height"] == 1080 and chips.currentText() == "1080p"
    click(win.fit_box, win.fit_box._card(2).center().x())           # the Stretch card
    assert win.settings["screen_fit"] == "stretch"
    opts = win._screen_options()
    assert opts.height == 1080 and opts.fit == "stretch"
    click(win.tabs_seg, win.tabs_seg.width() * 0.17)                # back to Audio
    app.processEvents()
    assert win.c2.isVisible()
    click(win.quality_box, 0, 30)                                   # the far left stop: the weakest Wi-Fi setting
    click(win.delay_seg, win.delay_seg._card(2).center().x())       # Steady
    started = []
    win.engine.start = lambda *a, **kw: started.append((a, kw))
    win._start()
    (args, _kw), = started
    assert args[2] == 32000 and args[3] == 400                      # bitrate, delay
    assert "Very weak" in win.quality_box.currentText() and "32 kbps" in win.activity.detail.text()


def test_sizes_taller_than_the_screen_say_what_is_sent(win, monkeypatch):
    from chromecast_audio import gui

    monkeypatch.setattr(gui, "screen_height_limit", lambda: 768)
    win._sync_height_help()
    help_for = {title: sub for title, sub, _picture in win.screen_height_box.items}
    assert "768p" in help_for["1080p"] and "768p" in help_for["4K"] and "768p" not in help_for["720p"]
    win.limits_switch.setChecked(True)                              # sent as chosen
    assert not any("768p" in sub for _title, sub, _picture in win.screen_height_box.items)


def test_casting_opens_the_insights_and_feeds_them_each_second(win):
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    assert win.insights.isHidden() and not win._stats.isActive()
    win._on_event("state", {"state": "casting", "message": "Casting"})
    assert not win.insights.isHidden() and win._stats.isActive()
    win.engine.stats = lambda: {"rtt_ms": 42.0, "dropped": 0, "retransmits": 1}
    win.engine.levels.extend([0.2, 0.4])
    win._sample_stats()
    win.engine.stats = lambda: {"rtt_ms": 44.0, "dropped": 0, "retransmits": 4}
    win._sample_stats()
    assert win.insights.latency.chart.values == [42.0, 44.0]
    assert win.insights.stability.chart.values == [0, 3]              # per second, not the running total
    win.engine.stats = lambda: {}                                     # nothing yet from a stream that just ended
    win._sample_stats()
    win._on_event("state", {"state": "idle", "message": "Stopped"})
    assert win.insights.isHidden() and not win._stats.isActive()


def test_the_hero_stacks_the_volume_under_the_button_when_narrow(app, win):
    win.resize(400, 800)
    win.show()
    app.processEvents()
    assert win.slider.y() > win.cast_btn.y() + win.cast_btn.height() - 4 and win.cast_btn.width() > 300
    win.resize(540, 800)
    app.processEvents()
    assert abs(win.slider.y() - win.cast_btn.y()) < win.cast_btn.height() and win.cast_btn.width() == 168


# ----------------------------------------------------------------------------------------------- updates
def staged(win, tmp_path, version="9.9.9", kind="installer"):
    """Pretend an update has been found and downloaded; returns the list of apply() calls."""
    from chromecast_audio import updater as u

    pkg = tmp_path / f"{version}-ChromecastAudio-x64-setup.exe"
    pkg.write_bytes(b"x")
    rel = u.Release(version=version, notes="", page=u.RELEASES_PAGE, asset_name=pkg.name,
                    asset_url=u.DOWNLOAD_PREFIX + "a", sums_url=u.DOWNLOAD_PREFIX + "b")
    win.updater.kind, win.updater.release, win.updater.path = kind, rel, str(pkg)
    calls = []
    win.updater.apply = lambda **kw: calls.append(kw) or True
    win.quit = lambda: calls.append("quit")
    return rel, calls


def test_a_found_update_downloads_then_asks_for_a_restart(win, tmp_path):
    rel, calls = staged(win, tmp_path)
    win.show()
    win._on_event("update", {"stage": "available", "release": rel})
    assert win.update_banner.title.text() == "Version 9.9.9 is available"
    assert not win.update_btn.isEnabled() and "Downloading" in win.update_btn.text()
    win._on_event("update", {"stage": "downloading", "progress": 0.42})
    assert "42%" in win.update_banner.text.text()
    win._on_event("update", {"stage": "ready", "release": rel, "path": win.updater.path})
    assert win.update_btn.text() == "Restart to update" and win.update_btn.isEnabled()
    assert win.update_banner.title.text() == "Version 9.9.9 is ready"
    assert calls == []                                       # someone is looking at the window: it asks first
    win.update_btn.click()
    assert calls[0]["relaunch"] is True and calls[-1] == "quit"
    assert win.settings["update_tried"] == "9.9.9"


def test_an_update_installs_by_itself_when_the_app_sits_hidden_and_idle(win, tmp_path):
    rel, calls = staged(win, tmp_path)
    assert not win.isVisible() and win.state == "idle"
    win._on_event("update", {"stage": "ready", "release": rel, "path": win.updater.path})
    assert calls[0]["relaunch"] is True and calls[0]["tray"] is True and calls[-1] == "quit"


def test_an_update_waits_while_casting_and_goes_in_when_it_stops(win, tmp_path):
    rel, calls = staged(win, tmp_path)
    win._on_event("state", {"state": "casting", "message": "Casting"})
    win._on_event("update", {"stage": "ready", "release": rel, "path": win.updater.path})
    assert calls == []
    win._on_event("state", {"state": "idle", "message": "Stopped"})
    assert calls and calls[-1] == "quit"


def test_automatic_updates_off_never_install_without_a_click(win, tmp_path):
    rel, calls = staged(win, tmp_path)
    win.update_switch.setChecked(False)
    assert win.settings["auto_update"] is False
    win._on_event("update", {"stage": "available", "release": rel})
    assert win.update_btn.text() == "Update now" and win.update_btn.isEnabled()
    win._on_event("update", {"stage": "ready", "release": rel, "path": win.updater.path})
    assert calls == []


def test_an_update_that_already_failed_is_not_retried_in_a_loop(win, tmp_path):
    rel, calls = staged(win, tmp_path)
    win.settings.update(update_tried="9.9.9")
    win._on_event("update", {"stage": "ready", "release": rel, "path": win.updater.path})
    assert calls == []                                       # only the Restart button can try again


def test_closing_the_app_installs_a_waiting_update_without_reopening(win, tmp_path, monkeypatch):
    from chromecast_audio import gui

    monkeypatch.delenv("CHROMECAST_AUDIO_NO_UPDATE")
    rel, calls = staged(win, tmp_path)
    del win.quit
    win.engine.shutdown = lambda: None
    gui.MainWindow.quit(win)
    assert calls[0]["relaunch"] is False


def test_a_copy_that_cannot_update_itself_points_to_the_download_page(win, tmp_path, monkeypatch):
    import webbrowser

    rel, calls = staged(win, tmp_path, kind="manual")
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    win._on_event("update", {"stage": "available", "release": rel})
    assert win.update_btn.text() == "Open download page"
    win.update_btn.click()
    assert opened == [rel.page] and calls == []


def test_the_check_now_row_reports_the_result_and_errors(win):
    win.manual_check = True
    win._on_event("update", {"stage": "checking"})
    assert not win.update_check_btn.isEnabled() and win.update_row.desc.text() == "Checking…"
    win._on_event("update", {"stage": "current", "release": None})
    assert win.update_check_btn.isEnabled() and "latest" in win.update_row.desc.text()
    win._on_event("update", {"stage": "error", "message": "Couldn't reach GitHub."})
    assert win.update_row.desc.text() == "Couldn't reach GitHub."


def test_auto_cast_waits_for_a_late_speaker_and_retries_a_failed_start(win, monkeypatch):
    from chromecast_audio import gui

    starts, timers = [], []
    monkeypatch.setattr(win.engine, "start", lambda *a, **k: starts.append(a[0]))
    monkeypatch.setattr(gui.QTimer, "singleShot", lambda ms, fn: timers.append(fn))
    win.settings.update(speaker_uuid="a")
    win.autocast_switch.setChecked(True)
    win.autocast_until -= 60                                  # a minute after sign-in: Wi-Fi was slow
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    assert starts == ["a"]
    win._on_event("state", {"state": "starting", "message": "Connecting"})
    win._on_event("state", {"state": "idle", "message": "Couldn't start"})
    for fn in list(timers):
        fn()
    assert starts == ["a", "a"], "a failed automatic start is tried again"
    win._on_event("state", {"state": "casting", "message": "Casting"})
    win._on_event("state", {"state": "idle", "message": "Stopped"})
    win._update_speakers()
    assert starts == ["a", "a"], "but never after it worked once"


def test_auto_cast_stands_back_once_the_user_acts(win, monkeypatch):
    starts = []
    monkeypatch.setattr(win.engine, "start", lambda *a, **k: starts.append(a[0]))
    win.settings.update(speaker_uuid="b")
    win.autocast_switch.setChecked(True)
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    win.select_speaker("a")
    win.engine.speakers = lambda: [speaker("Living Room", "a"), speaker("Office", "b")]
    win._update_speakers()
    assert starts == []


def test_screen_options_stay_usable_when_switched_on_while_casting(win):
    win.engine.speakers = lambda: [speaker("Living Room", "a")]
    win._update_speakers()
    win._on_event("state", {"state": "casting", "message": "Casting"})
    win.screen_switch.setChecked(True)
    assert all(box.isEnabledTo(win) for box in win.screen_boxes)


def test_the_theme_can_be_switched_while_the_app_runs(win, monkeypatch):
    from chromecast_audio.ui import theme

    windows = {"light": False}
    monkeypatch.delenv("CHROMECAST_AUDIO_THEME", raising=False)
    monkeypatch.setattr(theme, "windows_prefers_light", lambda: windows["light"])
    assert win.settings["theme"] == "system" and win.theme_box.currentIndex() == 0

    win.theme_box._select(1)                                 # Light, on a dark Windows
    assert theme.MODE == "light" and win.settings["theme"] == "light"
    assert theme.PALETTES["light"]["BG"] in QtWidgets.QApplication.instance().styleSheet()
    win.theme_box._select(2)
    assert theme.MODE == "dark" and win.settings["theme"] == "dark"

    windows["light"] = True                                  # Windows changes: a fixed choice stays put...
    win.sync_theme()
    assert theme.MODE == "dark"
    win.theme_box._select(0)                                 # ...and System follows it, now and later
    assert theme.MODE == "light" and win.settings["theme"] == "system"
    windows["light"] = False
    win.sync_theme()
    assert theme.MODE == "dark"


def test_switching_the_theme_leaves_nothing_behind_in_the_old_colours(win, monkeypatch):
    """A window switched to light must look exactly like one that started light."""
    from chromecast_audio import gui
    from chromecast_audio.ui import theme

    def picture(w):
        w.resize(700, 1100)
        w.show()                                             # a window that was never shown is not laid out fully
        w._show_banner(True)
        w._on_event("state", {"state": "error", "message": "The speaker isn't answering"})
        w.insights.show()
        w.insights.stability.set_badge("3 resent", "warn")
        shots = []
        for page in range(3):
            w.pages.set_index(page, animate=False)
            for _ in range(5):                               # let the layout settle
                QtWidgets.QApplication.processEvents()
            shots.append(w.grab().toImage())
        return shots

    dark = picture(win)
    win.theme_box._select(1)
    switched = picture(win)
    other = gui.MainWindow(gui.Bridge(), start_hidden=True)
    other.engine.speakers = lambda: []
    try:
        fresh = picture(other)
    finally:
        other.quitting = True
        other.tray.hide()
        other.close()
        theme.use("dark")
    assert all(a != b for a, b in zip(dark, switched, strict=True))
    assert all(a == b for a, b in zip(switched, fresh, strict=True))


def test_showing_the_startup_setting_does_not_rewrite_it(win, monkeypatch):
    from chromecast_audio import autostart

    state, written = {"on": True}, []
    monkeypatch.setattr(autostart, "is_enabled", lambda: state["on"])
    monkeypatch.setattr(autostart, "set_enabled", lambda on: (written.append(on), state.update(on=on)))
    win.startup_switch.setChecked(True)                      # as at launch, with the setting already on
    assert written == []
    win.startup_switch.click()
    assert written == [False] and state["on"] is False


@pytest.mark.parametrize("exists", [True, False])            # minimised (not listed, but there), or closed
def test_changing_a_setting_never_swaps_a_missing_window_for_the_whole_screen(win, monkeypatch, exists):
    from chromecast_audio import gui
    from chromecast_audio.screen import SourceInfo

    monkeypatch.setattr(gui, "list_source_infos", lambda: [
        SourceInfo("display:primary", "display", "Mirror main display", "1920x1080", (0, 0, 1920, 1080))])
    monkeypatch.setattr(gui, "window_exists", lambda _spec: exists)
    win.screen_switch.setChecked(True)
    win.screen_source = "window:1234"
    assert win._screen_options().source == "window:1234"
    assert ("closed" in win.screen_source_btn._full) is not exists


def test_opening_the_window_looks_for_a_new_version(win, monkeypatch):
    import time

    checks = []
    monkeypatch.delenv("CHROMECAST_AUDIO_NO_UPDATE")
    monkeypatch.setattr(win.updater, "check", lambda download: checks.append(download))
    win.settings.update(update_checked=time.time() - 3600)   # an hour ago: not due in the background...
    win._auto_check()
    assert checks == []
    win.show_window()                                        # ...but someone is looking now
    assert checks == [True]
    win.settings.update(update_checked=time.time() - 60)     # just checked: leave GitHub alone
    win.show_window()
    assert checks == [True]
    win.settings.update(update_checked=0.0, auto_update=False)
    win.update_switch.blockSignals(True)
    win.update_switch.setChecked(False)                      # turned off: never on its own
    win.show_window()
    assert checks == [True]


def test_the_speaker_being_cast_to_stays_selected_when_it_leaves_the_network(win):
    from chromecast_audio.caster import Speaker

    office = Speaker("u1", "Office", "m", "192.0.2.1", 8009, False)
    kitchen = Speaker("u2", "Kitchen", "m", "192.0.2.2", 8009, False)
    win.engine.speakers = lambda: [kitchen, office]
    win._update_speakers()
    win.speaker_box.setCurrentIndex(1)
    win.state = "casting"
    for left in ([kitchen], []):
        win.engine.speakers = lambda left=left: left
        win._update_speakers()
        assert win.speaker_name == "Office"
    win.state = "idle"
    win.engine.speakers = lambda: [kitchen]
    win._update_speakers()
    assert [s.name for s in win.speakers] == ["Kitchen"]


def test_audio_choices_are_saved_when_made_and_searching_waits_for_the_cast_to_end(win):
    win.state = "casting"
    win._apply_timer.setInterval(10**6)                      # only the saving matters here
    win.quality_box._select(0)
    win.delay_seg._select(2)
    win.source_box.setCurrentIndex(2)
    win.source_box.activated.emit(2)
    assert (win.settings["bitrate"], win.settings["delay_ms"], win.settings["source"]) == (32000, 400, "Headphones")
    win._load_sources()
    assert win.settings["source"] == "Headphones" and win.source_box.currentIndex() == 2
    searched = []
    win.engine.refresh_speakers = lambda: searched.append(1)
    win._refresh()
    win.state = "idle"
    win._refresh()
    assert searched == [1]


def test_a_wrong_clock_does_not_stop_update_checks(win, monkeypatch):
    import time

    monkeypatch.delenv("CHROMECAST_AUDIO_NO_UPDATE")
    checks = []
    win.updater.check = lambda download: checks.append(download)
    win.update_switch.blockSignals(True)
    win.update_switch.setChecked(True)
    win.settings.update(update_checked=time.time() + 10**8)      # checked "in three years"
    win._auto_check()
    assert checks == [True]


def test_show_whats_playing_is_saved_and_sent_to_the_engine(win, monkeypatch):
    sent = []
    monkeypatch.setattr(win.engine, "start", lambda *a, **k: sent.append(k["now_playing"]))
    monkeypatch.setattr(win.engine, "update", lambda **k: sent.append(k["now_playing"]))
    win.engine.speakers = lambda: [speaker("TV", "a")]
    win._update_speakers()
    win._start()
    win._on_event("state", {"state": "casting", "message": "Casting"})
    win.playing_switch.setChecked(False)
    assert win.settings["now_playing"] is False and win._apply_timer.isActive()
    win._apply_live()
    assert sent == [True, False]


def test_the_look_on_the_tv_is_saved_and_changes_at_once(win):
    assert win.now_playing.style == "poster" and win.engine.card is win.now_playing
    win.style_box.setCurrentIndex(2)
    assert win.settings["now_playing_style"] == win.now_playing.style == "pulse"
    win.playing_switch.setChecked(False)
    assert not win.style_box.isEnabled()
    win.playing_switch.setChecked(True)
    assert win.style_box.isEnabled()


def test_covers_are_looked_up_online_only_if_allowed(win):
    finder = win.now_playing.watcher.finder
    assert finder.allowed is win.settings["find_covers"] is True
    win.covers_switch.setChecked(False)
    assert finder.allowed is win.settings["find_covers"] is False
