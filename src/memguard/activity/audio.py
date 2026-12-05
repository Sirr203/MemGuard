"""Active WASAPI audio session detection via ctypes COM (zero external deps)."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wintypes
import sys
import uuid


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _Guid:
    return _Guid.from_buffer_copy(uuid.UUID(text).bytes_le)


_CLSID_MM_DEVICE_ENUMERATOR = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMM_DEVICE_ENUMERATOR = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAUDIO_SESSION_MANAGER2 = _guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_IAUDIO_SESSION_CONTROL2 = _guid("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
_CLSCTX_ALL = 23
_COINIT_MULTITHREADED = 0x0
_AUDIO_SESSION_STATE_ACTIVE = 1

_OLE32: ctypes.WinDLL | None = None


def _get_ole32() -> ctypes.WinDLL:
    global _OLE32
    if _OLE32 is not None:
        return _OLE32
    ole32 = ctypes.WinDLL("ole32", use_last_error=False)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_Guid),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Guid),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    _OLE32 = ole32
    return _OLE32


def _vcall(ptr: ctypes.c_void_p, slot: int, restype: object, *argtypes: object) -> object:
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])
    return fn


def _release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        with contextlib.suppress(Exception):
            fn = _vcall(ptr, 2, wintypes.ULONG)
            fn(ptr)  # type: ignore[operator]
        ptr.value = None


def get_active_audio_pids() -> set[int]:
    """Return PIDs currently owning an active audio render session."""
    if sys.platform != "win32":
        return set()

    ole32 = _get_ole32()
    co_hr = int(ole32.CoInitializeEx(None, _COINIT_MULTITHREADED))
    should_uninit = co_hr in (0, 1)  # S_OK or S_FALSE

    p_enum = ctypes.c_void_p()
    p_dev = ctypes.c_void_p()
    p_mgr = ctypes.c_void_p()
    p_sess_enum = ctypes.c_void_p()
    active_pids: set[int] = set()

    try:
        hr = int(
            ole32.CoCreateInstance(
                ctypes.byref(_CLSID_MM_DEVICE_ENUMERATOR),
                None,
                _CLSCTX_ALL,
                ctypes.byref(_IID_IMM_DEVICE_ENUMERATOR),
                ctypes.byref(p_enum),
            )
        )
        if hr < 0 or not p_enum.value:
            return active_pids

        # IMMDeviceEnumerator::GetDefaultAudioEndpoint (eRender=0, eConsole=0) -> slot 4
        hr = int(
            _vcall(  # type: ignore[operator]
                p_enum,
                4,
                ctypes.c_long,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )(p_enum, 0, 0, ctypes.byref(p_dev))
        )
        if hr < 0 or not p_dev.value:
            return active_pids

        # IMMDevice::Activate -> slot 3
        hr = int(
            _vcall(  # type: ignore[operator]
                p_dev,
                3,
                ctypes.c_long,
                ctypes.POINTER(_Guid),
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(
                p_dev,
                ctypes.byref(_IID_IAUDIO_SESSION_MANAGER2),
                _CLSCTX_ALL,
                None,
                ctypes.byref(p_mgr),
            )
        )
        if hr < 0 or not p_mgr.value:
            return active_pids

        # IAudioSessionManager2::GetSessionEnumerator -> slot 5
        hr = int(
            _vcall(p_mgr, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(  # type: ignore[operator]
                p_mgr, ctypes.byref(p_sess_enum)
            )
        )
        if hr < 0 or not p_sess_enum.value:
            return active_pids

        count = ctypes.c_int(0)
        hr = int(
            _vcall(p_sess_enum, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(  # type: ignore[operator]
                p_sess_enum, ctypes.byref(count)
            )
        )
        if hr < 0:
            return active_pids

        for idx in range(max(0, count.value)):
            p_ctl = ctypes.c_void_p()
            p_ctl2 = ctypes.c_void_p()
            try:
                hr = int(
                    _vcall(  # type: ignore[operator]
                        p_sess_enum,
                        4,
                        ctypes.c_long,
                        ctypes.c_int,
                        ctypes.POINTER(ctypes.c_void_p),
                    )(p_sess_enum, idx, ctypes.byref(p_ctl))
                )
                if hr < 0 or not p_ctl.value:
                    continue

                state = ctypes.c_int(0)
                hr = int(
                    _vcall(p_ctl, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(  # type: ignore[operator]
                        p_ctl, ctypes.byref(state)
                    )
                )
                if hr < 0 or state.value != _AUDIO_SESSION_STATE_ACTIVE:
                    continue

                hr = int(
                    _vcall(  # type: ignore[operator]
                        p_ctl,
                        0,
                        ctypes.c_long,
                        ctypes.POINTER(_Guid),
                        ctypes.POINTER(ctypes.c_void_p),
                    )(p_ctl, ctypes.byref(_IID_IAUDIO_SESSION_CONTROL2), ctypes.byref(p_ctl2))
                )
                if hr < 0 or not p_ctl2.value:
                    continue

                pid = wintypes.DWORD(0)
                hr = int(
                    _vcall(p_ctl2, 14, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(  # type: ignore[operator]
                        p_ctl2, ctypes.byref(pid)
                    )
                )
                if hr >= 0 and pid.value > 0:
                    active_pids.add(int(pid.value))
            finally:
                _release(p_ctl2)
                _release(p_ctl)

        return active_pids
    except Exception:
        return active_pids
    finally:
        _release(p_sess_enum)
        _release(p_mgr)
        _release(p_dev)
        _release(p_enum)
        if should_uninit:
            with contextlib.suppress(Exception):
                ole32.CoUninitialize()
