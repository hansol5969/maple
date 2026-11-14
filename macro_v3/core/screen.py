"""게임 창 찾기 + 화면 캡처.

좌표 기준은 전부 **게임 창 클라이언트 영역** (제목 표시줄/테두리 제외).
창을 옮기거나 다른 모니터로 가도 클라이언트 기준 좌표는 그대로라서
UI·미니맵 좌표를 해상도/창 위치와 무관하게 다룰 수 있습니다.
"""
import ctypes
from ctypes import wintypes as wt

import cv2
import mss
import numpy as np

import config as C
from . import runtime as rt

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_user32.EnumWindows.argtypes = (_EnumWindowsProc, wt.LPARAM)
_user32.EnumWindows.restype = wt.BOOL
_user32.GetWindowTextLengthW.argtypes = (wt.HWND,)
_user32.GetWindowTextW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
_user32.IsWindowVisible.argtypes = (wt.HWND,)
_user32.IsIconic.argtypes = (wt.HWND,)
_user32.IsWindow.argtypes = (wt.HWND,)
_user32.GetClientRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
_user32.ClientToScreen.argtypes = (wt.HWND, ctypes.POINTER(wt.POINT))
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetAncestor.argtypes = (wt.HWND, wt.UINT)
_user32.GetAncestor.restype = wt.HWND
_user32.SetForegroundWindow.argtypes = (wt.HWND,)
_user32.ShowWindow.argtypes = (wt.HWND, ctypes.c_int)

class _FLASHWINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.UINT), ('hwnd', wt.HWND), ('dwFlags', wt.DWORD),
                ('uCount', wt.UINT), ('dwTimeout', wt.DWORD)]


_user32.FlashWindowEx.argtypes = (ctypes.POINTER(_FLASHWINFO),)
_GA_ROOTOWNER = 3
_SW_RESTORE = 9


def _client_rect(hwnd):
    r = wt.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    pt = wt.POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return pt.x, pt.y, r.right - r.left, r.bottom - r.top


def _window_title(hwnd) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ''
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


class GameWindow:
    def __init__(self, keyword: str = C.GAME_WINDOW_TITLE):
        self.keyword = keyword
        self.hwnd = None
        self.title = ''
        self.left = self.top = 0
        self.width = self.height = 0

    @property
    def size(self) -> tuple:
        return self.width, self.height

    def find(self) -> bool:
        """제목에 keyword 가 들어간 창 중 클라이언트 영역이 가장 큰 것."""
        kw = self.keyword.lower()
        found = []

        def cb(hwnd, _lparam):
            try:
                if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                    return True
                title = _window_title(hwnd)
                if kw in title.lower():
                    r = _client_rect(hwnd)
                    if r and r[2] >= 200 and r[3] >= 150:
                        found.append((r[2] * r[3], hwnd, title, r))
            except Exception:
                pass
            return True

        proc = _EnumWindowsProc(cb)
        _user32.EnumWindows(proc, 0)
        if not found:
            return False
        found.sort(key=lambda f: -f[0])
        _, self.hwnd, self.title, r = found[0]
        self.left, self.top, self.width, self.height = r
        return True

    def refresh(self) -> dict:
        """창 위치/크기 다시 읽기. 반환: {'ok', 'moved', 'resized'}."""
        old = (self.left, self.top, self.width, self.height)
        ok = False
        if self.hwnd and _user32.IsWindow(self.hwnd) and not _user32.IsIconic(self.hwnd):
            r = _client_rect(self.hwnd)
            if r and r[2] >= 200 and r[3] >= 150:
                self.left, self.top, self.width, self.height = r
                ok = True
        if not ok:
            ok = self.find()
        new = (self.left, self.top, self.width, self.height)
        moved = ok and old[:2] != new[:2]
        resized = ok and old[2:] != new[2:]
        if moved or resized:
            rt.log(f'[window] 클라이언트 {old} → {new}')
        return {'ok': ok, 'moved': moved, 'resized': resized}

    def to_screen(self, x: float, y: float) -> tuple:
        return self.left + int(round(x)), self.top + int(round(y))

    def is_foreground(self) -> bool:
        if not self.hwnd:
            return False
        fg = _user32.GetForegroundWindow()
        if not fg:
            return False
        return fg == self.hwnd or _user32.GetAncestor(fg, _GA_ROOTOWNER) == self.hwnd

    def activate(self) -> bool:
        """게임 창을 맨 앞으로 (실패할 수 있음 — 그땐 사용자가 클릭)."""
        if not self.hwnd:
            return False
        try:
            if _user32.IsIconic(self.hwnd):
                _user32.ShowWindow(self.hwnd, _SW_RESTORE)
            _user32.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        return self.is_foreground()

    def flash(self) -> None:
        """작업표시줄의 게임 창을 깜빡여서 알림 (창을 앞으로 가져올 때까지)."""
        if not self.hwnd:
            return
        try:
            fi = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), self.hwnd, 0x3 | 0xC, 0, 0)
            _user32.FlashWindowEx(ctypes.byref(fi))
        except Exception:
            pass

    def describe(self) -> str:
        return f'"{self.title}" 클라이언트 {self.width}x{self.height} @ ({self.left},{self.top})'


_MSS = getattr(mss, 'MSS', None) or mss.mss


class Capture:
    """게임 클라이언트 기준 영역 캡처. 기본 mss, 검은 화면만 나오는 환경이면 PIL 로 전환."""

    def __init__(self, win: GameWindow):
        self.win = win
        self.use_pil = False
        self._sct = None

    def _grab_abs(self, left, top, w, h) -> np.ndarray:
        if not self.use_pil:
            if self._sct is None:
                self._sct = _MSS()
            raw = np.asarray(self._sct.grab({'left': int(left), 'top': int(top),
                                             'width': int(w), 'height': int(h)}))
            return cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=(left, top, left + w, top + h), all_screens=True)
        return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)

    def grab(self, x: float = 0, y: float = 0, w: float = None, h: float = None) -> np.ndarray:
        """클라이언트 좌표 (x, y, w, h) 영역. 창 밖으로 나간 부분은 잘림."""
        W, H = self.win.width, self.win.height
        if w is None:
            w = W - x
        if h is None:
            h = H - y
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(W, int(x + w)), min(H, int(y + h))
        if x1 <= x0 or y1 <= y0:
            return np.zeros((max(1, int(h)), max(1, int(w)), 3), np.uint8)
        return self._grab_abs(self.win.left + x0, self.win.top + y0, x1 - x0, y1 - y0)

    def probe(self) -> str:
        """캡처 방식 결정 — mss 로 잡은 게 새까마면 PIL(all_screens) 로."""
        self.use_pil = False
        try:
            if float(self.grab().mean()) >= 8:
                return 'mss'
        except Exception as e:
            rt.log(f'[capture] mss 실패: {e}')
        self.use_pil = True
        try:
            if float(self.grab().mean()) >= 8:
                return 'pil'
        except Exception as e:
            rt.log(f'[capture] PIL 실패: {e}')
        self.use_pil = False
        return 'mss (화면이 너무 어두움 — 게임 화면이 보이는지 확인)'
