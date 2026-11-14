"""DPI 인식 — 듀얼/세로/고배율 모니터에서 좌표가 가상화되지 않도록 물리 픽셀 기준으로."""
import ctypes
import sys

_done = False


def set_dpi_awareness() -> None:
    global _done
    if _done or sys.platform != 'win32':
        return
    _done = True
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = (ctypes.c_void_p,)
        fn.restype = ctypes.c_int
        if fn(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
    except AttributeError:
        pass
