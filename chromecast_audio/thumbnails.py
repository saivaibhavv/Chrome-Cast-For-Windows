"""Small pictures of displays and windows, for the "what to show" picker (plain GDI, no Qt).

Each function returns ``(width, height, bgra_bytes)`` or None when nothing usable could be
grabbed (a minimised window, or one that paints black through PrintWindow).
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

import numpy as np

log = logging.getLogger(__name__)

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
HALFTONE = 4
PW_RENDERFULLCONTENT = 2

_gdi32 = ctypes.windll.gdi32
_user32 = ctypes.windll.user32
for _fn, _res, _args in (
    (_user32.GetDC, ctypes.c_void_p, [ctypes.c_void_p]),
    (_user32.ReleaseDC, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
    (_gdi32.CreateCompatibleDC, ctypes.c_void_p, [ctypes.c_void_p]),
    (_gdi32.CreateCompatibleBitmap, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
    (_gdi32.SelectObject, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
    (_gdi32.DeleteObject, wintypes.BOOL, [ctypes.c_void_p]),
    (_gdi32.DeleteDC, wintypes.BOOL, [ctypes.c_void_p]),
    (_gdi32.SetStretchBltMode, ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
    (_gdi32.StretchBlt, wintypes.BOOL, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         wintypes.DWORD]),
    (_gdi32.GetDIBits, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
                                      ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
    (_user32.PrintWindow, wintypes.BOOL, [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
):
    _fn.restype, _fn.argtypes = _res, _args


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def fit_within(width: int, height: int, max_w: int, max_h: int) -> tuple[int, int]:
    """Size with the same shape that fits in max_w x max_h (never larger than the original)."""
    scale = min(1.0, max_w / max(width, 1), max_h / max(height, 1))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _read_pixels(dc, bitmap, width: int, height: int) -> bytes:
    header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0)
    buf = ctypes.create_string_buffer(width * height * 4)
    _gdi32.GetDIBits(dc, bitmap, 0, height, buf, ctypes.byref(header), 0)
    return buf.raw


def _is_blank(pixels: bytes) -> bool:
    return not np.frombuffer(pixels, np.uint8)[::97].max(initial=0) > 8


def grab_region(x: int, y: int, width: int, height: int, max_w: int = 320, max_h: int = 200):
    """A scaled-down picture of a rectangle of the desktop."""
    if width <= 0 or height <= 0:
        return None
    tw, th = fit_within(width, height, max_w, max_h)
    screen = _user32.GetDC(None)
    mem = _gdi32.CreateCompatibleDC(screen)
    bitmap = _gdi32.CreateCompatibleBitmap(screen, tw, th)
    old = _gdi32.SelectObject(mem, bitmap)
    try:
        _gdi32.SetStretchBltMode(mem, HALFTONE)
        if not _gdi32.StretchBlt(mem, 0, 0, tw, th, screen, x, y, width, height, SRCCOPY | CAPTUREBLT):
            return None
        pixels = _read_pixels(mem, bitmap, tw, th)
    finally:
        _gdi32.SelectObject(mem, old)
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(mem)
        _user32.ReleaseDC(None, screen)
    return (tw, th, pixels)


def grab_window(hwnd: int, width: int, height: int, max_w: int = 320, max_h: int = 200):
    """A scaled-down picture of one window's own content (even if other windows cover it)."""
    if width <= 0 or height <= 0:
        return None
    screen = _user32.GetDC(None)
    full_dc = _gdi32.CreateCompatibleDC(screen)
    full_bmp = _gdi32.CreateCompatibleBitmap(screen, width, height)
    full_old = _gdi32.SelectObject(full_dc, full_bmp)
    small_dc = small_bmp = small_old = None
    try:
        if not _user32.PrintWindow(hwnd, full_dc, PW_RENDERFULLCONTENT):
            return None
        tw, th = fit_within(width, height, max_w, max_h)
        small_dc = _gdi32.CreateCompatibleDC(screen)
        small_bmp = _gdi32.CreateCompatibleBitmap(screen, tw, th)
        small_old = _gdi32.SelectObject(small_dc, small_bmp)
        _gdi32.SetStretchBltMode(small_dc, HALFTONE)
        if not _gdi32.StretchBlt(small_dc, 0, 0, tw, th, full_dc, 0, 0, width, height, SRCCOPY):
            return None
        pixels = _read_pixels(small_dc, small_bmp, tw, th)
    finally:
        if small_dc is not None:
            _gdi32.SelectObject(small_dc, small_old)
            _gdi32.DeleteObject(small_bmp)
            _gdi32.DeleteDC(small_dc)
        _gdi32.SelectObject(full_dc, full_old)
        _gdi32.DeleteObject(full_bmp)
        _gdi32.DeleteDC(full_dc)
        _user32.ReleaseDC(None, screen)
    return None if _is_blank(pixels) else (tw, th, pixels)


def _copy_to_pixels(width: int, height: int, draw) -> bytes | None:
    """Run ``draw(dc)`` against a fresh width x height bitmap and return its BGRA pixels."""
    screen = _user32.GetDC(None)
    dc = _gdi32.CreateCompatibleDC(screen)
    bitmap = _gdi32.CreateCompatibleBitmap(screen, width, height)
    old = _gdi32.SelectObject(dc, bitmap)
    try:
        if not draw(dc):
            return None
        return _read_pixels(dc, bitmap, width, height)
    finally:
        _gdi32.SelectObject(dc, old)
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(dc)
        _user32.ReleaseDC(None, screen)


def window_pixels(hwnd: int, width: int, height: int) -> bytes | None:
    """Full-size BGRA pixels of one window's own content (even when other windows cover it, and
    for apps drawn by the graphics card, which a plain screen grab of the window shows black).
    None when the window would not draw or came out blank."""
    if width <= 0 or height <= 0:
        return None
    pixels = _copy_to_pixels(width, height, lambda dc: _user32.PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT))
    return None if pixels is None or _is_blank(pixels) else pixels


def region_pixels(x: int, y: int, width: int, height: int) -> bytes | None:
    """Full-size BGRA pixels of a rectangle of the desktop, whatever is on top of it."""
    if width <= 0 or height <= 0:
        return None

    def draw(dc):
        screen = _user32.GetDC(None)
        try:
            return _gdi32.StretchBlt(dc, 0, 0, width, height, screen, x, y, width, height, SRCCOPY | CAPTUREBLT)
        finally:
            _user32.ReleaseDC(None, screen)

    return _copy_to_pixels(width, height, draw)
