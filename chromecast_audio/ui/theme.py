"""Chromecast Audio design tokens and the Qt stylesheet built from them.

Identity: graphite neutrals + one "signal mint" accent, Geist typeface,
Phosphor icons. Dark and light palettes follow the Windows app theme. The
product site (docs/assets/site.css) uses the same tokens.
"""

from __future__ import annotations

import logging
import os

from PySide6.QtGui import QFont, QFontDatabase

from .. import resource_path

log = logging.getLogger(__name__)

PALETTES = {
    "dark": dict(
        BG="#0B0C0F", SURFACE="#131519", RAISED="#1B1E23", HOVER="#23272D",
        LINE="#262A30", LINE_STRONG="#363B43",
        TEXT="#F3F4F6", TEXT_2="#A3A9B5", TEXT_3="#6B7280",
        ACCENT="#3EE6A8", ACCENT_HOVER="#6CEFBF", ACCENT_PRESSED="#22C98C", ON_ACCENT="#04140D",
        ACCENT_SOFT="rgba(62, 230, 168, 0.12)", WARN="#F5B841", WARN_SOFT="rgba(245, 184, 65, 0.10)",
        ERROR="#FF7A7A", ERROR_SOFT="rgba(255, 122, 122, 0.12)", KNOB="#F3F4F6", CAPTION=0x000C0B0B,
    ),
    "light": dict(
        BG="#F5F6F8", SURFACE="#FFFFFF", RAISED="#F1F3F5", HOVER="#E8EBEF",
        LINE="#E3E6EA", LINE_STRONG="#CDD2D9",
        TEXT="#0E1116", TEXT_2="#4B5563", TEXT_3="#8A919C",
        ACCENT="#0E9F6E", ACCENT_HOVER="#12B47D", ACCENT_PRESSED="#0B8A5F", ON_ACCENT="#FFFFFF",
        ACCENT_SOFT="rgba(14, 159, 110, 0.10)", WARN="#B7791F", WARN_SOFT="rgba(183, 121, 31, 0.10)",
        ERROR="#D64545", ERROR_SOFT="rgba(214, 69, 69, 0.08)", KNOB="#FFFFFF", CAPTION=0x00F8F6F5,
    ),
}

MODE = "dark"
# Active palette, exposed as module attributes (theme.ACCENT, theme.TEXT, ...).
BG = SURFACE = RAISED = HOVER = LINE = LINE_STRONG = TEXT = TEXT_2 = TEXT_3 = ""
ACCENT = ACCENT_HOVER = ACCENT_PRESSED = ON_ACCENT = ACCENT_SOFT = ""
WARN = WARN_SOFT = ERROR = ERROR_SOFT = KNOB = ""
CAPTION = 0

RADIUS_S = 8
RADIUS_M = 10
RADIUS_L = 14
FAMILY = "Geist"


def windows_prefers_light() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except OSError:
        return False


def apply(mode: str | None = None) -> str:
    """Select the dark or light palette (default: follow Windows)."""
    global MODE
    mode = mode or os.environ.get("CHROMECAST_AUDIO_THEME")      # dev/screenshot override
    MODE = mode if mode in PALETTES else ("light" if windows_prefers_light() else "dark")
    globals().update(PALETTES[MODE])
    return MODE


apply("dark")


def load_fonts() -> None:
    """Register the bundled Geist font (SIL Open Font License)."""
    global FAMILY
    folder = resource_path("assets/fonts")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".ttf"):
            fid = QFontDatabase.addApplicationFont(os.path.join(folder, name))
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if fams and name.startswith("Geist"):
                FAMILY = fams[0]
    if FAMILY not in QFontDatabase.families():
        FAMILY = "Segoe UI Variable Text" if "Segoe UI Variable Text" in QFontDatabase.families() else "Segoe UI"


def font(size: float = 10, weight: QFont.Weight = QFont.Weight.Normal, spacing: float = 0) -> QFont:
    f = QFont(FAMILY)
    f.setPointSizeF(size)
    f.setWeight(weight)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 100 + spacing)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def write_glyphs(folder: str) -> dict[str, str]:
    """Render the icon glyphs the stylesheet needs (combo chevrons) as PNGs."""
    import qtawesome as qta

    os.makedirs(folder, exist_ok=True)
    out = {}
    for key, color in (("chevron", TEXT_2), ("chevron_disabled", TEXT_3)):
        path = os.path.join(folder, f"{key}-{MODE}.png")
        qta.icon("ph.caret-down-bold", color=color).pixmap(32, 32).save(path, "PNG")
        out[key] = path.replace(os.sep, "/")
    return out


def stylesheet(glyphs: dict[str, str] | None = None) -> str:
    glyphs = glyphs or {}
    chevron = glyphs.get("chevron", "")
    chevron_off = glyphs.get("chevron_disabled", chevron)
    return f"""
    * {{ font-family: "{FAMILY}"; font-size: 10pt; color: {TEXT}; outline: none; }}
    QWidget#Root {{ background: {BG}; }}
    QLabel {{ background: transparent; }}
    QLabel[role="caption"] {{ color: {TEXT_3}; font-size: 8pt; font-weight: 600; letter-spacing: 0.8px; }}
    QLabel[role="secondary"] {{ color: {TEXT_2}; }}
    QLabel[role="muted"] {{ color: {TEXT_3}; font-size: 9pt; }}
    QLabel[role="value"] {{ color: {TEXT_2}; font-size: 9pt; }}
    QLabel[role="error"] {{ color: {ERROR}; }}
    QLabel#AppTile {{ background: {ACCENT_SOFT}; border: 1px solid {LINE}; border-radius: 12px; }}

    QFrame#Card {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: {RADIUS_L}px; }}
    QFrame#Banner {{ background: {WARN_SOFT}; border: 1px solid {WARN}; border-radius: {RADIUS_M}px; }}
    QFrame#Divider {{ background: {LINE}; max-height: 1px; min-height: 1px; border: none; }}

    QComboBox {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: {RADIUS_M}px;
                 padding: 7px 12px; min-height: 22px; }}
    QComboBox:hover {{ border-color: {LINE_STRONG}; }}
    QComboBox:focus {{ border-color: {ACCENT}; }}
    QComboBox:disabled {{ color: {TEXT_3}; }}
    QPushButton[variant="field"] {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: {RADIUS_M}px;
                                    padding: 0; min-height: 38px; max-height: 38px; text-align: left; }}
    QPushButton[variant="field"]:hover {{ border-color: {LINE_STRONG}; }}
    QPushButton[variant="field"]:focus {{ border-color: {ACCENT}; }}
    QComboBox::drop-down {{ border: none; width: 30px; }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
    QComboBox::down-arrow:disabled {{ image: url("{chevron_off}"); }}
    QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: {RADIUS_S}px;
                                   padding: 4px; selection-background-color: {HOVER}; selection-color: {TEXT}; }}

    QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: {RADIUS_M}px;
                   padding: 8px 14px; font-weight: 500; }}
    QPushButton:hover {{ background: {HOVER}; border-color: {LINE_STRONG}; }}
    QPushButton:pressed {{ background: {SURFACE}; }}
    QPushButton:disabled {{ color: {TEXT_3}; }}
    QPushButton[variant="icon"] {{ padding: 0; min-width: 38px; max-width: 38px; min-height: 38px; max-height: 38px; }}
    QPushButton[variant="link"] {{ background: transparent; border: none; color: {TEXT_2}; padding: 2px 4px;
                                   font-size: 9pt; font-weight: 500; }}
    QPushButton[variant="link"]:hover {{ color: {ACCENT}; }}

    QSlider::groove:horizontal {{ height: 4px; background: {LINE_STRONG}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
    QSlider::sub-page:horizontal:disabled {{ background: {LINE_STRONG}; }}
    QSlider::handle:horizontal {{ background: {KNOB}; border: 1px solid {LINE_STRONG}; width: 16px; height: 16px;
                                  margin: -7px 0; border-radius: 9px; }}
    QSlider::handle:horizontal:hover {{ border-color: {ACCENT}; }}
    QSlider::handle:horizontal:disabled {{ background: {RAISED}; }}

    QScrollArea#Scroll {{ background: {BG}; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px 4px 0; }}
    QScrollBar::handle:vertical {{ background: {LINE_STRONG}; border-radius: 4px; min-height: 40px; }}
    QScrollBar::handle:vertical:hover {{ background: {TEXT_3}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {LINE_STRONG}; padding: 6px 8px;
                border-radius: 6px; }}

    QMenu {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: {RADIUS_M}px; padding: 6px; }}
    QMenu::item {{ padding: 7px 28px 7px 12px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {HOVER}; }}
    QMenu::item:disabled {{ color: {TEXT_3}; }}
    QMenu::separator {{ height: 1px; background: {LINE}; margin: 6px 8px; }}
    QMenu::icon {{ padding-left: 10px; }}
    """
