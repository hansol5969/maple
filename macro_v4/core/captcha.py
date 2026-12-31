"""거짓말 탐지기 감지 + 자동 풀이 + '통과' 안내창 처리.

흐름
  1) LIE_CHECK_SEC 마다 화면 가운데에서 lie_title 매칭 (여러 배율 → 한 번 찾으면 배율 고정·저장)
  2) 감지 → 키 전부 떼고 word 솔버로 최대 LIE_AUTO_RETRIES 번 자동 풀이
  3) 안내창(con)이 뜨면 ENTER 로 닫음 (안내창이 실제로 있을 때만 — 채팅창 열림 방지)
  4) 자동 풀이가 안 되면(투명 도형 캡차 등) 경보음 울리며 사람이 풀 때까지 대기
"""
import os
import time
from datetime import datetime

import cv2

import config as C
from . import alert
from . import inputs as io
from . import runtime as rt
from .profiles import cache_get, cache_set
from .lie2 import Lie2Detector
from .templates import ScaledTemplate
from .word_solver import WordSolver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, 'assets')
DIAG_DIR = os.path.join(ROOT, 'logs', 'diag')


class Captcha:
    def __init__(self, win, cap, pos_fn=None):
        self.win = win
        self.cap = cap
        self.pos_fn = pos_fn or (lambda: None)
        self.lie = ScaledTemplate(os.path.join(ASSETS, 'lie_title.png'), C.TEMPLATE_REF_CLIENT_H, 'lie')
        self.con = ScaledTemplate(os.path.join(ASSETS, 'lie_con.png'), C.TEMPLATE_REF_CLIENT_H, 'con')
        self.solver = WordSolver(log=rt.log) if C.LIE_AUTO_RETRIES > 0 else None   # v4: 자동 풀이 안 함
        self.lie2 = Lie2Detector() if C.LIE2_ENABLED else None
        self.next_lie2 = 0.0
        self._lie2_n = 0
        self._defer_since = None
        self.next_lie = 0.0
        self.con_until = 0.0
        self.next_con = 0.0
        self._diag_ts = 0.0
        self._checks = 0
        self._lie_scale = None
        self._con_scale = None
        self._res_key = None
        self.on_resolution()

    # ---------- 해상도별 배율 고정값 ----------
    def on_resolution(self) -> None:
        key = f'{self.win.width}x{self.win.height}'
        if key == self._res_key:
            return
        self._res_key = key
        for t in (self.lie, self.con):
            s = cache_get('template_scale', f'{key}:{t.name}')
            if s:
                t.lock(s)
            else:
                t.unlock()

    def _remember(self, t: ScaledTemplate, s: float) -> None:
        if t.locked is None and s:
            t.lock(s)
            cache_set('template_scale', f'{self._res_key}:{t.name}', round(s, 4))
            rt.log(f'[captcha] {t.name} 템플릿 배율 {s:.3f} 고정 ({self._res_key})')

    @property
    def enabled(self) -> bool:
        return self.lie.ok

    def _center(self):
        W, H = self.win.width, self.win.height
        return int(W * 0.20), int(H * 0.10), int(W * 0.60), int(H * 0.65)

    # ---------- 감지 ----------
    def lie_check(self, save_diag: bool = True):
        """(감지 여부, 클라이언트 좌표 박스)."""
        if not self.lie.ok:
            return False, None
        x, y, w, h = self._center()
        img = self.cap.grab(x, y, w, h)
        self._checks += 1
        v, box, s = self.lie.match(img, self.win.height, explore=(self._checks % 10 == 0))
        if (save_diag and box is not None and v >= C.LIE_DIAG_THRESHOLD
                and time.time() - self._diag_ts > C.LIE_DIAG_INTERVAL_SEC):
            self._diag_ts = time.time()
            self._save_diag(f'lie_s{v:.2f}')
        if v >= C.LIE_THRESHOLD and box is not None:
            self._lie_scale = s
            return True, (box[0] + x, box[1] + y, box[2], box[3])
        return False, None

    def lie_visible(self) -> bool:
        return self.lie_check(save_diag=False)[0]

    def con_visible(self) -> bool:
        if not self.con.ok:
            return False
        x, y, w, h = self._center()
        v, box, s = self.con.match(self.cap.grab(x, y, w, h), self.win.height)
        if box is not None and v >= C.CON_THRESHOLD:
            self._con_scale = s
            return True
        return False

    def _confirmed(self, con_closed: bool = False) -> None:
        """캡차를 실제로 처리한 뒤에만 배율 고정 (오탐 배율로 굳는 것 방지)."""
        if self._lie_scale:
            self._remember(self.lie, self._lie_scale)
        if con_closed and self._con_scale:
            self._remember(self.con, self._con_scale)

    def _save_diag(self, tag: str) -> None:
        try:
            os.makedirs(DIAG_DIR, exist_ok=True)
            path = os.path.join(DIAG_DIR, f'{tag}_{datetime.now():%Y%m%d_%H%M%S}.png')
            ok, buf = cv2.imencode('.png', self.cap.grab())
            if ok:
                buf.tofile(path)
                rt.log(f'[captcha] 진단 화면 저장 {path}')
        except Exception as e:
            rt.log(f'[captcha] 진단 저장 실패: {e}')

    # ---------- 새 탐지기 (메이플어스: 덩어리 클릭 → 한글 입력) ----------
    def _input_region(self):
        W, H = self.win.width, self.win.height
        return int(W * 0.15), int(H * 0.05), int(W * 0.70), int(H * 0.75)

    def lie2_check(self, full: bool = False):
        """'click' / 'input' / None. full=False 면 두 단계 중 하나만 번갈아 (빠름)."""
        if self.lie2 is None or not self.lie2.ok:
            return None
        self._lie2_n += 1
        H = self.win.height
        if full or self._lie2_n % 2 == 1:
            v, _loc = self.lie2.click_score(self.cap.grab(), H, full=(full or self._lie2_n % 6 == 1))
            if v >= C.LIE2_THRESHOLD:
                return 'click'
        if full or self._lie2_n % 2 == 0:
            v, _box = self.lie2.input_score(self.cap.grab(*self._input_region()), H)
            if v >= C.LIE2_INPUT_THRESHOLD:
                return 'input'
        return None

    def handle_lie2(self, kind: str) -> bool:
        """자동으로 풀지 않음 — 키 전부 떼고, 경보 + 창 깜빡임으로 부르고, 사람이 다 풀 때까지 대기.
        탐지기 화면이 2초 동안 안 보이면 재개 (True). 시간 초과면 False (매크로 정지)."""
        io.held.release_all()
        io.release_everything()
        rt.log(f'[captcha] !! 새 거짓말 탐지기 ({"덩어리 클릭" if kind == "click" else "한글 입력"} 단계) — '
               f'직접 풀어 주세요. 다 풀면 자동으로 이어서 사냥 (최대 {C.LIE_MANUAL_WAIT_SEC}초)')
        self._save_diag(f'lie2_{kind}')
        self.win.flash()
        alarm = alert.Alarm(C.ALERT_TEXT_LIE)
        start = time.time()
        clear_since = None
        while not rt.stopped():
            now = time.time()
            if now - start > C.LIE_MANUAL_WAIT_SEC:
                rt.log('[captcha] 대기 시간 초과 — 매크로 정지')
                alert.say(C.ALERT_TEXT_STOP)
                for _ in range(3):
                    rt.beep(400, 250)
                return False
            alarm.tick()
            if self.lie2_check(full=True):
                clear_since = None
            else:
                clear_since = clear_since or time.time()
                if time.time() - clear_since >= 2.0:
                    rt.log(f'[captcha] 탐지기 화면 사라짐 ({time.time() - start:.0f}초) — 사냥 재개')
                    rt.wait(1.0)
                    self._watch_con()
                    return True
            time.sleep(0.3)
        return False

    # ---------- 사냥 루프용 ----------
    def poll(self, defer: bool = False) -> bool:
        """사냥 루프에서 매 사이클 호출. 무언가 처리했으면 True (키 상태 다시 잡아야 함).
        defer=True: 포탈/위+텔포 지점 근처라 무거운 검사(새 탐지기)를 잠깐(최대 3초) 미룸."""
        now = time.time()
        if self.lie2 is not None and now >= self.next_lie2:
            if defer and (self._defer_since is None or now - self._defer_since < 3.0):
                if self._defer_since is None:
                    self._defer_since = now
            else:
                self._defer_since = None
                self.next_lie2 = now + C.LIE2_CHECK_SEC
                kind = self.lie2_check()
                if kind:
                    if not self.handle_lie2(kind):
                        rt.request_stop('새 거짓말 탐지기 대기 시간 초과')
                    return True
        if self.enabled and now >= self.next_lie:
            self.next_lie = now + C.LIE_CHECK_SEC
            found, box = self.lie_check()
            if found:
                if not self.handle(box):
                    rt.request_stop('캡차 처리 실패')
                return True
        if now < self.con_until and now >= self.next_con:
            self.next_con = now + C.CON_CHECK_SEC
            if self.con_visible():
                if self.handle_con():
                    self._confirmed(con_closed=True)
                self.con_until = 0.0
                return True
        return False

    def guard(self) -> None:
        """긴 루트(낙하 복귀) 안에서 자주 호출 — 정지면 Interrupted('stop'),
        캡차가 떠 있으면 풀고 Interrupted('captcha') (루트는 중단, 사냥 루프가 이어감)."""
        rt.check_stop()
        now = time.time()
        if not self.enabled or now < self.next_lie:
            return
        self.next_lie = now + C.LIE_CHECK_SEC
        found, box = self.lie_check()
        if not found:
            return
        rt.log('[captcha] 루트 진행 중 감지 → 루트 중단하고 먼저 처리')
        io.held.release_all()
        if not self.handle(box):
            rt.request_stop('캡차 처리 실패')
            raise rt.Interrupted('stop')
        raise rt.Interrupted('captcha')

    # ---------- 처리 ----------
    def handle(self, box=None) -> bool:
        """True = 사냥 재개, False = 매크로 정지."""
        io.held.release_all()
        io.release_everything()
        rt.log('[captcha] !! 거짓말 탐지기 감지')
        rt.beep(1800, 200)
        if not rt.wait(1.5):           # 다이얼로그 그림 로딩 대기
            return False
        if self.solver is not None and self.solver.ok:
            for attempt in range(1, C.LIE_AUTO_RETRIES + 1):
                if rt.stopped():
                    return False
                found, box = self.lie_check(save_diag=False)
                if not found:
                    rt.log('[captcha] 다이얼로그 사라짐 → 재개')
                    self._watch_con()
                    return True
                rt.log(f'[captcha] 자동 풀이 #{attempt}/{C.LIE_AUTO_RETRIES}')
                rt.beep(1200, 150)
                try:
                    self.solver.solve(self.cap.grab(), self._click, lie_box=box,
                                      ui_scale=self.win.height / C.TEMPLATE_REF_CLIENT_H)
                except Exception as e:
                    rt.log(f'[captcha] 솔버 오류: {type(e).__name__}: {e}')
                if self._wait_result(5.0):
                    return True
                rt.log(f'[captcha] 풀이 확인 안 됨 (#{attempt})')
                if not rt.wait(1.5):
                    return False
        else:
            rt.log('[captcha] word 솔버 글자 템플릿 없음 → 수동 대기')
        self._save_diag('lie_unsolved')
        return self._manual_wait()

    def _click(self, x, y) -> None:
        io.human_click(*self.win.to_screen(x, y))

    def _wait_result(self, sec: float) -> bool:
        """풀이 후 안내창이 뜨거나 다이얼로그가 사라지면 성공."""
        end = time.time() + sec
        while time.time() < end:
            if rt.stopped():
                return False
            if self.con_visible():
                rt.log('[captcha] 통과 안내창 확인 — 성공')
                self._confirmed(con_closed=self.handle_con())
                return True
            time.sleep(0.3)
        if not self.lie_visible():
            rt.log('[captcha] 다이얼로그 사라짐 — 성공으로 판단')
            self._confirmed()
            if self.con_visible():
                self._confirmed(con_closed=self.handle_con())
            else:
                self._watch_con()
            return True
        return False

    def _watch_con(self) -> None:
        self.con_until = time.time() + C.CON_WATCH_SEC

    def _manual_wait(self) -> bool:
        rt.log(f'[captcha] 자동 풀이 실패 — 직접 풀어주세요 (최대 {C.LIE_MANUAL_WAIT_SEC}초 경보)')
        self.win.flash()
        alarm = alert.Alarm(C.ALERT_TEXT_LIE)
        start = time.time()
        while not rt.stopped():
            now = time.time()
            if now - start > C.LIE_MANUAL_WAIT_SEC:
                rt.log('[captcha] 대기 시간 초과')
                alert.say(C.ALERT_TEXT_STOP)
                for _ in range(3):
                    rt.beep(400, 250)
                return False
            alarm.tick()
            if not self.lie_visible():
                rt.log('[captcha] 다이얼로그 사라짐 — 3초 후 재개')
                self._confirmed()
                rt.wait(3.0)
                if self.con_visible():
                    self._confirmed(con_closed=self.handle_con())
                else:
                    self._watch_con()
                return True
            time.sleep(0.3)
        return False

    def handle_con(self) -> bool:
        """안내창 닫기 — ENTER 직전마다 안내창 재확인 (이미 닫혔는데 ENTER 치면 채팅창 열림).
        캐릭이 움직이면 안내창 오인식으로 보고 중단. ESC 는 인벤 닫힘 때문에 절대 안 씀."""
        io.held.release_all()
        rt.log('[captcha] 통과 안내창 → ENTER')
        for i in range(C.CON_MAX_ENTER):
            rt.rsleep(0.4, 0.1)
            if not self.con_visible():
                rt.log(f'[captcha] 안내창 닫힘 ({i}회)')
                rt.wait(0.5)
                return True
            io.tap('enter', 0.05)
            rt.rsleep(0.6, 0.2)
            if not self.con_visible():
                rt.log(f'[captcha] 안내창 닫힘 ({i + 1}회)')
                rt.wait(0.8)
                return True
            before = self.pos_fn()
            io.tap('right', 0.10)
            rt.rsleep(0.20, 0.05)
            after = self.pos_fn()
            if before and after and abs(after[0] - before[0]) > 1:
                rt.log('[captcha] 캐릭이 움직임 → 안내창 오인식, 진행')
                return True
        rt.log('[captcha] 안내창이 남아 있지만 사냥 재개')
        return False
