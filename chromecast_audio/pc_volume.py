"""Mute / unmute this PC's own output while casting.

WASAPI loopback captures the mix *before* the endpoint mute is applied, so the
Chromecast keeps getting full-level audio while the PC itself stays silent.
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import threading
import zlib
from ctypes import wintypes

log = logging.getLogger(__name__)

E_RENDER = 0
DEVICE_STATE_ACTIVE = 1
SYNCHRONIZE = 0x00100000


def _kernel32():
    k32 = ctypes.WinDLL("kernel32")   # our own instance, so these signatures stay local
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenMutexW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


class MuteClaim:
    """Marks that a running copy of the app has this PC muted.

    A named mutex: Windows drops it when its process ends, even after a crash,
    so another copy can tell a mute still in use from one left behind.
    """

    def __init__(self, settings_path: str):
        key = os.path.normcase(os.path.abspath(settings_path))
        self.name = f"Local\\ChromecastAudio.Muting-{zlib.crc32(key.encode('utf-8')):08x}"
        self._handle = None

    def hold(self) -> None:
        if self._handle is None:
            self._handle = _kernel32().CreateMutexW(None, False, self.name)

    def release(self) -> None:
        if self._handle:
            _kernel32().CloseHandle(self._handle)
        self._handle = None

    def held(self) -> bool:
        k32 = _kernel32()
        handle = k32.OpenMutexW(SYNCHRONIZE, False, self.name)
        if not handle:
            return False
        k32.CloseHandle(handle)
        return True


def _run_com(fn):
    """Run ``fn`` on a fresh thread with COM initialised; return its result."""
    result: dict = {}

    def worker():
        import comtypes

        comtypes.CoInitialize()
        try:
            result["value"] = fn()
        except Exception as e:
            result["error"] = e
        finally:
            gc.collect()
            comtypes.CoUninitialize()

    t = threading.Thread(target=worker, name="pc-volume", daemon=True)
    t.start()
    t.join(10)
    if "error" in result:
        raise result["error"]
    if "value" not in result:
        raise TimeoutError("Windows audio didn't answer")
    return result["value"]


def _endpoint(device_name: str):
    """Volume control of the named device (None if it isn't connected), or of the default one for ""."""
    from pycaw.pycaw import AudioUtilities

    if not device_name:
        return AudioUtilities.GetSpeakers().EndpointVolume
    for dev in AudioUtilities.GetAllDevices(data_flow=E_RENDER, device_state=DEVICE_STATE_ACTIVE):
        if dev is not None and dev.FriendlyName == device_name:
            return dev.EndpointVolume
    return None


def default_output_name() -> str:
    """Friendly name of the current Windows default playback device."""

    def do():
        from pycaw.pycaw import AudioUtilities

        return AudioUtilities.GetSpeakers().FriendlyName or ""

    try:
        return _run_com(do) or ""
    except Exception as e:
        log.debug("default_output_name failed: %s", e)
        return ""


def mute(device_name: str) -> bool:
    """Mute the device. Returns True only if it was unmuted before (i.e. we changed it)."""

    def do():
        ev = _endpoint(device_name)
        if ev is None or ev.GetMute():
            return False
        ev.SetMute(1, None)
        return True

    try:
        changed = bool(_run_com(do))
        log.info("Muted PC output %r (changed=%s)", device_name, changed)
        return changed
    except Exception as e:
        log.warning("Could not mute %r: %s", device_name, e)
        return False


def unmute(device_name: str) -> bool:
    """False if it could not be done now: Windows keeps the mute of an unplugged device, so try again later."""

    def do():
        ev = _endpoint(device_name)
        if ev is None:
            return False
        ev.SetMute(0, None)
        return True

    try:
        done = bool(_run_com(do))
    except Exception as e:
        log.warning("Could not unmute %r: %s", device_name, e)
        return False
    if done:
        log.info("Unmuted PC output %r", device_name)
    return done
