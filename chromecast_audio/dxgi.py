"""Which GPU output shows a display, for FFmpeg's ``ddagrab`` (Desktop Duplication) capture."""

from __future__ import annotations

import ctypes
import logging
from ctypes import HRESULT, POINTER, byref, c_void_p, wintypes

from comtypes import COMMETHOD, GUID, IUnknown

log = logging.getLogger(__name__)

ROTATION_IDENTITY = 1


class OutputDesc(ctypes.Structure):
    _fields_ = [("DeviceName", wintypes.WCHAR * 32), ("DesktopCoordinates", wintypes.RECT),
                ("AttachedToDesktop", wintypes.BOOL), ("Rotation", ctypes.c_uint), ("Monitor", c_void_p)]


class IDXGIObject(IUnknown):
    _iid_ = GUID("{AEC22FB8-76F3-4639-9BE0-28EB43A67A2E}")
    _methods_ = [COMMETHOD([], HRESULT, name) for name in         # placeholders: only their position matters
                 ("SetPrivateData", "SetPrivateDataInterface", "GetPrivateData", "GetParent")]


class IDXGIOutput(IDXGIObject):
    _iid_ = GUID("{AE02EEDB-C735-4690-8D52-5A8DC20213AA}")
    _methods_ = [COMMETHOD([], HRESULT, "GetDesc", (["in"], POINTER(OutputDesc), "desc"))]


class IDXGIAdapter(IDXGIObject):
    _iid_ = GUID("{2411E7E1-12AC-4CCF-BD14-9798E8534DC0}")
    _methods_ = [COMMETHOD([], HRESULT, "EnumOutputs", (["in"], ctypes.c_uint, "index"),
                           (["in"], POINTER(POINTER(IDXGIOutput)), "output"))]


class IDXGIFactory(IDXGIObject):
    _iid_ = GUID("{7B7166EC-21C7-44AE-B21A-C9AE321AE369}")
    _methods_ = [COMMETHOD([], HRESULT, "EnumAdapters", (["in"], ctypes.c_uint, "index"),
                           (["in"], POINTER(POINTER(IDXGIAdapter)), "adapter"))]


def output_index(device: str) -> int | None:
    """Index of the output showing ``device`` (like ``\\\\.\\DISPLAY1``) on the first GPU, the one ddagrab
    uses. None if another GPU drives it, or it is rotated (ddagrab would show it on its side)."""
    try:
        factory, adapter = POINTER(IDXGIFactory)(), POINTER(IDXGIAdapter)()
        create = ctypes.WinDLL("dxgi").CreateDXGIFactory
        create.argtypes, create.restype = [POINTER(GUID), c_void_p], HRESULT
        create(byref(IDXGIFactory._iid_), byref(factory))
        factory.EnumAdapters(0, byref(adapter))
        for index in range(16):
            output, desc = POINTER(IDXGIOutput)(), OutputDesc()
            adapter.EnumOutputs(index, byref(output))           # raises after the last one
            output.GetDesc(byref(desc))
            if desc.DeviceName == device:
                return index if desc.Rotation in (0, ROTATION_IDENTITY) else None
    except Exception as e:
        log.debug("No GPU capture for %s: %s", device, e)
    return None
