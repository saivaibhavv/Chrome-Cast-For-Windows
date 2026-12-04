"""Capture everything Windows plays, using WASAPI loopback.

Talks to the Windows audio engine directly through COM (comtypes), so it has
no native dependencies and works the same on x64 and ARM64.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import POINTER, byref, c_int64, c_uint32, c_uint64, c_void_p, wintypes

import comtypes
import numpy as np
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

log = logging.getLogger(__name__)

TARGET_RATE = 48000
E_RENDER, E_CONSOLE, DEVICE_STATE_ACTIVE = 0, 0, 1
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2
WAVE_FORMAT_PCM, WAVE_FORMAT_IEEE_FLOAT, WAVE_FORMAT_EXTENSIBLE = 1, 3, 0xFFFE
REFTIMES_PER_SEC = 10_000_000


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1  # mmreg.h declares these byte-packed (sizeof == 18)
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD)]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("Format", WAVEFORMATEX), ("wValidBitsPerSample", wintypes.WORD),
                ("dwChannelMask", wintypes.DWORD), ("SubFormat", GUID)]


class IAudioClient(IUnknown):
    _iid_ = GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Initialize", (["in"], ctypes.c_int, "mode"), (["in"], wintypes.DWORD, "flags"),
                  (["in"], c_int64, "buffer"), (["in"], c_int64, "period"),
                  (["in"], POINTER(WAVEFORMATEX), "fmt"), (["in"], POINTER(GUID), "session")),
        COMMETHOD([], HRESULT, "GetBufferSize", (["out"], POINTER(c_uint32), "frames")),
        COMMETHOD([], HRESULT, "GetStreamLatency", (["out"], POINTER(c_int64), "latency")),
        COMMETHOD([], HRESULT, "GetCurrentPadding", (["out"], POINTER(c_uint32), "frames")),
        COMMETHOD([], HRESULT, "IsFormatSupported", (["in"], ctypes.c_int, "mode"),
                  (["in"], POINTER(WAVEFORMATEX), "fmt"), (["in"], POINTER(c_void_p), "closest")),
        COMMETHOD([], HRESULT, "GetMixFormat", (["out"], POINTER(POINTER(WAVEFORMATEX)), "fmt")),
        COMMETHOD([], HRESULT, "GetDevicePeriod", (["out"], POINTER(c_int64), "default"),
                  (["out"], POINTER(c_int64), "minimum")),
        COMMETHOD([], HRESULT, "Start"),
        COMMETHOD([], HRESULT, "Stop"),
        COMMETHOD([], HRESULT, "Reset"),
        COMMETHOD([], HRESULT, "SetEventHandle", (["in"], wintypes.HANDLE, "event")),
        COMMETHOD([], HRESULT, "GetService", (["in"], POINTER(GUID), "iid"),
                  (["out"], POINTER(POINTER(IUnknown)), "service")),
    ]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetBuffer", (["in"], POINTER(c_void_p), "data"),
                  (["in"], POINTER(c_uint32), "frames"), (["in"], POINTER(wintypes.DWORD), "flags"),
                  (["in"], POINTER(c_uint64), "devpos"), (["in"], POINTER(c_uint64), "qpcpos")),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "frames")),
        COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "frames")),
    ]


class IAudioRenderClient(IUnknown):
    _iid_ = GUID("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetBuffer", (["in"], c_uint32, "frames"), (["out"], POINTER(c_void_p), "data")),
        COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "frames"), (["in"], wintypes.DWORD, "flags")),
    ]


KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = GUID("{00000003-0000-0010-8000-00AA00389B71}")
_qpc_freq = ctypes.c_int64()
ctypes.windll.kernel32.QueryPerformanceFrequency(byref(_qpc_freq))


def _qpc_now_100ns() -> int:
    c = ctypes.c_int64()
    ctypes.windll.kernel32.QueryPerformanceCounter(byref(c))
    return c.value * REFTIMES_PER_SEC // _qpc_freq.value


# ------------------------------------------------------------------ devices
def _render_devices() -> list:
    from pycaw.pycaw import AudioUtilities

    return [d for d in AudioUtilities.GetAllDevices(data_flow=E_RENDER, device_state=DEVICE_STATE_ACTIVE)
            if d is not None and d.FriendlyName]


def _default_render_name() -> str:
    from pycaw.pycaw import AudioUtilities

    return AudioUtilities.GetSpeakers().FriendlyName or ""


def _with_com(fn):
    from .pc_volume import _run_com

    return _run_com(fn)


def list_output_devices() -> tuple[str, list[str]]:
    """Return (default output device name, all output device names)."""

    def do():
        return _default_render_name(), sorted(d.FriendlyName for d in _render_devices())

    return _with_com(do)


def default_output_name() -> str:
    return list_output_devices()[0]


# --------------------------------------------------------------- conversion
def to_stereo(samples: np.ndarray, channels: int) -> np.ndarray:
    """(frames*channels,) float32 interleaved -> (frames, 2) float32."""
    a = samples.reshape(-1, channels)
    if channels == 1:
        return np.repeat(a, 2, axis=1)
    if channels == 2:
        return a
    left, right = a[:, 0].copy(), a[:, 1].copy()
    k = 0.7071
    if channels == 4:                       # FL FR BL BR
        left += k * a[:, 2]
        right += k * a[:, 3]
    else:                                   # FL FR FC LFE BL BR [SL SR]
        if channels >= 3:
            left += k * a[:, 2]
            right += k * a[:, 2]
        if channels >= 6:
            left += k * a[:, 4]
            right += k * a[:, 5]
        if channels >= 8:
            left += k * a[:, 6]
            right += k * a[:, 7]
    return np.stack([left, right], axis=1)


class LoopbackCapture:
    """Streams 16-bit stereo PCM of an output device's mix to ``on_pcm``.

    ``on_pcm(pcm_bytes, captured_at)`` gets ~10 ms chunks; ``captured_at`` is
    the time.perf_counter() time of the chunk's first sample.

    A silent "keep-alive" stream is rendered to the same device: WASAPI
    loopback only delivers packets while something is playing, and the
    speaker needs a continuous stream through silence too.
    """

    def __init__(self, on_pcm: Callable[[bytes, float], None], source_name: str = ""):
        self.on_pcm = on_pcm
        self.source_name = source_name
        self.device_name = ""
        self.rate = TARGET_RATE
        self.channels = 2
        self._thread: threading.Thread | None = None
        self._running = False
        self._ready = threading.Event()
        self._error: BaseException | None = None

    def start(self) -> None:
        self._running = True
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="wasapi-capture", daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            self._running = False
            raise TimeoutError("Audio device didn't start")
        if self._error:
            raise self._error

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(2)
            self._thread = None

    # --------------------------------------------------------------- thread
    def _open_device(self):
        devices = _render_devices()
        dev = next((d for d in devices if self.source_name and d.FriendlyName == self.source_name), None)
        if dev is None:
            if self.source_name:
                log.warning("Output device %r not found, using default", self.source_name)
            from pycaw.pycaw import AudioUtilities

            dev = AudioUtilities.GetSpeakers()
        self.device_name = dev.FriendlyName or "Default output"
        return dev

    @staticmethod
    def _activate(dev) -> IAudioClient:
        return dev._dev.Activate(IAudioClient._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(IAudioClient)

    def _init_capture(self, dev):
        """Prefer letting Windows convert to 48 kHz stereo 16-bit; fall back to the mix format."""
        client = self._activate(dev)
        want = WAVEFORMATEX(WAVE_FORMAT_PCM, 2, TARGET_RATE, TARGET_RATE * 4, 4, 16, 0)
        flags = (AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                 | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY)
        try:
            client.Initialize(AUDCLNT_SHAREMODE_SHARED, flags, REFTIMES_PER_SEC // 5, 0, byref(want), None)
            return client, ("int16", 2, TARGET_RATE, 4)
        except comtypes.COMError as e:
            log.info("Auto-convert unavailable (%s); using the device mix format", e)
        client = self._activate(dev)
        mix = client.GetMixFormat()
        f = mix.contents
        is_float = f.wFormatTag == WAVE_FORMAT_IEEE_FLOAT or (
            f.wFormatTag == WAVE_FORMAT_EXTENSIBLE
            and ctypes.cast(mix, POINTER(WAVEFORMATEXTENSIBLE)).contents.SubFormat == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT)
        kind = "float32" if is_float and f.wBitsPerSample == 32 else f"int{f.wBitsPerSample}"
        fmt = (kind, f.nChannels, f.nSamplesPerSec, f.nBlockAlign)
        client.Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK, REFTIMES_PER_SEC // 5, 0, mix, None)
        ctypes.windll.ole32.CoTaskMemFree(mix)
        return client, fmt

    def _init_keepalive(self, dev):
        try:
            client = self._activate(dev)
            mix = client.GetMixFormat()
            client.Initialize(AUDCLNT_SHAREMODE_SHARED, 0, REFTIMES_PER_SEC // 10, 0, mix, None)
            ctypes.windll.ole32.CoTaskMemFree(mix)
            render = client.GetService(byref(IAudioRenderClient._iid_)).QueryInterface(IAudioRenderClient)
            size = client.GetBufferSize()
            client.Start()
            return client, render, size
        except Exception as e:  # not fatal: capture still works while audio plays
            log.warning("Keep-alive stream failed: %s", e)
            return None, None, 0

    def _convert(self, raw: bytes, kind: str, channels: int) -> bytes:
        if kind == "int16" and channels == 2:
            return raw
        if kind == "float32":
            x = np.frombuffer(raw, np.float32)
        elif kind == "int16":
            x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
        elif kind == "int32":
            x = np.frombuffer(raw, np.int32).astype(np.float32) / 2147483648
        else:  # int24 packed
            b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
            x = ((b[:, 0] << 8 | b[:, 1] << 16 | b[:, 2] << 24) >> 8).astype(np.float32) / 8388608
        st = to_stereo(x, channels)
        return (np.clip(st, -1.0, 1.0) * 32767).astype(np.int16).tobytes()

    def _run(self) -> None:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        client = ka_client = cap = render = None
        try:
            try:
                dev = self._open_device()
                ka_client, render, ka_size = self._init_keepalive(dev)
                client, (kind, channels, rate, block) = self._init_capture(dev)
                cap = client.GetService(byref(IAudioCaptureClient._iid_)).QueryInterface(IAudioCaptureClient)
                self.rate = rate
                client.Start()
                log.info("Capturing %r: %s, %d ch, %d Hz", self.device_name, kind, channels, rate)
            except Exception as e:
                self._error = e
                return
            finally:
                self._ready.set()

            data, frames, flags = c_void_p(), c_uint32(), wintypes.DWORD()
            devpos, qpcpos = c_uint64(), c_uint64()
            offset = time.perf_counter() - _qpc_now_100ns() / REFTIMES_PER_SEC
            while self._running:
                if render is not None:
                    free = ka_size - ka_client.GetCurrentPadding()
                    if free:
                        render.GetBuffer(free)
                        render.ReleaseBuffer(free, AUDCLNT_BUFFERFLAGS_SILENT)
                while cap.GetNextPacketSize():
                    cap.GetBuffer(byref(data), byref(frames), byref(flags), byref(devpos), byref(qpcpos))
                    n = frames.value
                    if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data.value:
                        raw = b"\x00" * (n * block)
                    else:
                        raw = ctypes.string_at(data.value, n * block)
                    cap.ReleaseBuffer(n)
                    if n:
                        captured_at = qpcpos.value / REFTIMES_PER_SEC + offset
                        try:
                            self.on_pcm(self._convert(raw, kind, channels), captured_at)
                        except Exception:
                            log.exception("PCM consumer failed")
                time.sleep(0.004)
        except Exception as e:
            log.warning("Capture stopped: %s", e)   # e.g. device unplugged
        finally:
            for c in (client, ka_client):
                if c is not None:
                    try:
                        c.Stop()
                    except Exception:
                        pass
            cap = render = client = ka_client = None
            comtypes.CoUninitialize()
