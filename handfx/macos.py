"""Keep macOS from throttling HandFX (App Nap) while it sits behind Ableton /
Gig Performer during a show. Uses NSProcessInfo via the Objective-C runtime;
no extra dependency. Safe no-op elsewhere."""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

_token = None


def keep_awake(reason: str = "HandFX live MIDI control") -> bool:
    global _token
    if sys.platform != "darwin" or _token is not None:
        return _token is not None
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        send0 = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
        send_str = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p
        )(addr)
        send_act = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p
        )(addr)
        sel = objc.sel_registerName
        info = send0(objc.objc_getClass(b"NSProcessInfo"), sel(b"processInfo"))
        ns_reason = send_str(
            objc.objc_getClass(b"NSString"), sel(b"stringWithUTF8String:"), reason.encode()
        )
        # NSActivityUserInitiated | NSActivityLatencyCritical
        options = 0x00FFFFFF | 0xFF00000000
        token = send_act(info, sel(b"beginActivityWithOptions:reason:"), options, ns_reason)
        send0(token, sel(b"retain"))
        _token = token
        return True
    except Exception as exc:  # never block startup on this
        print(f"[handfx] could not disable App Nap: {exc}", file=sys.stderr)
        return False
