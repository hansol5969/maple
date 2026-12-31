"""키보드/마우스 입력 — SendInput 스캔코드.

메이플 월드는 pydirectinput / keyboard 모듈 입력을 일부 키(s, x)에서 못 받아서
DirectInput 스캔코드를 SendInput 으로 직접 보냅니다 (macro_red 에서 검증된 방식).
"""
import ctypes
import math
import random
import time
from ctypes import wintypes as wt

import config as C
from . import runtime as rt

_user32 = ctypes.WinDLL('user32', use_last_error=True)

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_SCANCODE = 0x0008
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wt.WORD), ('wScan', wt.WORD), ('dwFlags', wt.DWORD),
                ('time', wt.DWORD), ('dwExtraInfo', wt.WPARAM)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wt.LONG), ('dy', wt.LONG), ('mouseData', wt.DWORD),
                ('dwFlags', wt.DWORD), ('time', wt.DWORD), ('dwExtraInfo', wt.WPARAM)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', wt.DWORD), ('wParamL', wt.WORD), ('wParamH', wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('ki', _KEYBDINPUT), ('mi', _MOUSEINPUT), ('hi', _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [('type', wt.DWORD), ('u', _INPUTUNION)]


_user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_user32.SendInput.restype = wt.UINT
_user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
_user32.SetCursorPos.restype = wt.BOOL
_user32.GetCursorPos.argtypes = (ctypes.POINTER(wt.POINT),)
_user32.GetCursorPos.restype = wt.BOOL

# DirectInput 스캔코드 (US 배열)
SCAN = {
    'a': 0x1E, 'b': 0x30, 'c': 0x2E, 'd': 0x20, 'e': 0x12, 'f': 0x21, 'g': 0x22,
    'h': 0x23, 'i': 0x17, 'j': 0x24, 'k': 0x25, 'l': 0x26, 'm': 0x32, 'n': 0x31,
    'o': 0x18, 'p': 0x19, 'q': 0x10, 'r': 0x13, 's': 0x1F, 't': 0x14, 'u': 0x16,
    'v': 0x2F, 'w': 0x11, 'x': 0x2D, 'y': 0x15, 'z': 0x2C,
    '1': 0x02, '2': 0x03, '3': 0x04, '4': 0x05, '5': 0x06,
    '6': 0x07, '7': 0x08, '8': 0x09, '9': 0x0A, '0': 0x0B,
    '-': 0x0C, '=': 0x0D, '[': 0x1A, ']': 0x1B, ';': 0x27, "'": 0x28,
    ',': 0x33, '.': 0x34, '/': 0x35, '`': 0x29, '\\': 0x2B,
    'space': 0x39, 'enter': 0x1C, 'esc': 0x01, 'tab': 0x0F, 'backspace': 0x0E,
    'shift': 0x2A, 'ctrl': 0x1D, 'alt': 0x38,
    'f1': 0x3B, 'f2': 0x3C, 'f3': 0x3D, 'f4': 0x3E, 'f5': 0x3F, 'f6': 0x40,
    'f7': 0x41, 'f8': 0x42, 'f9': 0x43, 'f10': 0x44, 'f11': 0x57, 'f12': 0x58,
    'left': 0x4B, 'right': 0x4D, 'up': 0x48, 'down': 0x50,
    'insert': 0x52, 'delete': 0x53, 'home': 0x47, 'end': 0x4F, 'pgup': 0x49, 'pgdn': 0x51,
}
_EXTENDED = {'left', 'right', 'up', 'down', 'insert', 'delete', 'home', 'end', 'pgup', 'pgdn'}

DRY_RUN = False   # True면 실제 입력 안 보냄 (run.py --dry)
_down: set = set()


def unknown_keys(keys) -> list:
    return [k for k in keys if k not in SCAN]


def _send_key(key: str, up: bool) -> None:
    sc = SCAN.get(key)
    if sc is None:
        raise ValueError(f'지원하지 않는 키: {key!r} — core/inputs.py SCAN 표에 추가 필요')
    if DRY_RUN:
        return
    flags = _KEYEVENTF_SCANCODE | (_KEYEVENTF_KEYUP if up else 0)
    if key in _EXTENDED:
        flags |= _KEYEVENTF_EXTENDEDKEY
    inp = _INPUT(type=_INPUT_KEYBOARD)
    inp.u.ki = _KEYBDINPUT(0, sc, flags, 0, 0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


facing = None      # 마지막으로 누른 좌우 방향 = 캐릭이 보는 쪽 (텔포는 보는 쪽으로 나감)
facing_ts = 0.0


def key_down(key: str) -> None:
    global facing, facing_ts
    _send_key(key, up=False)
    _down.add(key)
    if key in ('left', 'right') and key != facing:
        facing = key
        facing_ts = time.time()


last_up = {}   # 키 → 마지막으로 뗀 시각 (텔포 직후 다른 텔포/위 키가 씹히는 걸 피하는 데 씀)


def key_up(key: str) -> None:
    _send_key(key, up=True)
    _down.discard(key)
    last_up[key] = time.time()


def tap(key: str, dur: float = 0.05) -> None:
    """눌렀다 떼기. 떼고 나서 짧게 쉬어 다음 입력과 겹치지 않게."""
    key_down(key)
    rt.rsleep(dur, 0.35)
    key_up(key)
    rt.rsleep(0.02, 0.2)


def release_everything() -> None:
    """이 프로세스가 누른 채로 둔 키 전부 떼기 — 종료/정지/예외 시 안전장치."""
    for k in list(_down):
        try:
            key_up(k)
        except Exception:
            pass
    held.reset()


class Held:
    """계속 누르고 있는 키 상태 — 방향 / 공격 / 텔포 (사냥 패트롤용)."""

    def __init__(self):
        self.direction = None
        self.attack = False
        self.teleport = False

    def reset(self) -> None:
        self.direction = None
        self.attack = False
        self.teleport = False

    def hold_dir(self, d: str) -> None:
        if self.direction == d:
            return
        if self.direction:
            key_up(self.direction)
        key_down(d)
        self.direction = d

    def release_dir(self) -> None:
        if self.direction:
            key_up(self.direction)
            self.direction = None

    def hold_attack(self) -> None:
        if not self.attack:
            key_down(C.KEY_ATTACK)
            self.attack = True

    def release_attack(self) -> None:
        if self.attack:
            key_up(C.KEY_ATTACK)
            self.attack = False

    def hold_tp(self) -> None:
        if not self.teleport:
            key_down(C.KEY_TELEPORT)
            self.teleport = True

    def release_tp(self) -> None:
        if self.teleport:
            key_up(C.KEY_TELEPORT)
            self.teleport = False

    def hold_all(self, d: str) -> None:
        """방향 + 텔포 + 공격 hold (macro_red 패트롤 방식).
        캐릭이 반대쪽을 보고 있으면 방향키를 먼저 누르고 잠깐 뒤 텔포 — 동시에 누르면 텔포가 돌아서기 전 보던 쪽으로 나감
        (죽은나무의 숲 IV: 끝에서 안쪽으로 피하려다 함정 쪽으로 텔포해서 빠진 적 있음)."""
        self.hold_dir(d)
        turn_before_tp(d)
        self.hold_tp()
        self.hold_attack()

    def release_all(self) -> None:
        self.release_dir()
        self.release_tp()
        self.release_attack()


held = Held()


def turn_before_tp(d: str) -> None:
    """d 쪽 방향키를 막 눌렀다면(캐릭이 아직 돌아서는 중) 텔포 전에 TURN_SEC 기다림."""
    wait = C.TURN_SEC - (time.time() - facing_ts) if facing == d else C.TURN_SEC
    if wait > 0:
        time.sleep(wait * random.uniform(1.0, 1.3))


# ============================================================
# 마우스
# ============================================================
def cursor_pos() -> tuple:
    pt = wt.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def cursor_to(x: float, y: float) -> None:
    if DRY_RUN:
        return
    _user32.SetCursorPos(int(round(x)), int(round(y)))


def _mouse(flags: int) -> None:
    if DRY_RUN:
        return
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.u.mi = _MOUSEINPUT(0, 0, 0, flags, 0, 0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def click(x: float, y: float, double: bool = False) -> None:
    """화면 절대 좌표 클릭. 타이밍은 게임이 더블클릭을 안정적으로 인식하는 값 (macro_red 검증)."""
    cursor_to(x, y)
    time.sleep(0.08)
    _mouse(_MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.04)
    _mouse(_MOUSEEVENTF_LEFTUP)
    if double:
        time.sleep(0.12)
        _mouse(_MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.04)
        _mouse(_MOUSEEVENTF_LEFTUP)


def smooth_move(x: float, y: float, dur: float = None) -> None:
    """사람처럼 부드럽게 커서 이동 (캡차 클릭용)."""
    if DRY_RUN:
        return
    sx, sy = cursor_pos()
    dur = dur if dur is not None else random.uniform(0.15, 0.30)
    steps = max(8, int(dur / 0.012))
    for i in range(1, steps + 1):
        e = 0.5 - 0.5 * math.cos(math.pi * i / steps)
        cursor_to(sx + (x - sx) * e, sy + (y - sy) * e)
        time.sleep(dur / steps)


def human_click(x: float, y: float, jitter: int = 2, hold: float = 0.05) -> None:
    jx = x + random.randint(-jitter, jitter)
    jy = y + random.randint(-jitter, jitter)
    smooth_move(jx, jy)
    time.sleep(random.uniform(0.05, 0.15))
    _mouse(_MOUSEEVENTF_LEFTDOWN)
    time.sleep(hold + random.uniform(0, 0.05))
    _mouse(_MOUSEEVENTF_LEFTUP)
