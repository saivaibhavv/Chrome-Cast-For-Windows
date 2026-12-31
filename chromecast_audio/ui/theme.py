"""Chromecast Audio design tokens and the Qt stylesheet built from them.

The look is the Knowns UI kit's (knowns-ui.com, MIT) shadcn "neutral" theme, ported as exactly as
Qt allows: its oklch greys converted to sRGB, hairline borders, 9 px fields and 16 px cards, the
primary chip as the only accent, and Tailwind tones for status. Geist typeface, Phosphor icons.

The palette follows the Windows app theme unless Settings picks one, and can change while the app runs. Colours
are read while painting; a widget that has to keep one (in a pixmap or its own stylesheet) has a ``retheme()``
method, which ``restyle()`` calls after the palette changes. Motion lives in ui/motion.py and ui/widgets.py,
because Qt stylesheets cannot animate.
"""

from __future__ import annotations

import logging
import os

from PySide6.QtGui import QFont, QFontDatabase

from .. import resource_path

log = logging.getLogger(__name__)

PALETTES = {
    "dark": dict(
        # the kit's dark tokens (oklch greys, in sRGB): background, card, muted, field, secondary chip
        BG="#0A0A0A", SURFACE="#131313", RAISED="#1A1A1A", HOVER="#262626", MUTED="#262626",
        SECONDARY="#1E1E1E", SECONDARY_HOVER="#262626",
        LINE="#2B2B2B", LINE_STRONG="#393939", RING="#737373",
        TEXT="#FAFAFA", TEXT_2="#A1A1A1", TEXT_3="#6B6B6B",
        # kit primary (the accent): a light chip with dark text
        ACCENT="#E5E5E5", ACCENT_HOVER="#CFCFCF", ACCENT_PRESSED="#BDBDBD", ON_ACCENT="#171717",
        ACCENT_SOFT="rgba(229, 229, 229, 0.12)",
        # tones: Tailwind 500 for fills and dots, 300/400 for text and icons on dark
        OK="#10B981", OK_SOFT="rgba(16, 185, 129, 0.12)", OK_TEXT="#6EE7B7", OK_ICON="#34D399",
        INFO="#0EA5E9", INFO_SOFT="rgba(14, 165, 233, 0.12)", INFO_TEXT="#7DD3FC", INFO_ICON="#38BDF8",
        WARN="#F59E0B", WARN_SOFT="rgba(245, 158, 11, 0.14)", WARN_TEXT="#FCD34D", WARN_ICON="#FBBF24",
        ERROR="#EF4444", ERROR_SOFT="rgba(239, 68, 68, 0.12)", ERROR_TEXT="#FCA5A5", ERROR_ICON="#F87171",
        KNOB="#FFFFFF", TRACK="#2C2C2C", SWITCH_OFF="#383838", POPOVER="#171717", CAPTION=0x000A0A0A,
        SHADOW_ALPHA=110,
    ),
    "light": dict(
        BG="#FFFFFF", SURFACE="#FFFFFF", RAISED="#FFFFFF", HOVER="#F5F5F5", MUTED="#F5F5F5",
        SECONDARY="#FFFFFF", SECONDARY_HOVER="#F9F9F9",
        LINE="#E5E5E5", LINE_STRONG="#DDDDDD", RING="#A1A1A1",
        TEXT="#0A0A0A", TEXT_2="#696969", TEXT_3="#9A9A9A",
        ACCENT="#171717", ACCENT_HOVER="#2E2E2E", ACCENT_PRESSED="#404040", ON_ACCENT="#FAFAFA",
        ACCENT_SOFT="rgba(23, 23, 23, 0.08)",
        OK="#10B981", OK_SOFT="rgba(16, 185, 129, 0.12)", OK_TEXT="#047857", OK_ICON="#059669",
        INFO="#0EA5E9", INFO_SOFT="rgba(14, 165, 233, 0.12)", INFO_TEXT="#0369A1", INFO_ICON="#0284C7",
        WARN="#F59E0B", WARN_SOFT="rgba(245, 158, 11, 0.14)", WARN_TEXT="#92400E", WARN_ICON="#D97706",
        ERROR="#EF4444", ERROR_SOFT="rgba(239, 68, 68, 0.12)", ERROR_TEXT="#B91C1C", ERROR_ICON="#DC2626",
        KNOB="#FFFFFF", TRACK="#E4E4E4", SWITCH_OFF="#D8D8D8", POPOVER="#FFFFFF", CAPTION=0x00FFFFFF,
        SHADOW_ALPHA=26,
    ),
}

MODE = "dark"
# Active palette, exposed as module attributes (theme.ACCENT, theme.TEXT, ...).
BG = SURFACE = RAISED = HOVER = MUTED = SECONDARY = SECONDARY_HOVER = LINE = LINE_STRONG = RING = ""
TEXT = TEXT_2 = TEXT_3 = ACCENT = ACCENT_HOVER = ACCENT_PRESSED = ON_ACCENT = ACCENT_SOFT = ""
OK = OK_SOFT = OK_TEXT = OK_ICON = INFO = INFO_SOFT = INFO_TEXT = INFO_ICON = ""
WARN = WARN_SOFT = WARN_TEXT = WARN_ICON = ERROR = ERROR_SOFT = ERROR_TEXT = ERROR_ICON = ""
KNOB = TRACK = SWITCH_OFF = POPOVER = ""
CAPTION = 0
SHADOW_ALPHA = 0

RADIUS_S = 7          # kit xs/sm controls and menu rows
RADIUS_M = 9          # kit fields and buttons
RADIUS_L = 16         # kit cards (rounded-2xl)
RADIUS_FIELD = 9      # kit fields (rounded-[9px])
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


def font_px(px: float, weight: QFont.Weight = QFont.Weight.Normal, spacing: float = 0) -> QFont:
    """``font()`` sized in CSS pixels, so kit sizes (13.5 px, 11.5 px, ...) carry over as written."""
    return font(px * 0.75, weight, spacing)


def tabular_font(size: float = 10, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """``font()`` with tabular figures, so a live number's digits keep their width as it changes."""
    f = font(size, weight)
    try:
        f.setFeature(QFont.Tag("tnum"), 1)
    except (AttributeError, TypeError, ValueError):     # Qt older than 6.7 has no font features
        pass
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


def use(preference: str) -> bool:
    """Apply the Settings choice (system, light or dark). True if the palette changed."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    before = MODE
    apply(preference if preference in PALETTES else None)
    # Qt's own parts (native title bars, menus' and dialogs' palette) follow the same choice
    scheme = {"dark": Qt.ColorScheme.Dark, "light": Qt.ColorScheme.Light}.get(preference, Qt.ColorScheme.Unknown)
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "setColorScheme"):                # Qt 6.8+
        hints.setColorScheme(scheme)
    return MODE != before


def restyle(root) -> None:
    """Redraw ``root`` and everything in it in the current palette."""
    from PySide6.QtWidgets import QWidget

    for w in [root, *root.findChildren(QWidget)]:
        if hasattr(w, "retheme"):
            w.retheme()
        w.update()


def stylesheet(glyphs: dict[str, str] | None = None) -> str:
    glyphs = glyphs or {}
    chevron = glyphs.get("chevron", "")
    chevron_off = glyphs.get("chevron_disabled", chevron)
    return f"""
    * {{ font-family: "{FAMILY}"; font-size: 13px; color: {TEXT}; outline: none; }}
    QWidget#Root {{ background: {BG}; }}
    QLabel {{ background: transparent; }}
    QLabel[role="title"] {{ font-size: 15px; font-weight: 600; letter-spacing: -0.15px; }}
    QLabel[role="desc"] {{ color: {TEXT_2}; font-size: 13px; }}
    QLabel[role="alert-title"] {{ font-size: 13.5px; font-weight: 500; }}
    QLabel[role="activity"], QLabel[role="error"] {{ font-size: 17px; font-weight: 600; letter-spacing: -0.3px; }}
    QLabel#ActivityAvatar {{ background: {MUTED}; border: 1px solid {LINE}; border-radius: 17px; font-size: 12px;
                             font-weight: 600; }}
    QLabel[role="caption"] {{ color: {TEXT_3}; font-size: 11px; font-weight: 600; letter-spacing: 0.8px; }}
    QLabel[role="secondary"] {{ color: {TEXT_2}; }}
    QLabel[role="stat"] {{ font-size: 22px; font-weight: 600; letter-spacing: -0.6px; }}
    QLabel[role="empty-title"] {{ font-size: 14px; font-weight: 600; letter-spacing: -0.2px; }}
    QLabel[role="app-title"] {{ font-size: 19px; font-weight: 600; letter-spacing: -0.5px; }}
    QLabel[role="field"] {{ color: {TEXT_2}; font-size: 12.5px; font-weight: 500; }}
    QLabel[role="muted"] {{ color: {TEXT_2}; font-size: 12px; }}
    QLabel[role="value"] {{ color: {TEXT_2}; font-size: 12px; }}
    QLabel[role="error"] {{ color: {ERROR_TEXT}; }}
    QLabel#AppTile {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 12px; }}

    QFrame#Card {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: {RADIUS_L}px; }}
    QFrame#AlertCard {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 12px; }}
    QFrame#Divider {{ background: {LINE}; max-height: 1px; min-height: 1px; border: none; }}

    QComboBox {{ background: {RAISED}; border: 1px solid {LINE_STRONG}; border-radius: {RADIUS_FIELD}px;
                 padding: 0 12px; min-height: 30px; font-size: 13.5px; }}
    QComboBox:hover {{ border-color: {RING}; }}
    QComboBox:focus {{ border-color: {RING}; background: {RAISED}; }}
    QComboBox:disabled {{ color: {TEXT_3}; border-color: {LINE}; }}
    QPushButton[variant="field"] {{ background: {RAISED}; border: 1px solid {LINE_STRONG}; border-radius: {RADIUS_M}px;
                                    padding: 0; min-height: 36px; max-height: 36px; text-align: left; }}
    QPushButton[variant="field"]:hover {{ border-color: {RING}; }}
    QPushButton[variant="field"]:focus {{ border-color: {RING}; }}
    QPushButton[variant="field"]:disabled {{ border-color: {LINE}; }}
    QComboBox::drop-down {{ border: none; width: 30px; }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
    QComboBox::down-arrow:disabled {{ image: url("{chevron_off}"); }}
    QComboBox QAbstractItemView {{ background: {POPOVER}; border: 1px solid {LINE}; border-radius: 12px;
                                   padding: 4px; selection-background-color: {MUTED}; selection-color: {TEXT}; }}
    QComboBox QAbstractItemView::item {{ min-height: 32px; padding: 0 8px; border-radius: 8px; }}

    QPushButton {{ background: {SECONDARY}; border: 1px solid {LINE}; border-radius: {RADIUS_FIELD}px;
                   padding: 0 14px; min-height: 30px; font-size: 13.5px; font-weight: 500; }}
    QPushButton:hover {{ background: {SECONDARY_HOVER}; }}
    QPushButton:pressed {{ background: {MUTED}; }}
    QPushButton:disabled {{ color: {TEXT_3}; border-color: {LINE}; }}
    QPushButton[variant="link"] {{ background: transparent; border: none; color: {TEXT_2}; padding: 2px 4px;
                                   font-size: 12px; font-weight: 500; }}
    QPushButton[variant="link"]:hover {{ color: {TEXT}; background: transparent; }}

    QScrollArea#Scroll {{ background: {BG}; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px 4px 0; }}
    QScrollBar::handle:vertical {{ background: {LINE_STRONG}; border-radius: 4px; min-height: 40px; }}
    QScrollBar::handle:vertical:hover {{ background: {TEXT_3}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QToolTip {{ background: {TEXT}; color: {BG}; border: none; padding: 5px 8px; font-size: 12px;
                border-radius: 7px; }}

    QMenu {{ background: {POPOVER}; border: 1px solid {LINE}; border-radius: 12px; padding: 4px; }}
    QMenu::item {{ padding: 6px 28px 6px 10px; border-radius: 8px; font-size: 13px; }}
    QMenu::item:selected {{ background: {MUTED}; }}
    QMenu::item:disabled {{ color: {TEXT_3}; }}
    QMenu::separator {{ height: 1px; background: {LINE}; margin: 6px 8px; }}
    QMenu::icon {{ padding-left: 10px; }}
    """
