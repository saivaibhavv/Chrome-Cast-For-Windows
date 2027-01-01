"""The app window and system-tray icon (Qt / PySide6)."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import webbrowser
import zlib

import qtawesome as qta
from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, COMPANY, MORE_APPS_URL, REPO_URL, __version__, autostart, resource_path
from . import updater as updates
from .capture import list_output_devices
from .engine import BITRATES, DELAYS, Engine, allow_through_firewall
from .screen import (
    FIT_MODES,
    SCREEN_BITRATES,
    SCREEN_CODECS,
    SCREEN_FPS_CHOICES,
    SCREEN_HEIGHTS,
    SCREEN_MARGINS,
    ScreenOptions,
    list_source_infos,
    screen_height_limit,
    window_exists,
)
from .settings import Settings
from .ui import motion, theme
from .ui.charts import Insights, unit_level
from .ui.choices import ChipGroup, ChoiceCards, StepSlider, card_picture, fit_picture
from .ui.kit import (
    AccordionTrigger,
    Alert,
    Empty,
    FadeStack,
    LiveActivity,
    SpeakerSelect,
    cover_colors,
    desc_label,
    field,
    split_label,
)
from .ui.motion import Collapse
from .ui.now_playing_card import NowPlayingCard
from .ui.source_picker import SourcePicker
from .ui.widgets import (
    ChipButton,
    Combo,
    IconButton,
    PrimaryButton,
    SegmentedControl,
    SettingRow,
    ToggleSwitch,
    VolumeSlider,
    card,
    divider,
)

log = logging.getLogger(__name__)

W = QFont.Weight

THEMES = ("system", "light", "dark")
AUTOCAST_FOR = 600.0             # "Cast when the app opens" waits this long for the speaker to show up
AUTOCAST_RETRY_MS = 10_000       # ...and tries again this long after a failed start
AUTOCAST_TRIES = 6


def icon(name: str, color: str | None = None) -> QIcon:
    """Phosphor icon in a theme colour. An unknown name falls back to a neutral
    glyph instead of raising, so an icon can never break a state update."""
    kwargs = dict(color=color or theme.TEXT_2, color_disabled=theme.TEXT_3)
    try:
        return qta.icon(name, **kwargs)
    except Exception:
        log.warning("Unknown icon %r", name)
        return qta.icon("ph.info", **kwargs)


class SourceField(QPushButton):
    """Looks like a drop-down, shows the chosen display or window, and opens the picker when clicked."""

    def __init__(self):
        super().__init__()
        self.setProperty("variant", "field")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 10, 0)
        lay.setSpacing(8)
        self._icon = QLabel()
        self._icon.setFixedSize(16, 16)
        self._text = QLabel()
        self._text.setMinimumWidth(0)
        self._text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._chevron = QLabel()
        for w in (self._icon, self._text, self._chevron):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self._icon)
        lay.addWidget(self._text, 1)
        lay.addWidget(self._chevron)
        self._full = ""
        self._glyph = "ph.monitor"
        self.retheme()

    def retheme(self) -> None:
        self._icon.setPixmap(icon(self._glyph, theme.TEXT_2).pixmap(16, 16))
        self._chevron.setPixmap(icon("ph.caret-down", theme.TEXT_3).pixmap(12, 12))

    def set_source(self, icon_name: str, text: str) -> None:
        self._glyph = icon_name
        self.retheme()
        self._full = text
        self.setToolTip(text)
        self._elide()

    def _elide(self) -> None:
        width = max(self._text.width(), 60)
        self._text.setText(QFontMetrics(self._text.font()).elidedText(self._full, Qt.TextElideMode.ElideRight, width))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._elide()


class Bridge(QObject):
    """Carries engine / OS-thread events onto the Qt thread."""
    event = Signal(str, object)


class MainWindow(QWidget):
    def __init__(self, bridge: Bridge, start_hidden: bool):
        super().__init__()
        self.bridge = bridge
        self.settings = Settings()
        self.now_playing = NowPlayingCard(self.settings["now_playing_style"])
        self.now_playing.watcher.finder.allowed = bool(self.settings["find_covers"])
        self.engine = Engine(self.settings, lambda kind, **data: bridge.event.emit(kind, data), card=self.now_playing)
        bridge.event.connect(self._on_event)
        self.updater = updates.Updater(lambda stage, **d: bridge.event.emit("update", {"stage": stage, **d}))
        self.update_stage = ""
        self.manual_check = False
        self.apply_when_ready = False
        self.update_launched = False

        self.speakers: list = []
        self.sources: list[str] = [""]
        self.state = "idle"
        self.volume = 50
        self.volume_touched = 0.0
        self.autostart_done = False         # auto-cast has happened, or the user took over
        self.autocast_until = time.monotonic() + AUTOCAST_FOR
        self.autocast_tries = 0
        self.autocasting = False            # the start in progress was automatic
        self.pending_switch: str | None = None
        self.quitting = False
        self.hidden_hint_shown = False
        self.status_is_error = False

        self.setObjectName("Root")
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(resource_path("assets/icon.ico")))
        self.wide = None
        self._build()
        self.retheme()
        self._restore_geometry()
        self._load_sources()

        self.tray = TrayIcon(self)
        self.tray.show()
        QTimer.singleShot(2500, promote_tray_icon)

        autostart.repair()
        self.startup_switch.setChecked(autostart.is_enabled())
        self.engine.start_discovery()
        self._apply_state()
        if not start_hidden:
            self.show()
            self.fade_in()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        # Resizable window: content scrolls when the window is shorter than it.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        content = QWidget()
        content.setObjectName("Root")
        self.scroll.setWidget(content)
        self.setMinimumSize(400, 360)

        root = QVBoxLayout(content)
        root.setContentsMargins(24, 22, 24, 18)
        root.setSpacing(14)

        # Header
        head = QHBoxLayout()
        head.setSpacing(12)
        self.app_tile = QLabel()
        self.app_tile.setObjectName("AppTile")
        self.app_tile.setFixedSize(40, 40)
        self.app_tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(self.app_tile)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel(APP_NAME)
        title.setProperty("role", "app-title")
        subtitle = QLabel("Play everything on this PC through a Cast speaker")
        subtitle.setProperty("role", "muted")
        subtitle.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        head.addLayout(titles, 1)
        root.addLayout(head)

        # Hero (after the kit's Now Playing capsule): the speaker, what is happening, the time cast, a live
        # waveform, Start/Stop and the volume
        self.activity = LiveActivity()
        self.status, self.status_icon, self.pill = self.activity.title, self.activity.avatar, self.activity.pill
        self.activity.set_state("idle")
        self.cast_started: float | None = None
        self._elapsed = QTimer(self)
        self._elapsed.setInterval(1000)
        self._elapsed.timeout.connect(self._tick_elapsed)

        # Alert: the firewall may be blocking the speaker (folds open only when it is)
        fw = ChipButton("Allow in Firewall")
        fw.clicked.connect(self._fix_firewall)
        self.banner = Alert("ph.warning", "WARN_ICON", "Windows Firewall may be blocking this app",
                            "The speaker isn't answering. Allow the app through the firewall, then start casting again.",
                            action=fw)
        self.banner.hide()
        self.banner_fold = Collapse(self.banner)
        self.banner_open = False
        root.addWidget(self.banner)

        # Alert: a new version (found, downloading, or ready to install)
        self.update_btn = ChipButton("Restart to update")
        self.update_btn.clicked.connect(self._on_update_button)
        self.update_banner = Alert("ph.arrow-circle-up", "INFO_ICON", "A new version is available", "",
                                   action=self.update_btn)
        self.update_banner.hide()
        self.update_fold = Collapse(self.update_banner)
        self.update_open = False
        root.addWidget(self.update_banner)

        self.bars = self.activity.spectrum
        self.bars.source = lambda: self.engine.levels
        self.bars.level.connect(self.pill.set_level)          # the Live dot glows with the audio
        # Team Switcher: the speaker, drawn as a cover with its name over a subtitle
        self.speaker_row = QWidget()
        row = QHBoxLayout(self.speaker_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.speaker_box = SpeakerSelect()
        self.speaker_box.activated.connect(lambda _i: self._sync_selected())
        self.speaker_box.setAccessibleName("Speaker")
        row.addWidget(self.speaker_box, 1)
        self.activity.select_slot.addWidget(self.speaker_row)
        self.refresh_btn = IconButton("ph.arrows-clockwise")
        self.refresh_btn.setToolTip("Search for speakers again")
        self.refresh_btn.setAccessibleName("Refresh speakers")
        self.refresh_btn.clicked.connect(self._refresh)
        self.activity.top.addWidget(self.refresh_btn)
        # Empty: shown (with the spinner) while no speaker has answered yet
        self.empty = Empty("Looking for speakers", "The PC and the speaker must be on the same Wi-Fi.")
        self.activity.select_slot.addWidget(self.empty)
        self.speaker_row.hide()

        self.cast_btn = PrimaryButton("Start casting")
        self.cast_btn.clicked.connect(self._toggle)
        vol = QHBoxLayout()
        vol.setSpacing(10)
        self.vol_icon = QLabel()
        vol.addWidget(self.vol_icon)
        self.slider = VolumeSlider()
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        self.slider.setAccessibleName("Speaker volume")
        self.slider.valueChanged.connect(self._on_slider)
        vol.addWidget(self.slider, 1)
        self.vol_value = QLabel("—")
        self.vol_value.setProperty("role", "value")
        self.vol_value.setFont(theme.tabular_font(9))          # digits keep their width as it changes
        self.vol_value.setFixedWidth(36)
        self.vol_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        vol.addWidget(self.vol_value)
        self.activity.set_controls(self.cast_btn, vol)
        self.c1 = self.activity

        # Insights: live charts while casting (how fast the speaker answers, how loud, how steady)
        self.insights = Insights()
        self.insights.hide()
        self.insights_fold = Collapse(self.insights)
        self._stats = QTimer(self)
        self._stats.setInterval(1000)
        self._stats.timeout.connect(self._sample_stats)
        self._lost_total: int | None = None
        self.cards = QGridLayout()
        self.cards.setSpacing(14)
        root.addLayout(self.cards)

        # Audio page
        c2 = QWidget()
        g = QVBoxLayout(c2)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(18)
        g.addWidget(desc_label("What plays, and how it sounds."))
        self.source_box = self._combo()
        g.addWidget(field("Play from", self.source_box))
        # Quality: a slider with a stop for every bitrate, weakest Wi-Fi on the left
        self.quality_box = StepSlider()
        self.quality_box.setEnds("Weak Wi-Fi", "Best sound")
        self.bitrate_keys = sorted(BITRATES)
        for b in self.bitrate_keys:
            name = BITRATES[b].partition(" - ")[2]
            self.quality_box.addItem(name[:1].upper() + name[1:], f"{b // 1000} kbps")
        b = self.settings["bitrate"]
        self.quality_box.setCurrentIndex(self.bitrate_keys.index(b) if b in self.bitrate_keys
                                         else self.bitrate_keys.index(256000))
        g.addWidget(field("Quality", self.quality_box))
        # Delay: three cards
        self.delay_keys = list(DELAYS)
        names = {100: ("Instant", "ph.lightning"), 200: ("Balanced", "ph.gauge"), 400: ("Steady", "ph.shield-check")}
        self.delay_seg = ChoiceCards()
        for k in self.delay_keys:
            title, picture = names.get(k, (f"{k / 1000:g} s", "ph.timer"))
            self.delay_seg.addItem(title, f"{k / 1000:g} s", picture)
        dl = self.settings["delay_ms"]
        self.delay_seg.setCurrentIndex(self.delay_keys.index(dl) if dl in self.delay_keys else 1)
        g.addWidget(field("Delay", self.delay_seg, "The speaker's buffer. Longer is steadier on weak Wi-Fi. "
                          "With a picture on the TV it is at least 0.3 s."))
        g.addStretch(1)
        self.c2 = c2

        # Screen card
        c4 = QWidget()
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(0, 0, 0, 0)
        l4.setSpacing(12)
        l4.addWidget(desc_label("Show this PC's screen on a TV or set-top box."))
        self.screen_switch = ToggleSwitch(bool(self.settings["mirror_screen"]))
        self.screen_switch.toggled.connect(self._on_screen_toggle)
        l4.addWidget(SettingRow("Show my screen", self.screen_switch,
                                "Puts your PC's screen on a TV or set-top box, with the sound. "
                                "Not for speakers.", icon="ph.monitor-play"))
        self.playing_switch = ToggleSwitch(bool(self.settings["now_playing"]))
        self.playing_switch.toggled.connect(lambda on: self.settings.update(now_playing=on))
        l4.addWidget(SettingRow("Show what's playing", self.playing_switch,
                                "While your screen isn't shown, a TV shows the cover and the title, and moves with the music. "
                                "Turn it off for the shortest delay.", icon="ph.music-notes"))
        self.style_keys = ["poster", "flow", "pulse"]
        self.style_box = ChoiceCards()
        for k, sub in zip(self.style_keys, ("Large cover", "Glowing lines", "Round cover"), strict=True):
            self.style_box.addItem(k.capitalize(), sub, card_picture(k))
        style = self.settings["now_playing_style"]
        self.style_box.setCurrentIndex(self.style_keys.index(style) if style in self.style_keys else 0)
        self.style_box.currentIndexChanged.connect(self._on_style)
        self.playing_switch.toggled.connect(lambda _on: self._apply_state())
        l4.addWidget(field("Look on the TV", self.style_box))
        self.covers_switch = ToggleSwitch(bool(self.settings["find_covers"]))
        self.covers_switch.toggled.connect(self._on_find_covers)
        l4.addWidget(SettingRow("Find the original cover online", self.covers_switch,
                                "Browsers give other apps only a tiny, blurred cover. The title and artist are looked up "
                                "at YouTube and Apple to get the real one.", icon="ph.image"))
        l4.addWidget(divider())
        self.screen_source_btn = SourceField()
        self.screen_source_btn.setAccessibleName("What to show")
        self.screen_source_btn.clicked.connect(self._pick_screen_source)
        self.screen_source = self.settings["screen_source"]
        self.screen_height_keys = list(SCREEN_HEIGHTS)
        self.screen_height_box = ChipGroup()
        for k in self.screen_height_keys:
            self.screen_height_box.addItem(*split_label(SCREEN_HEIGHTS[k]))
        sh = self.settings["screen_height"]
        self.screen_height_box.setCurrentIndex(self.screen_height_keys.index(sh)
                                               if sh in self.screen_height_keys else 0)
        self.screen_height_box.currentIndexChanged.connect(
            lambda i: self.settings.update(screen_height=self.screen_height_keys[i]))
        self.fit_keys = list(FIT_MODES)
        self.fit_box = ChoiceCards()
        self.fit_box.setToolTip("How your screen is fitted to the TV when their shapes differ.")
        fit_help = {"fit": "All visible", "fill": "Crops edges", "stretch": "Distorts"}
        for k in self.fit_keys:
            self.fit_box.addItem(split_label(FIT_MODES[k])[0], fit_help.get(k, ""), fit_picture(k))
        sf = self.settings["screen_fit"]
        self.fit_box.setCurrentIndex(self.fit_keys.index(sf) if sf in self.fit_keys else 0)
        self.fit_box.currentIndexChanged.connect(
            lambda i: self.settings.update(screen_fit=self.fit_keys[i]))
        self.margin_keys = list(SCREEN_MARGINS)
        self.margin_box = ChipGroup()
        self.margin_box.setToolTip("If the picture is cut off at the edges (the receiver zooms in slightly), "
                                   "leave a black border so everything stays visible.")
        for k in self.margin_keys:
            self.margin_box.addItem(*(split_label(SCREEN_MARGINS[k]) if k == 0 else
                                      (SCREEN_MARGINS[k], "A black border keeps the edges in view")))
        sm = self.settings["screen_margin"]
        self.margin_box.setCurrentIndex(self.margin_keys.index(sm) if sm in self.margin_keys else 0)
        self.margin_box.currentIndexChanged.connect(
            lambda i: self.settings.update(screen_margin=self.margin_keys[i]))
        sq = QVBoxLayout()
        sq.setSpacing(18)
        for text, box in (("Show", self.screen_source_btn), ("Resolution", self.screen_height_box),
                          ("Fit", self.fit_box), ("Edge margin", self.margin_box)):
            sq.addWidget(field(text, box))
        l4.addLayout(sq)
        self.screen_boxes = (self.screen_source_btn, self.screen_height_box, self.fit_box, self.margin_box)
        self.adapt_switch = ToggleSwitch(bool(self.settings["screen_adapt"]))
        self.adapt_switch.toggled.connect(lambda on: self.settings.update(screen_adapt=on))
        l4.addWidget(divider())
        l4.addWidget(SettingRow("Adapt to my network", self.adapt_switch,
                                "Lowers the picture quality if Wi-Fi struggles and restores it when it's steady.",
                                icon="ph.wifi-high"))
        # Advanced: frame rate, bitrate, codec, device limits
        self.advanced_btn = AccordionTrigger("Advanced")
        self.advanced_btn.clicked.connect(self._toggle_advanced)
        l4.addWidget(self.advanced_btn)
        self.advanced = QWidget()
        adv = QVBoxLayout(self.advanced)
        adv.setContentsMargins(0, 0, 0, 0)
        adv.setSpacing(12)
        self.fps_keys = list(SCREEN_FPS_CHOICES)
        self.fps_box = ChipGroup()
        self.bitrate_box_keys = list(SCREEN_BITRATES)
        self.video_bitrate_box = StepSlider()
        self.codec_keys = list(SCREEN_CODECS)
        self.codec_box = ChipGroup()
        grid = QVBoxLayout()
        grid.setSpacing(18)
        for text, box, keys, labels, key, default in ([
            ("Frame rate", self.fps_box, self.fps_keys, SCREEN_FPS_CHOICES, "screen_fps", 0),
            ("Video bitrate", self.video_bitrate_box, self.bitrate_box_keys, SCREEN_BITRATES, "screen_bitrate", 0),
            ("Video codec", self.codec_box, self.codec_keys, SCREEN_CODECS, "screen_codec", "auto"),
        ]):
            for k in keys:
                box.addItem(*split_label(labels[k]))
            saved = self.settings[key]
            box.setCurrentIndex(keys.index(saved) if saved in keys else keys.index(default))
            box.currentIndexChanged.connect(lambda i, k=keys, name=key: self.settings.update(**{name: k[i]}))
            grid.addWidget(field(text, box))
        adv.addLayout(grid)
        self.limits_switch = ToggleSwitch(bool(self.settings["screen_ignore_limits"]))
        self.limits_switch.toggled.connect(lambda on: self.settings.update(screen_ignore_limits=on))
        self.limits_switch.toggled.connect(lambda _on: self._sync_height_help())
        self._sync_height_help()
        self.screen_height_box.currentIndexChanged.connect(lambda _i: self._sync_height_help())
        adv.addWidget(SettingRow("Ignore the device's limits", self.limits_switch,
                                 "Send the size and frame rate chosen even if the device says it shows less. "
                                 "It may show a black screen or stop.", icon="ph.warning-circle"))
        self.advanced.hide()
        self.advanced_fold = Collapse(self.advanced)
        self.advanced_open = False
        l4.addWidget(self.advanced)
        self.screen_boxes = (*self.screen_boxes, self.fps_box, self.video_bitrate_box, self.codec_box)
        self.screen_switches = (self.adapt_switch, self.limits_switch)
        self._sync_screen_source()
        self.c4 = c4

        # General card
        c3 = QWidget()
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(0, 0, 0, 0)
        l3.setSpacing(12)
        l3.addWidget(desc_label("How the app looks, starts and behaves."))
        self.theme_box = ChoiceCards()
        for title, sub, picture in (("System", "Automatic", "ph.desktop"), ("Light", "Always light", "ph.sun"),
                                    ("Dark", "Always dark", "ph.moon")):
            self.theme_box.addItem(title, sub, picture)
        chosen = self.settings["theme"]
        self.theme_box.setCurrentIndex(THEMES.index(chosen) if chosen in THEMES else 0)
        self.theme_box.changed.connect(self._on_theme)
        l3.addWidget(field("Theme", self.theme_box))
        l3.addWidget(divider())
        self.silence_switch = ToggleSwitch(bool(self.settings["silence_pc"]))
        self.silence_switch.toggled.connect(self._on_silence)
        l3.addWidget(SettingRow("Mute this PC while casting", self.silence_switch,
                                "Avoids hearing the sound twice.", icon="ph.speaker-slash"))
        l3.addWidget(divider())
        self.autocast_switch = ToggleSwitch(bool(self.settings["autostart"]))
        self.autocast_switch.toggled.connect(lambda on: self.settings.update(autostart=on))
        l3.addWidget(SettingRow("Cast when the app opens", self.autocast_switch,
                                "Reconnects to the last speaker automatically.", icon="ph.lightning"))
        l3.addWidget(divider())
        self.startup_switch = ToggleSwitch(False)
        self.startup_switch.toggled.connect(self._on_startup)
        l3.addWidget(SettingRow("Open when Windows starts", self.startup_switch,
                                "Starts quietly in the system tray.", icon="ph.power"))
        l3.addWidget(divider())
        self.update_switch = ToggleSwitch(bool(self.settings["auto_update"]))
        self.update_switch.toggled.connect(self._on_auto_update)
        l3.addWidget(SettingRow("Keep up to date", self.update_switch,
                                "Finds new versions and installs them for you." if self.updater.can_install
                                else "Tells you when a new version is out.", icon="ph.arrows-clockwise"))
        l3.addWidget(divider())
        self.update_check_btn = ChipButton("Check now")
        self.update_check_btn.clicked.connect(self._check_now)
        self.update_row = SettingRow(f"Version {__version__}", self.update_check_btn,
                                     "Look for a new version now.", icon="ph.arrow-circle-up")
        l3.addWidget(self.update_row)
        l3.addStretch(1)                  # beside a taller card, keep the rows together at the top
        self.c3 = c3

        # Settings: one panel with tabs (the kit's Tabs: a segmented control over fading pages)
        panel = card()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(16, 16, 16, 18)
        pl.setSpacing(16)
        self.tabs_seg = SegmentedControl(["Audio", "Screen", "General"], 0)
        self.tabs_seg.setAccessibleName("Settings")
        self.pages = FadeStack()
        for page in (c2, c4, c3):
            self.pages.add(page)
        self.tabs_seg.changed.connect(self.pages.set_index)
        pl.addWidget(self.tabs_seg)
        pl.addWidget(self.pages)
        pl.addStretch(1)
        self.panel = panel
        self._arrange(False)

        self._set_status("Looking for speakers on your network…", "ph.magnifying-glass")

        # Footer (pinned to the bottom when the window is taller than the content)
        root.addStretch(1)
        foot = QHBoxLayout()
        foot.setSpacing(6)
        brand = QPushButton(f"  {COMPANY}")
        brand.setProperty("variant", "link")
        brand.setIcon(QIcon(resource_path("assets/picode-logo.png")))
        brand.setIconSize(QSize(14, 14))
        brand.setToolTip("More apps by PiCode Development")
        brand.setCursor(Qt.CursorShape.PointingHandCursor)
        brand.clicked.connect(lambda: webbrowser.open(MORE_APPS_URL))
        foot.addWidget(brand)
        foot.addStretch(1)
        helpb = QPushButton("Help")
        helpb.setProperty("variant", "link")
        helpb.setCursor(Qt.CursorShape.PointingHandCursor)
        helpb.clicked.connect(lambda: webbrowser.open(REPO_URL))
        foot.addWidget(helpb)
        ver = QLabel(f"v{__version__}")
        ver.setProperty("role", "muted")
        foot.addWidget(ver)
        root.addLayout(foot)
        self._wire_live_updates()

    # ------------------------------------------------------- responsive layout
    WIDE_AT = 900

    def _arrange(self, wide: bool) -> None:
        """One column normally; speaker card beside the settings when wide."""
        if wide == self.wide:
            return
        self.wide = wide
        for c in (self.c1, self.insights, self.panel):
            self.cards.removeWidget(c)
        top = Qt.AlignmentFlag.AlignTop
        if wide:
            self.cards.addWidget(self.c1, 0, 0, top)
            self.cards.addWidget(self.insights, 1, 0, top)
            self.cards.addWidget(self.panel, 0, 1, 3, 1, top)
            self.cards.setColumnStretch(0, 1)
            self.cards.setColumnStretch(1, 1)
            self.cards.setRowStretch(2, 1)
        else:
            self.cards.addWidget(self.c1, 0, 0)
            self.cards.addWidget(self.insights, 1, 0)
            self.cards.addWidget(self.panel, 2, 0)
            self.cards.setColumnStretch(1, 0)
            self.cards.setRowStretch(2, 0)

    def resizeEvent(self, e) -> None:  # noqa: N802
        self._arrange(self.width() >= self.WIDE_AT)
        super().resizeEvent(e)

    def _restore_geometry(self) -> None:
        """Last size/position if saved and still on a screen; otherwise fit the current screen."""
        from PySide6.QtCore import QByteArray

        saved = self.settings["window_geometry"]
        if saved and self.restoreGeometry(QByteArray.fromBase64(saved.encode())):
            screen = QApplication.screenAt(self.geometry().center())
            if screen is not None:
                return
        avail = (QApplication.primaryScreen() or self.screen()).availableGeometry()
        w = min(540, avail.width() - 40)
        h = min(self.scroll.widget().sizeHint().height() + 2, avail.height() - 60)
        self.resize(w, h)
        self.move(avail.center().x() - w // 2, avail.top() + max(20, (avail.height() - h) // 2))

    def _save_geometry(self) -> None:
        self.settings.update(window_geometry=bytes(self.saveGeometry().toBase64()).decode())

    # ------------------------------------------------------------------ theme
    def retheme(self) -> None:
        self.app_tile.setPixmap(icon("ph.speaker-high-fill", theme.ACCENT).pixmap(22, 22))
        self.vol_icon.setPixmap(icon("ph.speaker-high").pixmap(18, 18))
        self._mark_sources()

    def _mark_sources(self) -> None:
        for i in range(self.source_box.count()):
            self.source_box.setItemIcon(i, icon("ph.speaker-simple-low" if i else "ph.monitor"))

    def _on_theme(self, i: int) -> None:
        self.settings.update(theme=THEMES[i])
        self.sync_theme()

    def sync_theme(self) -> None:
        """Show the chosen theme; also called when Windows itself switches between light and dark."""
        if theme.use(self.settings["theme"]):
            load_stylesheet()
            theme.restyle(self)
            _style_title_bar(self)
        self.tray.retheme()                 # the tray glyph follows the taskbar, whatever the app's theme is

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _combo(cls=Combo) -> QComboBox:
        """Combo box with a stable width: long device names are elided, not stretched."""
        box = cls()
        box.setIconSize(QSize(16, 16))
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(16)
        box.view().setTextElideMode(Qt.TextElideMode.ElideRight)
        return box

    def _set_status(self, text: str, icon_name: str = "ph.info", error: bool = False) -> None:
        changed = text != self.status.text()
        self.status_is_error = error
        self.status.setText(text)
        self.status.setProperty("role", "error" if error else "activity")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        color = theme.ERROR if error else (theme.ACCENT if self.state == "casting" else theme.TEXT_2)
        self.status_icon.setPixmap(icon(icon_name, color).pixmap(18, 18))
        self._sync_headline()
        if changed and self.isVisible():
            motion.fade_in(self.status, start=0.4)

    def _sync_headline(self) -> None:
        """While no speaker has answered, the Empty panel already says so: keep the headline for real news."""
        show = bool(self.speakers) or self.status_is_error or self.state != "idle"
        self.activity.title.setVisible(show)
        self.activity.detail.setVisible(show)

    def _sync_screen_source(self) -> None:
        """Show the chosen display or window on the field. A window that has closed stays chosen (and shows black):
        only the user may switch to the whole screen."""
        try:
            infos = list_source_infos()
        except Exception as e:
            log.warning("Listing screens failed: %s", e)
            infos = []
        match = next((i for i in infos if i.spec == self.screen_source), None)
        if match is None and self.screen_source.startswith("window:"):
            if not window_exists(self.screen_source):
                self.screen_source_btn.set_source("ph.app-window", "Window closed: choose what to show")
            return                                          # minimised windows aren't listed: nothing to change
        if match is None:
            match = infos[0] if infos else None
            self.screen_source = match.spec if match else "display:primary"
        if match is None:
            self.screen_source_btn.set_source("ph.monitor", "Mirror main display")
        else:
            self.screen_source_btn.set_source("ph.app-window" if match.kind == "window" else "ph.monitor", match.label)

    def _pick_screen_source(self) -> None:
        dialog = SourcePicker(self, self.screen_source)
        if dialog.exec() and dialog.chosen:
            self.screen_source = dialog.chosen
            if not dialog.chosen.startswith("window:"):          # a window is gone next time
                self.settings.update(screen_source=dialog.chosen)
            self._sync_screen_source()
            self._queue_apply()

    def _load_sources(self) -> None:
        try:
            default, names = list_output_devices()
        except Exception as e:
            log.warning("Listing output devices failed: %s", e)
            default, names = "", []
        self.sources = [""] + names
        self.source_box.clear()
        self.source_box.addItem(f"Windows default · {default}" if default else "Windows default")
        for n in names:
            self.source_box.addItem(n)
        self._mark_sources()
        saved = self.settings["source"] or ""
        self.source_box.setCurrentIndex(self.sources.index(saved) if saved in self.sources else 0)

    def selected_speaker(self):
        i = self.speaker_box.currentIndex()
        return self.speakers[i] if self.speakers and 0 <= i < len(self.speakers) else None

    @property
    def selected_uuid(self) -> str | None:
        sp = self.selected_speaker()
        return sp.uuid if sp else self.settings["speaker_uuid"]

    @property
    def speaker_name(self) -> str:
        sp = self.selected_speaker()
        return sp.name if sp else (self.settings["speaker_name"] or "")

    def _sync_selected(self) -> None:
        self.tray.refresh()

    def _update_speakers(self) -> None:
        keep = self.selected_uuid
        found = self.engine.speakers()
        active = self.selected_speaker()
        if self.state != "idle" and active and all(s.uuid != active.uuid for s in found):
            found = [*found, active]                        # gone from the network for now: still the one we cast to
        if found and found == self.speakers and self.speaker_box.count() == len(found):
            self._auto_cast()                               # devices announce themselves all the time: nothing new
            return
        self.speakers = found
        self.speaker_box.clear()
        self.speaker_row.setVisible(bool(self.speakers))     # no list yet: the Empty card with its spinner shows
        self.empty.setVisible(not self.speakers)
        self._sync_headline()
        if not self.speakers:
            if self.state == "idle" and not self.status_is_error:
                self._set_status("Looking for speakers. The PC and the speaker must be on the same network.",
                                 "ph.magnifying-glass")
            self._apply_state()
            return
        for i, s in enumerate(self.speakers):
            self.speaker_box.addItem(s.label)
            self.speaker_box.setItemData(i, "Speaker group" if s.is_group else "Cast speaker", SpeakerSelect.SUB_ROLE)
            self.speaker_box.setItemData(i, bool(s.is_group), SpeakerSelect.GROUP_ROLE)
        idx = next((i for i, s in enumerate(self.speakers) if s.uuid == keep), None)
        if idx is None:
            idx = next((i for i, s in enumerate(self.speakers) if s.name == self.settings["speaker_name"]), 0)
        self.speaker_box.setCurrentIndex(idx)
        if self.state == "idle" and not self.status_is_error:
            n = len(self.speakers)
            self._set_status(f"{n} speaker{'s' if n != 1 else ''} found. Ready to cast.", "ph.check-circle")
        self._apply_state()
        self._auto_cast()

    def _auto_cast(self) -> None:
        """"Cast when the app opens": as soon as the last speaker shows up. At sign-in that can take a while
        (Wi-Fi connects late), and the first try can fail, so keep at it until the user does something."""
        speaker = self.selected_speaker()
        if (self.autostart_done or self.quitting or self.state != "idle" or not self.autocast_switch.isChecked()
                or speaker is None or speaker.uuid != self.settings["speaker_uuid"]):
            return
        if time.monotonic() > self.autocast_until or self.autocast_tries >= AUTOCAST_TRIES:
            self.autostart_done = True
            return
        self.autostart_done = self.autocasting = True
        self.autocast_tries += 1
        self._start()

    def _apply_state(self) -> None:
        idle = self.state == "idle"
        adjustable = self.state in ("idle", "casting")       # these can be changed while casting
        self.speaker_box.setEnabled(idle and bool(self.speakers))
        self.refresh_btn.setEnabled(idle)
        for w in (self.source_box, self.quality_box, self.delay_seg, self.screen_switch, self.playing_switch):
            w.setEnabled(adjustable)
        for box in (*self.screen_boxes, *self.screen_switches):
            box.setEnabled(adjustable and self.screen_switch.isChecked())
        self.style_box.setEnabled(adjustable and self.playing_switch.isChecked())
        self.covers_switch.setEnabled(adjustable and self.playing_switch.isChecked())
        if idle:
            self.cast_btn.set_variant("primary", "Start casting", "ph.play-fill")
            self.cast_btn.setEnabled(bool(self.speakers))
        elif self.state == "starting":
            self.cast_btn.set_variant("stop", "Cancel", "ph.x-bold")
            self.cast_btn.setEnabled(True)
        else:
            self.cast_btn.set_variant("stop", "Stop casting", "ph.stop-fill")
            self.cast_btn.setEnabled(True)
        live = self.state == "casting"
        self.bars.set_active(live)
        self.slider.setEnabled(live)
        self.vol_value.setText(f"{self.volume}%" if live else "—")
        self.activity.set_state(self.state)
        if live != self.insights_fold.widget.isVisible() or live != self._stats.isActive():
            if live:
                self.insights.clear()
                self._lost_total = None
                self._stats.start()
            else:
                self._stats.stop()
            self.insights_fold.set_open(live, animate=self.isVisible())
        if live and self.cast_started is None:                 # the time cast runs while it is live
            self.cast_started = time.monotonic()
            self._elapsed.start()
        elif not live:
            self.cast_started = None
            self._elapsed.stop()
        self._tick_elapsed()
        self._refresh_detail()
        if hasattr(self, "tray"):
            self.tray.refresh()

    def _sample_stats(self) -> None:
        """Once a second while casting: feed the Insights charts from the engine's counters."""
        st = self.engine.stats() or {}
        total = int(st.get("dropped", 0)) + int(st.get("retransmits", 0))
        lost = 0 if self._lost_total is None else max(0, total - self._lost_total)
        self._lost_total = total
        rtt = st.get("rtt_ms")
        peak = max(list(self.engine.levels)[-100:], default=0.0)
        self.insights.feed(rtt if rtt else None, unit_level(peak), lost)

    def _tick_elapsed(self) -> None:
        if self.cast_started is None:
            self.activity.set_value(None)
            return
        secs = int(time.monotonic() - self.cast_started)
        h, rem = divmod(secs, 3600)
        self.activity.set_value(f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}")

    def _refresh_detail(self) -> None:
        name = self.speaker_name
        title, sub, _pic = self.quality_box.items[self.quality_box.currentIndex()]
        quality = f"{title} · {sub}"
        self.activity.set_detail(f"{name} · {quality}" if name and quality else name or "No speaker selected")
        self.activity.set_tint(name)
        self.insights.tint(cover_colors(name)[0])

    # ---------------------------------------------------------------- actions
    def _toggle(self) -> None:
        self.autostart_done, self.autocasting = True, False
        if self.state == "idle":
            self._start()
        else:
            self.engine.stop()
            self._set_status("Stopping…", "ph.hourglass")

    def _start(self) -> None:
        sp = self.selected_speaker()
        if sp is None:
            return
        self._show_banner(False)
        i = self.source_box.currentIndex()
        self.engine.start(sp.uuid, self.sources[i] if 0 <= i < len(self.sources) else "",
                          self.bitrate_keys[self.quality_box.currentIndex()],
                          self.delay_keys[self.delay_seg.index], self.silence_switch.isChecked(),
                          screen=self._screen_options(), now_playing=self.playing_switch.isChecked())

    def _show_banner(self, on: bool) -> None:
        if on != self.banner_open:
            self.banner_open = on
            self.banner_fold.set_open(on, animate=self.isVisible())

    def _refresh(self) -> None:
        if self.state != "idle":
            return
        self.refresh_btn.spin()
        self._set_status("Searching for speakers…", "ph.magnifying-glass")
        self._load_sources()
        self.engine.refresh_speakers()

    def _on_slider(self, v: int) -> None:
        self.volume = v
        if self.state == "casting":
            self.volume_touched = time.monotonic()
            self.vol_value.setText(f"{v}%")
            self.engine.set_volume(v / 100)

    def set_volume(self, pct: int) -> None:
        self.volume_touched = time.monotonic()
        self.slider.setValue(pct)

    def _screen_options(self) -> ScreenOptions | None:
        if not self.screen_switch.isChecked():
            return None
        self._sync_screen_source()                  # a window may have closed since it was chosen
        return ScreenOptions(source=self.screen_source,
                             height=self.screen_height_keys[self.screen_height_box.currentIndex()],
                             fit=self.fit_keys[self.fit_box.currentIndex()],
                             margin=self.margin_keys[self.margin_box.currentIndex()],
                             adapt=self.adapt_switch.isChecked(),
                             fps=self.fps_keys[self.fps_box.currentIndex()],
                             bitrate=self.bitrate_box_keys[self.video_bitrate_box.currentIndex()],
                             codec=self.codec_keys[self.codec_box.currentIndex()],
                             ignore_limits=self.limits_switch.isChecked())

    def _wire_live_updates(self) -> None:
        """Changes made while casting take effect after a short pause (so flicking through choices
        doesn't restart the stream at every step)."""
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(600)
        self._apply_timer.timeout.connect(self._apply_live)
        for box in (self.source_box, self.quality_box, self.screen_height_box, self.fit_box, self.margin_box,
                    self.fps_box, self.video_bitrate_box, self.codec_box):
            box.currentIndexChanged.connect(lambda _i: self._queue_apply())
        self.quality_box.currentIndexChanged.connect(lambda _i: self._refresh_detail())
        for switch in (self.screen_switch, self.playing_switch, self.adapt_switch, self.limits_switch):
            switch.toggled.connect(lambda _on: self._queue_apply())
        self.delay_seg.changed.connect(lambda _i: self._queue_apply())
        # Saved when chosen, casting or not (`activated`: filling the list again is not a choice)
        self.quality_box.currentIndexChanged.connect(lambda i: self.settings.update(bitrate=self.bitrate_keys[i]))
        self.delay_seg.changed.connect(lambda i: self.settings.update(delay_ms=self.delay_keys[i]))
        self.source_box.activated.connect(lambda i: self.settings.update(source=self.sources[i]))

    def _queue_apply(self) -> None:
        if self.state == "casting":
            self.activity.show_apply("saving")                  # Save State: applying ...
            self._apply_timer.start()

    def _apply_live(self) -> None:
        if self.state != "casting":
            return
        i = self.source_box.currentIndex()
        self.engine.update(source=self.sources[i] if 0 <= i < len(self.sources) else "",
                           bitrate=self.bitrate_keys[self.quality_box.currentIndex()],
                           delay_ms=self.delay_keys[self.delay_seg.index],
                           screen=self._screen_options(), now_playing=self.playing_switch.isChecked())
        self.activity.show_apply("saved")                       # ... applied

    def _sync_height_help(self) -> None:
        """Say so where a size is taller than this PC's screen: the screen's own size is sent then."""
        limit = screen_height_limit()
        for i, k in enumerate(self.screen_height_keys):
            title, sub = split_label(SCREEN_HEIGHTS[k])
            if k > limit and not self.limits_switch.isChecked():
                sub = f"your screen is {limit}p, so no more than that is sent"
            self.screen_height_box.items[i] = (title, sub, *self.screen_height_box.items[i][2:])
        self.screen_height_box.updateGeometry()
        self.screen_height_box.update()

    def _toggle_advanced(self) -> None:
        self.advanced_open = not self.advanced_open
        self.advanced_fold.set_open(self.advanced_open)
        self.advanced_btn.set_open(self.advanced_open)

    def _on_screen_toggle(self, on: bool) -> None:
        self.settings.update(mirror_screen=on)
        for box in (*self.screen_boxes, *self.screen_switches):
            box.setEnabled(self.state in ("idle", "casting") and on)

    def _on_style(self, i: int) -> None:
        self.settings.update(now_playing_style=self.style_keys[i])
        self.now_playing.style = self.style_keys[i]             # a TV that shows it now fades over

    def _on_find_covers(self, on: bool) -> None:
        self.settings.update(find_covers=on)
        self.now_playing.watcher.finder.allowed = on

    def _on_silence(self, on: bool) -> None:
        self.settings.update(silence_pc=on)
        self.engine.set_silence_pc(on)

    def _on_startup(self, on: bool) -> None:
        if on == autostart.is_enabled():
            return                       # only showing what is already set: writing would repoint the entry at this copy
        try:
            autostart.set_enabled(on)
        except OSError as e:
            self._set_status(f"Couldn't change the Windows startup setting: {e}", "ph.warning-circle", error=True)
        real = autostart.is_enabled()
        if real != on:
            self.startup_switch.blockSignals(True)
            self.startup_switch.setChecked(real)
            self.startup_switch.blockSignals(False)

    def _fix_firewall(self) -> None:
        if allow_through_firewall():
            self._show_banner(False)
            self._set_status("Firewall rule added. Start casting again.", "ph.shield-check")
        else:
            self._set_status("The firewall change was cancelled.", "ph.info")

    def select_speaker(self, uuid: str) -> None:
        idx = next((i for i, s in enumerate(self.speakers) if s.uuid == uuid), None)
        if idx is None:
            return
        self.autostart_done, self.autocasting = True, False
        if self.state == "idle":
            self.speaker_box.setCurrentIndex(idx)
            self._sync_selected()
        elif uuid != self.selected_uuid:
            self.pending_switch = uuid          # stop, then start on the new speaker
            self.engine.stop()

    def show_window(self) -> None:
        was_hidden = not self.isVisible()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if was_hidden:
            self.fade_in()
        self._auto_check(updates.CHECK_ON_OPEN)

    def fade_in(self) -> None:
        self.setWindowOpacity(0.0)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(180)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.start()

    def closeEvent(self, e) -> None:  # noqa: N802 - closing keeps the app in the tray
        if self.quitting:
            e.accept()
            return
        e.ignore()
        self._save_geometry()
        self.hide()
        if not self.hidden_hint_shown:
            self.hidden_hint_shown = True
            self.tray.notify("Still running in the system tray. Right-click the icon for controls.")

    # ------------------------------------------------------------------ updates
    def start_update_checks(self) -> None:
        """Look for a new version shortly after start, then every half hour (a check only runs when due)."""
        QTimer.singleShot(5_000, lambda: self._auto_check(updates.CHECK_ON_OPEN))
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(30 * 60 * 1000)
        self.update_timer.timeout.connect(self._auto_check)
        self.update_timer.start()

    def _auto_check(self, older_than: float = updates.CHECK_EVERY) -> None:
        """Look for a new version if the last look was ``older_than`` seconds ago."""
        if self.quitting or self.updater.busy or os.environ.get("CHROMECAST_AUDIO_NO_UPDATE") or not self.update_switch.isChecked():
            return
        if self.updater.ready:
            self._install_quietly()
        elif abs(time.time() - self.settings["update_checked"]) >= older_than:      # abs: the clock may have been wrong
            self.manual_check = False
            self.updater.check(download=True)

    def _check_now(self) -> None:
        self.manual_check = True
        self.updater.check(download=self.update_switch.isChecked())

    def _on_auto_update(self, on: bool) -> None:
        self.settings.update(auto_update=on)
        if on and not os.environ.get("CHROMECAST_AUDIO_NO_UPDATE"):
            self._check_now()

    def _set_update_text(self, text: str) -> None:
        self.update_row.desc.setText(text)

    def _show_update(self, stage: str, title: str, text: str, button: str, enabled: bool = True,
                     tone: str = "info") -> None:
        self.update_stage = stage
        mark = ("ph.warning", "WARN_ICON") if tone == "warn" else ("ph.arrow-circle-up", "INFO_ICON")
        self.update_banner.set_content(*mark, title, text)
        self.update_btn.set_label(button)
        self.update_btn.setEnabled(enabled)
        if not self.update_open:
            self.update_open = True
            self.update_fold.set_open(True, animate=self.isVisible())

    def _hide_update(self) -> None:
        if self.update_open:
            self.update_open = False
            self.update_fold.set_open(False, animate=self.isVisible())

    def _on_update(self, data: dict) -> None:
        stage, rel = data["stage"], data.get("release")
        up = self.updater
        if stage == "checking":
            if self.manual_check:
                self.update_check_btn.setEnabled(False)
                self._set_update_text("Checking…")
            return
        if stage != "downloading":
            self.update_check_btn.setEnabled(True)
        if stage == "current":
            self.settings.update(update_checked=time.time())
            self._set_update_text("You have the latest version.")
        elif stage == "available":
            self.settings.update(update_checked=time.time())
            self._set_update_text(f"Version {rel.version} is available.")
            if not up.can_install or not rel.downloadable:
                self.update_stage = "link"
                self._show_update("link", f"Version {rel.version} is available",
                                  "This copy can't update itself. Open the download page to get the new version.",
                                  "Open download page")
            elif self.update_switch.isChecked() or self.apply_when_ready:
                self._show_update("downloading", f"Version {rel.version} is available",
                                  "Downloading it in the background…", "Downloading…", enabled=False)
            else:
                self._show_update("available", f"Version {rel.version} is available",
                                  "Update now downloads it, installs it and starts the app again.", "Update now")
        elif stage == "downloading":
            pct = int(data.get("progress", 0) * 100)
            self._set_update_text(f"Downloading… {pct}%")
            self._show_update("downloading", f"Version {up.release.version} is available" if up.release else "Update",
                              f"Downloading it in the background… {pct}%", "Downloading…", enabled=False)
        elif stage == "ready":
            self.settings.update(update_checked=time.time())
            self._set_update_text(f"Version {rel.version} is ready to install.")
            if self.apply_when_ready:
                self.apply_when_ready = False
                self._install_update()
                return
            self._show_update("ready", f"Version {rel.version} is ready",
                              "It installs when you close the app. Restart now to finish it straight away"
                              + (" (casting stops while it restarts)." if self.state != "idle" else "."),
                              "Restart to update")
            self._install_quietly()
        elif stage == "error":
            self.apply_when_ready = False
            msg = data.get("message", "")
            if self.manual_check or self.update_open:
                self._set_update_text(msg)
            if self.update_open and up.release is not None:
                self._show_update("error", "The update didn't finish", msg, "Try again", tone="warn")

    def _on_update_button(self) -> None:
        stage = self.update_stage
        if stage == "ready":
            self._install_update()
        elif stage == "available":
            self.apply_when_ready = True
            self.updater.download_now()
            self._show_update("downloading", self.update_banner.title.text(), "Downloading…", "Downloading…",
                              enabled=False)
        elif stage == "link" and self.updater.release is not None:
            webbrowser.open(self.updater.release.page)
        elif stage == "error":
            self.apply_when_ready = True
            self.manual_check = True
            self.updater.check(download=True)

    def _install_quietly(self) -> None:
        """With automatic updates on, install by itself when nobody is using the app: hidden in the tray, not casting."""
        rel = self.updater.release
        if (rel and self.update_switch.isChecked() and self.updater.ready and not self.update_launched
                and not self.quitting and not self.isVisible() and self.state == "idle"
                and self.settings["update_tried"] != rel.version):
            self._install_update()

    def _install_update(self) -> None:
        """Close the app and let the installer take over; the new version opens in its place."""
        rel = self.updater.release
        if self.update_launched or self.quitting or not self.updater.ready:
            return
        if not self.updater.apply(relaunch=True, keep_startup=self.startup_switch.isChecked(),
                                  tray=not self.isVisible()):
            self._show_update("error", "The update didn't start", "Windows wouldn't start the installer.",
                              "Try again", tone="warn")
            return
        self.update_launched = True
        if rel:
            self.settings.update(update_tried=rel.version)
        self.quit()

    def quit(self) -> None:
        if self.quitting:
            return
        self.quitting = True
        if (not self.update_launched and self.updater.ready and self.update_switch.isChecked()
                and not os.environ.get("CHROMECAST_AUDIO_NO_UPDATE")):
            # Closing the app with an update waiting: install it as we go, without opening the app again.
            self.update_launched = self.updater.apply(relaunch=False, keep_startup=self.startup_switch.isChecked())
        if self.isVisible():
            self._save_geometry()
        self._set_status("Closing…", "ph.hourglass")
        done = threading.Event()

        def shutdown():
            try:
                self.engine.shutdown()
            finally:
                done.set()

        threading.Thread(target=shutdown, daemon=True).start()

        def wait():
            if done.is_set():
                self.tray.hide()
                QApplication.quit()
            else:
                QTimer.singleShot(100, wait)

        wait()

    # ---------------------------------------------------------- engine events
    def _on_event(self, kind: str, data: dict) -> None:
        if self.quitting:
            return
        if kind == "show":
            self.show_window()
        elif kind == "speakers":
            self._update_speakers()
        elif kind == "state":
            previous, self.state = self.state, data["state"]
            if not (self.state == "idle" and self.status_is_error):
                ico = {"starting": "ph.spinner-gap", "casting": "ph.broadcast"}.get(self.state, "ph.info")
                self._set_status(data["message"], ico)
            self._apply_state()
            if self.state == "casting":
                self.autocasting = False
            elif self.state == "idle" and self.autocasting:         # the automatic start failed
                self.autocasting = self.autostart_done = False
                QTimer.singleShot(AUTOCAST_RETRY_MS, self._auto_cast)
            if self.state == "idle":
                self._install_quietly()
            if self.state == "idle" and self.pending_switch:
                uuid, self.pending_switch = self.pending_switch, None
                self.select_speaker(uuid)
                QTimer.singleShot(300, self._start)
            elif self.state == "idle" and previous == "casting" and data["message"] != "Stopped":
                self.tray.notify(data["message"])
            elif self.state == "casting" and previous == "starting" and not self.isVisible():
                self.tray.notify(f"Casting to {self.speaker_name}")
        elif kind == "status":
            self._set_status(data["message"], "ph.broadcast" if self.state == "casting" else "ph.info")
        elif kind == "error":
            self._set_status(data["message"], "ph.warning-circle", error=True)
            self.activity.set_state("error")
            if not self.isVisible():
                self.tray.notify(data["message"])
        elif kind == "volume":
            if time.monotonic() - self.volume_touched > 1.5 and data.get("level") is not None:
                pct = round(data["level"] * 100)
                self.volume = pct
                self.slider.blockSignals(True)
                self.slider.setValue(pct)
                self.slider.blockSignals(False)
                if self.state == "casting":
                    self.vol_value.setText(f"{pct}%")
        elif kind == "firewall":
            self._show_banner(bool(data.get("show")))
        elif kind == "update":
            self._on_update(data)


def promote_tray_icon() -> None:
    """Show our tray icon on the taskbar instead of the hidden overflow.

    Windows 11 hides new tray icons until they are promoted. Only an entry the
    user has never decided on (no IsPromoted value) is changed, so hiding the
    icon again in Settings > Personalization > Taskbar is respected.
    """
    try:
        import winreg

        if getattr(sys, "frozen", False):
            exe = sys.executable
        else:
            base = getattr(sys, "_base_executable", sys.executable)
            exe = os.path.join(os.path.dirname(base), "pythonw.exe")
        exe = os.path.normcase(os.path.abspath(exe))
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings") as key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                with winreg.OpenKey(key, winreg.EnumKey(key, i), 0,
                                    winreg.KEY_READ | winreg.KEY_SET_VALUE) as entry:
                    try:
                        path = winreg.QueryValueEx(entry, "ExecutablePath")[0]
                    except OSError:
                        continue
                    if os.path.normcase(path) != exe:
                        continue
                    try:
                        winreg.QueryValueEx(entry, "IsPromoted")      # the user already chose
                    except FileNotFoundError:
                        winreg.SetValueEx(entry, "IsPromoted", 0, winreg.REG_DWORD, 1)
                        log.info("Promoted the tray icon to the taskbar")
    except OSError as e:
        log.debug("Tray promotion skipped: %s", e)


def _taskbar_is_light() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
    except OSError:
        return False


def _tray_icon(live: bool) -> QIcon:
    """Monochrome tray glyph matching the taskbar; an accent dot marks 'live'."""
    out = QIcon()
    glyph = qta.icon("ph.speaker-high-fill", color="#1A1A1A" if _taskbar_is_light() else "#FFFFFF")
    for size in (16, 20, 24, 32, 48):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        glyph.paint(p, 0, 0, size, size)
        if live:
            d = max(6, int(size * 0.42))
            p.setPen(QColor(theme.BG))
            p.setBrush(QColor(theme.PALETTES["dark"]["ACCENT"]))
            p.drawEllipse(size - d, size - d, d - 1, d - 1)
        p.end()
        out.addPixmap(pm)
    return out


class TrayIcon(QSystemTrayIcon):
    def __init__(self, win: MainWindow):
        super().__init__(win)
        self.win = win
        self._idle = _tray_icon(False)
        self._live = _tray_icon(True)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._build_menu)
        self.setContextMenu(self.menu)
        self.activated.connect(self._on_activated)
        self._build_menu()
        self.refresh()

    def _on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.win.show_window()

    def retheme(self) -> None:
        self._idle = _tray_icon(False)
        self._live = _tray_icon(True)
        self.refresh()

    def refresh(self) -> None:
        w = self.win
        live = w.state == "casting"
        self.setIcon(self._live if live else self._idle)
        if live:
            tip = f"{APP_NAME}: casting to {w.speaker_name}"
        elif w.state == "starting":
            tip = f"{APP_NAME}: connecting to {w.speaker_name}"
        else:
            tip = f"{APP_NAME}: not casting"
        self.setToolTip(tip)

    def notify(self, message: str) -> None:
        self.showMessage(APP_NAME, message, QIcon(resource_path("assets/icon.png")), 4000)

    def _build_menu(self) -> None:
        w, m = self.win, self.menu
        m.clear()
        head = m.addAction(icon("ph.app-window", theme.TEXT), f"Open {APP_NAME}")
        head.triggered.connect(w.show_window)
        f = head.font()
        f.setWeight(W.DemiBold)
        head.setFont(f)
        m.addSeparator()

        if w.state == "casting":
            a = m.addAction(icon("ph.stop-fill", theme.TEXT), f"Stop casting to {w.speaker_name}")
        elif w.state == "starting":
            a = m.addAction(icon("ph.x", theme.TEXT), "Cancel connecting")
        else:
            a = m.addAction(icon("ph.play-fill", theme.ACCENT),
                            f"Cast to {w.speaker_name}" if w.speaker_name else "Start casting")
            a.setEnabled(bool(w.speakers))
        a.triggered.connect(w._toggle)

        sm = m.addMenu(icon("ph.speaker-high"), "Speaker")
        grp = QActionGroup(sm)
        if not w.speakers:
            sm.addAction("Searching…").setEnabled(False)
        for s in w.speakers:
            act = QAction(s.label, sm, checkable=True)
            act.setChecked(s.uuid == w.selected_uuid)
            act.triggered.connect(lambda _=False, u=s.uuid: w.select_speaker(u))
            grp.addAction(act)
            sm.addAction(act)
        sm.addSeparator()
        again = sm.addAction(icon("ph.arrows-clockwise"), "Search again")
        again.triggered.connect(w._refresh)
        again.setEnabled(w.state == "idle")

        vm = m.addMenu(icon("ph.speaker-low"), "Volume")
        vm.setEnabled(w.state == "casting")
        vgrp = QActionGroup(vm)
        for pct in range(100, -1, -10):
            act = QAction(f"{pct}%", vm, checkable=True)
            act.setChecked(round(w.volume / 10) * 10 == pct)
            act.triggered.connect(lambda _=False, p=pct: w.set_volume(p))
            vgrp.addAction(act)
            vm.addAction(act)

        mute = m.addAction("Mute this PC while casting")
        mute.setCheckable(True)
        mute.setChecked(w.silence_switch.isChecked())
        mute.triggered.connect(w.silence_switch.setChecked)
        m.addSeparator()

        st = m.addAction("Open when Windows starts")
        st.setCheckable(True)
        st.setChecked(w.startup_switch.isChecked())
        st.triggered.connect(w.startup_switch.setChecked)
        ac = m.addAction("Cast when the app opens")
        ac.setCheckable(True)
        ac.setChecked(w.autocast_switch.isChecked())
        ac.triggered.connect(w.autocast_switch.setChecked)
        m.addSeparator()

        m.addAction(QIcon(resource_path("assets/picode-logo.png")), "More apps by PiCode") \
            .triggered.connect(lambda: webbrowser.open(MORE_APPS_URL))
        m.addAction(icon("ph.question"), "Help").triggered.connect(lambda: webbrowser.open(REPO_URL))
        if w.updater.ready and w.updater.release is not None:
            m.addAction(icon("ph.arrow-circle-up", theme.INFO_ICON), f"Restart to update to {w.updater.release.version}") \
                .triggered.connect(w._install_update)
        else:
            m.addAction(icon("ph.arrows-clockwise"), "Check for updates").triggered.connect(w._check_now)
        m.addAction(icon("ph.power"), "Quit").triggered.connect(w.quit)


# ------------------------------------------------------------- single instance
_SUFFIX = ("-" + format(zlib.crc32(os.environ["CHROMECAST_AUDIO_HOME"].lower().encode()), "x")
           if os.environ.get("CHROMECAST_AUDIO_HOME") else "")
SHOW_EVENT = "Local\\ChromecastAudio.Show" + _SUFFIX
INSTANCE_MUTEX = "Local\\ChromecastAudio.Instance" + _SUFFIX


def _single_instance(start_hidden: bool):
    """Return a show-event handle if this is the first instance; otherwise ask
    the running instance to show its window and return None."""
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateEventW.restype = ctypes.c_void_p
    k32.OpenEventW.restype = ctypes.c_void_p
    mutex = k32.CreateMutexW(None, False, INSTANCE_MUTEX)
    if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        if not start_hidden:
            ev = k32.OpenEventW(0x0002, False, SHOW_EVENT)
            if ev:
                k32.SetEvent(ctypes.c_void_p(ev))
        return None
    _single_instance.mutex = mutex
    return k32.CreateEventW(None, False, False, SHOW_EVENT)


def _watch_show_requests(handle, bridge: Bridge) -> None:
    k32 = ctypes.windll.kernel32

    def loop():
        while True:
            if k32.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF) == 0:
                bridge.event.emit("show", {})

    threading.Thread(target=loop, name="show-requests", daemon=True).start()


def _style_title_bar(win: QWidget) -> None:
    """Dark title bar matching the window (Windows 11 caption and border colours)."""
    try:
        hwnd = int(win.winId())
        dwm = ctypes.windll.dwmapi

        def set_attr(attr: int, value: int) -> None:
            v = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        set_attr(20, 1 if theme.MODE == "dark" else 0)   # DWMWA_USE_IMMERSIVE_DARK_MODE
        set_attr(35, theme.CAPTION)                       # DWMWA_CAPTION_COLOR (0x00BBGGRR)
    except Exception:
        pass


def load_stylesheet() -> None:
    """(Re)build the application stylesheet from the current palette."""
    from .settings import data_dir

    QApplication.instance().setStyleSheet(theme.stylesheet(theme.write_glyphs(os.path.join(data_dir(), "ui"))))


def run_gui(start_hidden: bool = False) -> int:
    show_event = _single_instance(start_hidden)
    if show_event is None:
        return 0
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PiCode.ChromecastAudio")
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(COMPANY)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    theme.use(Settings()["theme"])
    theme.load_fonts()
    app.setFont(theme.font(10))
    load_stylesheet()

    bridge = Bridge()
    win = MainWindow(bridge, start_hidden)
    _style_title_bar(win)
    # Windows switched between light and dark (queued: let Qt finish its own update first)
    app.styleHints().colorSchemeChanged.connect(lambda _scheme: win.sync_theme(), Qt.ConnectionType.QueuedConnection)
    _watch_show_requests(show_event, bridge)
    # Shutting down or signing out ends the app without a clean stop: don't leave the PC muted.
    app.commitDataRequest.connect(lambda _manager: win.engine.restore_pc_sound(), Qt.ConnectionType.DirectConnection)
    win.start_update_checks()
    return app.exec()
