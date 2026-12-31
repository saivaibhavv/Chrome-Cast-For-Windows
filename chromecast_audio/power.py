"""Keep Windows from slowing the app down, or putting the screen to sleep, while it casts.

Casting mostly happens with the window hidden in the tray, which is when Windows saves power on an
app: coarse timers (15 ms instead of 1 ms) and the slow cores. Both turn into stutter on the TV.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

log = logging.getLogger(__name__)

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
PROCESS_POWER_THROTTLING = 4                    # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
NORMAL_PRIORITY, ABOVE_NORMAL_PRIORITY = 0x20, 0x8000
THROTTLE_SPEED, THROTTLE_TIMERS = 0x1, 0x4      # EXECUTION_SPEED, IGNORE_TIMER_RESOLUTION


class _ThrottlingState(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]


def _set_throttling(control_mask: int) -> bool:
    """The power savings named in ``control_mask`` are switched off; the rest is left to Windows."""
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    state = _ThrottlingState(1, control_mask, 0)
    return bool(k32.SetProcessInformation(k32.GetCurrentProcess(), PROCESS_POWER_THROTTLING,
                                          ctypes.byref(state), ctypes.sizeof(state)))


def _set_priority(priority: int) -> None:
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.SetPriorityClass(k32.GetCurrentProcess(), priority)


class CastingPower:
    """Call from one long-lived thread: Windows ties the stay-awake request to the thread that made it."""

    def __init__(self):
        self.active = False
        self.screen = False

    def hold(self, screen: bool) -> None:
        """Full speed while casting; with ``screen``, the display also stays on (a display that turns
        off, or the lock screen that follows, leaves nothing to show)."""
        if self.active and screen == self.screen:
            return
        try:
            if not self.active:
                ctypes.windll.winmm.timeBeginPeriod(1)
                _set_priority(ABOVE_NORMAL_PRIORITY)        # a busy PC must not make the sound stutter
                if not (_set_throttling(THROTTLE_SPEED | THROTTLE_TIMERS) or _set_throttling(THROTTLE_SPEED)):
                    log.debug("Power throttling could not be changed")       # Windows 10 before 1709
            flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if screen else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        except Exception as e:
            log.debug("Power request failed: %s", e)
        self.active, self.screen = True, screen

    def release(self) -> None:
        if not self.active:
            return
        self.active = self.screen = False
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(ES_CONTINUOUS))
            _set_throttling(0)
            _set_priority(NORMAL_PRIORITY)
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception as e:
            log.debug("Power request failed: %s", e)
