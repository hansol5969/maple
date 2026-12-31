"""공용 런타임 — 정지 플래그, 로그, 랜덤 대기, 비프음."""
import os
import random
import sys
import threading
import time
from datetime import datetime

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT, 'logs')

STOP = threading.Event()
STOP_REASON = ''


class Interrupted(Exception):
    """진행 중인 루트(상점/회수/복귀)를 즉시 끊을 때 — args[0] = 'stop' | 'captcha'."""


def stopped() -> bool:
    return STOP.is_set()


def request_stop(reason: str = '') -> None:
    global STOP_REASON
    if not STOP.is_set():
        STOP_REASON = reason
        STOP.set()
        log(f'[stop] 정지{" — " + reason if reason else ""}')


def check_stop() -> None:
    if STOP.is_set():
        raise Interrupted('stop')


_log_file = None
_log_lock = threading.Lock()


def open_log(prefix: str) -> str:
    """logs/<prefix>_<시각>.log 로 콘솔 출력 복사 시작."""
    global _log_file
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, f'{prefix}_{datetime.now():%Y%m%d_%H%M%S}.log')
    _log_file = open(path, 'w', encoding='utf-8', buffering=1)
    return path


def log(msg: str) -> None:
    line = f'{datetime.now():%H:%M:%S} {msg}'
    with _log_lock:
        try:
            print(line, flush=True)
        except Exception:
            pass
        if _log_file is not None:
            try:
                _log_file.write(line + '\n')
            except Exception:
                pass


def jitter(base: float, pct: float = 0.25) -> float:
    return base * (1.0 + random.uniform(-pct, pct))


def rsleep(base: float, pct: float = 0.25) -> None:
    time.sleep(max(0.0, jitter(base, pct)))


WAIT_JITTER = 0.0     # wait() 시간 흔들기 비율 (run.py 가 config.TIMING_JITTER 로 설정)


def wait(sec: float) -> bool:
    """sec 동안 대기 (WAIT_JITTER 만큼 랜덤으로 흔듦). 정지 요청이 오면 즉시 False."""
    if WAIT_JITTER > 0 and sec > 0:
        sec = jitter(sec, WAIT_JITTER)
    end = time.time() + sec
    while True:
        if STOP.is_set():
            return False
        left = end - time.time()
        if left <= 0:
            return True
        time.sleep(min(0.05, left))


def beep(freq: int = 1500, dur: int = 100) -> None:
    if winsound is None:
        return
    try:
        winsound.Beep(int(freq), int(dur))
    except Exception:
        pass
