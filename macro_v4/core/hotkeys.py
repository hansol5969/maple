"""전역 단축키 (RegisterHotKey) — 게임 창에 포커스가 있어도 동작."""
import ctypes
import queue
import threading
import time
from ctypes import wintypes as wt

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_user32.RegisterHotKey.argtypes = (wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
_user32.RegisterHotKey.restype = wt.BOOL
_user32.UnregisterHotKey.argtypes = (wt.HWND, ctypes.c_int)
_user32.PeekMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
_user32.PeekMessageW.restype = wt.BOOL

WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK = {f'F{i}': 0x6F + i for i in range(1, 13)}


class HotkeyListener(threading.Thread):
    """bindings: [(mods, vk, name, callback 또는 None)] — callback 없으면 events 큐에 name."""

    def __init__(self, bindings):
        super().__init__(daemon=True)
        self.bindings = list(bindings)
        self.events: queue.Queue = queue.Queue()
        self.failed: list = []
        self.ready = threading.Event()
        self._halt = threading.Event()

    def run(self) -> None:
        ids = []
        for i, (mods, vk, name, _cb) in enumerate(self.bindings, start=1):
            if _user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                ids.append(i)
            else:
                self.failed.append(name)
        self.ready.set()
        msg = wt.MSG()
        try:
            while not self._halt.is_set():
                while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        idx = int(msg.wParam)
                        if 1 <= idx <= len(self.bindings):
                            _m, _v, name, cb = self.bindings[idx - 1]
                            if cb:
                                try:
                                    cb()
                                except Exception:
                                    pass
                            else:
                                self.events.put(name)
                time.sleep(0.02)
        finally:
            for i in ids:
                _user32.UnregisterHotKey(None, i)

    def start_and_wait(self) -> 'HotkeyListener':
        self.start()
        self.ready.wait(2.0)
        return self

    def poll(self):
        try:
            return self.events.get_nowait()
        except queue.Empty:
            return None

    def stop(self) -> None:
        self._halt.set()
