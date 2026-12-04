"""Mute / unmute this PC's own output while casting.

WASAPI loopback captures the mix *before* the endpoint mute is applied, so the
Chromecast keeps getting full-level audio while the PC itself stays silent.
"""

from __future__ import annotations

import gc
import logging
import threading

log = logging.getLogger(__name__)

E_RENDER = 0
DEVICE_STATE_ACTIVE = 1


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
    return result.get("value")


def _endpoint(device_name: str):
    from pycaw.pycaw import AudioUtilities

    if device_name:
        for dev in AudioUtilities.GetAllDevices(data_flow=E_RENDER, device_state=DEVICE_STATE_ACTIVE):
            if dev is not None and dev.FriendlyName == device_name:
                return dev.EndpointVolume
    return AudioUtilities.GetSpeakers().EndpointVolume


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
        if ev.GetMute():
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


def unmute(device_name: str) -> None:
    def do():
        _endpoint(device_name).SetMute(0, None)

    try:
        _run_com(do)
        log.info("Unmuted PC output %r", device_name)
    except Exception as e:
        log.warning("Could not unmute %r: %s", device_name, e)
