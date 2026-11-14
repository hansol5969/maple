"""사냥 루프 — 순회 경로를 따라 공격하며 텔포로 이동.

경로 = 순서대로 찍은 지점들 (core/route.py). 지금 서 있는 층의 다음 지점을 향해
방향+텔포+공격을 누른 채 이동하고, 지점에 닿으면 그 지점의 동작(위+텔포 / 아래로 /
방향 전환)을 한 뒤 다음 지점으로. 어느 층에 있든 그 층의 다음 지점부터 이어서 돕니다.

매 사이클 우선순위
  0. 게임 창 포커스 (아니면 키 떼고 대기)
  1. 거짓말 탐지기 / 통과 안내창
  2. 게임 창 크기 변화 → 미니맵 다시 찾기
  3. 버프 (시작할 때 + 지속시간 끝나기 전) / 주기 스킬 (광역기 45초마다) / 펫 먹이
  4. 위치: 층 확인 → 다음 지점으로 이동 / 도착하면 동작 / 정체·경로 밖 처리
"""
import os
import random
import time

import config as C
from . import actions as act
from . import inputs as io
from . import runtime as rt
from .actions import LEFT, RIGHT, opposite, toward
from .bind import BindDetector
from .buffs import FRESH_MIN, BuffIcons
from .portal_watch import NewPortalWatch
from .route import CLEAR_NAMES


class Hunter:
    def __init__(self, session, captcha):
        self.s = session
        self.captcha = captcha
        self.route = session.prof.route()
        self.t = session.prof.tuning
        self.dir = LEFT
        self.target = 0          # 다음에 갈 지점 번호
        self.heading = None      # 지금 방향을 정할 때 목표였던 지점 번호
        self._reset_timers(time.time())
        self.next_pet = time.time() + C.PET_FEED_INTERVAL_SEC
        self.buff_next = {key: 0.0 for key, _cd, _cast in C.BUFFS} if C.BUFF_ENABLED else {}
        # 버프 아이콘 확인 (갱신됐는지 — 아이콘이 다시 전부 밝아졌는지) — profiles/buffs/<키>.png
        self.icons = None
        if C.BUFF_ENABLED and C.BUFF_VERIFY:
            try:
                self.icons = BuffIcons(session.cap, list(self.buff_next))
            except Exception as e:
                rt.log(f'[buff] 아이콘 확인 준비 실패(확인 없이 진행): {e}')
        self.buff_miss = {k: 0 for k in self.buff_next}   # 연속으로 '아이콘 없음' 실패한 횟수
        self.buff_blind = set()                            # 아이콘을 계속 못 찾아 확인을 쉬는 버프
        self.skill_next = {sk[0]: 0.0 for sk in C.SKILLS}
        self.next_win = time.time() + C.WINDOW_REFRESH_SEC
        self.next_verify = time.time() + C.MINIMAP_VERIFY_SEC
        self.next_status = 0.0
        self.lost_since = None
        self.last_lost_fix = 0.0
        self.off_since = None
        self.last_off_fix = 0.0
        self.portal_watch = NewPortalWatch(session)
        self.critical = False    # 포탈/위+텔포 지점 근처 — 무거운 화면 검사 잠깐 미룸
        self.stall_n = 0         # 같은 자리 '텔포 안 나감' 횟수
        self.stall_x = None
        self.move_gap = 0.4      # 텔포 hold 중 위치가 바뀌는 평균 간격(초) — 멈춤 판단 기준을 맞춤
        self.tp_jump = 25.0      # 텔포 한 번에 움직이는 거리 (맵 단위) — 사냥하며 실측해서 키움
        self.prev_x = None
        self.prev_f = None
        self.hold_since = 0.0    # 이동 hold 시작 시각 — 출발 직후 연속 텔포는 거리 실측에서 뺌
        self.stats = {'loop': 0, 'up': 0, 'down': 0, 'portal': 0, 'fail': 0, 'captcha': 0, 'no_up': 0}
        # 위 키 금지 구역 (맵 포탈) — (x, 층, 반경)
        self.no_up = []
        for z in session.no_up_zones():
            f = self.route.floor_of(z['y'])
            if f is None:
                f = self.route._nearest_floor(z['y'])
            self.no_up.append((z['x'], f, z['r'], z['src']))
        # 위+텔포 지점이 금지 구역 안이면 구역 밖으로 당김
        self.up_tx = {}
        for i, pt in enumerate(self.route.points):
            if pt['action'] != 'up':
                continue
            tx = pt['x']
            for zx, zf, zr, _src in self.no_up:
                if zf == self.route.pfloor[i] and abs(tx - zx) < zr:
                    tx = zx - zr - 3.0 if pt['x'] <= zx else zx + zr + 3.0
            self.up_tx[i] = tx
        # 위+텔포 허용 범위 — 지점 ±up_window, 맵 포탈 금지 구역과 겹치는 쪽은 잘라냄
        self.up_win = {}
        self.up_far = {}         # 위+텔포 지점 옆 맵 포탈 구역의 먼 쪽 경계 {i: (방향, X)} — 이 너머면 '포탈 넘어서 올라옴'
        for i, tx in self.up_tx.items():
            w = self.route.points[i].get('window', self.t['up_window'])
            lo, hi = tx - w, tx + w
            for zx, zf, zr, _src in self.no_up:
                if zf != self.route.pfloor[i] or abs(zx - tx) > w + 3 * zr:
                    continue
                if zx >= tx:
                    hi = min(hi, zx - zr - 1.0)
                    self.up_far.setdefault(i, (RIGHT, zx + zr))
                else:
                    lo = max(lo, zx + zr + 1.0)
                    self.up_far.setdefault(i, (LEFT, zx - zr))
            self.up_win[i] = (min(lo, tx), max(hi, tx))
        # 텔포가 걸리는 자리 (tuning.tp_spots) — (층, x0, x1, 방향, 걸어서 지나갈지)
        self.tp_spots = []
        for sp in self.t.get('tp_spots') or []:
            f = self.route.floor_of(float(sp['y']))
            if f is None:
                f = self.route._nearest_floor(float(sp['y']))
            self.tp_spots.append((f, float(sp['x0']), float(sp['x1']), str(sp['dir']), bool(sp.get('walk'))))
        self.spot_cool = 0.0
        self.last_floor = None   # 마지막으로 서 있던 경로 층 (발판 끝에서 떨어진 것 알아채기용)
        self.last_up_x = None        # 마지막으로 위+텔포 누른 X
        self.land_key_t = 0.0        # 층 이동 키를 마지막으로 누른 시각 (착지 공격 타이밍)
        self.bind = BindDetector(session.cap)   # 속박(좌우 연타) 상태 감지
        self.next_bind_check = 0.0
        self.cur_pass_zone = False   # 지금 하는 위+텔포 지점이 pass_zone 인지 (_change_floor 비켜나는 방향)
        self.atk_after = None    # (출발 X, 시각) — 방향 전환 뒤 그쪽으로 움직이면 공격 키 추가 (_head)
        self.atk_ready_at = 0.0  # 정리 공격 모션이 끝나는 시각 (층 이동·포탈·버프 전엔 기다림, 이동은 안 기다림)

    # ---------- 공통 ----------
    def _reset_timers(self, now: float) -> None:
        self.last_x = None
        self.last_move_ts = now
        self.last_refresh = now

    def _resume(self) -> None:
        """처리 끝난 뒤 — 타이머 리셋, 방향은 다음 사이클에 목표 보고 다시 정함."""
        if rt.stopped():
            return
        self._reset_timers(time.time())
        self.heading = None

    def _routine(self, fn, name: str):
        io.held.release_all()
        try:
            fn()
        except rt.Interrupted as e:
            rt.log(f'[hunt] {name} 중단 ({e.args[0] if e.args else ""})')
        except Exception as e:
            rt.log(f'[hunt] !! {name} 오류: {type(e).__name__}: {e}')
            io.release_everything()
        self._resume()

    def _fname(self, f) -> str:
        return self.route.floor_name(f)

    # ---------- 메인 루프 ----------
    def run(self) -> None:
        r = self.route
        rt.log(f'[hunt] 경로 {len(r)}개 지점, 층 {len(r.floors)}개 (층 판정 ±{r.floor_tol:.1f})')
        for line in r.describe():
            rt.log(f'[hunt]   {line}')
        for zx, zf, zr, src in self.no_up:
            rt.log(f'[hunt]   위 키 금지: {self._fname(zf)} X={zx:.0f} ±{zr:.0f} ({src})')
        for i, tx in self.up_tx.items():
            if abs(tx - r.points[i]['x']) > 0.5:
                rt.log(f'[hunt]   #{i + 1} 위+텔포 지점 X={r.points[i]["x"]:.0f} 이 금지 구역 안 → X={tx:.0f} 로 당겨서 사용')
        if self.buff_next:
            have = self.icons.keys if self.icons else []
            miss = [k for k in self.buff_next if k not in have]
            rt.log(f'[buff] 버프 갱신 확인(아이콘): {", ".join(have) if have else "없음"}'
                   + (f' / 아이콘 없어 확인 못 함: {", ".join(miss)} (profiles/buffs/<키>.png)' if miss else ''))
        p = self.s.read()
        if p and r.floor_of(p[1]) is not None:
            self.target = r.next_on_floor(r.floor_of(p[1]), 0, self._loop_no())
        rt.log(f'[hunt] 시작 위치 {_fmt(p)} → 목표 #{self.target + 1}')
        self._reset_timers(time.time())
        unfocused = False
        try:
            while not rt.stopped():
                now = time.time()

                # 0) 게임 창 포커스
                if C.PAUSE_WHEN_UNFOCUSED and not self.s.win.is_foreground():
                    if not unfocused:
                        unfocused = True
                        io.held.release_all()
                        rt.log('[hunt] 게임 창이 맨 앞이 아님 → 키 떼고 대기 (게임 창 클릭하면 재개)')
                    time.sleep(0.2)
                    continue
                if unfocused:
                    unfocused = False
                    rt.log('[hunt] 게임 창 포커스 복귀 → 재개')
                    self._resume()
                    continue

                # 1) 캡차
                if self.captcha.poll(defer=self.critical):
                    self.stats['captcha'] += 1
                    self._resume()
                    continue

                # 2) 창 위치/크기
                if now >= self.next_win:
                    self.next_win = now + C.WINDOW_REFRESH_SEC
                    st = self.s.win.refresh()
                    if not st['ok']:
                        io.held.release_all()
                        rt.log('[hunt] 게임 창을 못 찾음 → 대기')
                        rt.wait(2.0)
                        self._resume()
                        continue
                    if st['resized']:
                        io.held.release_all()
                        self.captcha.on_resolution()
                        if not self.s.relocate('창 크기 변경'):
                            rt.request_stop('창 크기가 바뀌었는데 미니맵을 못 찾음 — run.py 다시 실행')
                            break
                        self._resume()
                        continue

                # 3) 버프 — 끝나 가는 것들 하나씩 (시작할 때는 전부).
                #    층 위에 서 있을 때만 (공중·경로 밖 발판이면 씹힐 수 있음), 포탈/위+텔포 직전이면 잠깐 미룸
                if self.buff_next and now >= min(self.buff_next.values()):
                    p = self.s.read()
                    if not self.critical and p is not None and self.route.floor_of(p[1]) is not None:
                        self._routine(self._cast_buffs, '버프')
                        continue

                # 주기 스킬 (광역기) — 층 위에 서 있을 때만 (공중이면 씹힘)
                due = [sk for sk in C.SKILLS if now >= self.skill_next[sk[0]]]
                if due:
                    p = self.s.read()
                    if p is not None and self.route.floor_of(p[1]) is not None:
                        self._routine(lambda: self._cast_skills(due), '스킬')
                        continue

                # 펫 먹이
                if C.PET_FEED_ENABLED and now >= self.next_pet:
                    rt.log(f'[hunt] 펫 먹이 {C.PET_FEED_COUNT}개')
                    self._routine(lambda: act.feed_pet(C.PET_FEED_COUNT), '펫 먹이')
                    self.next_pet = time.time() + C.PET_FEED_INTERVAL_SEC + random.uniform(
                        -C.PET_FEED_JITTER_SEC, C.PET_FEED_JITTER_SEC)
                    continue

                # 새 포탈 감시 (사냥은 계속 — 알림은 Ctrl+F11 누를 때까지 반복, 검사는 중요 지점 근처면 쉼)
                self.portal_watch.tick(now, detect=not self.critical)

                # 미니맵 위치 주기 확인
                if now >= self.next_verify:
                    self.next_verify = now + C.MINIMAP_VERIFY_SEC
                    if self.s.verify() < C.MINIMAP_MATCH_MIN:
                        io.held.release_all()
                        if not self.s.relocate('미니맵이 안 보임'):
                            rt.log('[hunt] 미니맵을 못 찾음 — 미니맵 창이 열려 있는지 확인. 10초 후 재시도')
                            self.next_verify = now + 10.0
                        self._resume()
                        continue

                # 4) 위치 판단
                if self._step(now):
                    continue
                rt.rsleep(0.02, 0.3)
        finally:
            io.held.release_all()
            io.release_everything()
            rt.log(f'[hunt] 종료 — 통계 {self.stats}')

    def _cast_buffs(self) -> None:
        """버프 시전 — 키 떼고 멈춘 상태에서 같은 버프 키를 BUFF_PRESSES 번 (맞아서 끊겨도 다시 써지게),
        시전 시간만큼 기다린 뒤 다음 버프 (다른 버프끼리 섞어 누르지 않음).
        다시 써야 할 버프가 있으면 곧(BUFF_GROUP_SEC 안) 끝날 버프도 같이 써서 사냥이 여러 번 끊기지 않게."""
        self._wait_tp_ready()                       # 텔포 직후 ~0.65초는 키가 씹힘 (첫 번째 누름이 날아가던 원인)
        rt.wait(C.BUFF_IDLE_SEC)                    # 공격 모션 끝나길
        now = time.time()
        group = [b for b in C.BUFFS if self.buff_next[b[0]] - now <= C.BUFF_GROUP_SEC]
        keys = [b[0] for b in group]
        before_img = self._buffbar()
        before = self._buff_read(keys)
        todo, bad, retried = group, {}, 0
        for rnd in range(1 + max(0, C.BUFF_VERIFY_RETRY)):
            if rnd:
                retried = rnd
                rt.log(f'[buff]   버프 {", ".join(f"{k}({why})" for k, why in bad.items())} 안 걸림 '
                       f'→ 다시 씀 ({rnd}/{C.BUFF_VERIFY_RETRY})')
                self._wait_tp_ready()
                rt.wait(C.BUFF_IDLE_SEC)
            for key, duration, cast in todo:
                for n in range(max(1, C.BUFF_PRESSES)):
                    rt.check_stop()
                    io.tap(key, 0.08)
                    if n < C.BUFF_PRESSES - 1:
                        rt.wait(C.BUFF_PRESS_GAP)
                self.buff_next[key] = time.time() + duration - C.BUFF_EARLY_SEC
                rt.wait(cast)
            after = self._buff_read(keys)
            bad = self._buff_failed([b[0] for b in todo], before, after)
            if not bad:
                break
            todo = [b for b in todo if b[0] in bad]

        # 결과 기록 — 그 버프와 닮은 아이콘들의 밝은 비율(남은 시간 비율) '전 → 후'
        def _bl(c):
            return '없음' if not c else '/'.join(f'{x[1]:.0%}' for x in c)

        def _st(k):
            if k not in after or not any(after.values()) or (k in self.buff_blind and not after[k]):
                return f'{k} 확인 못 함'
            return f'{k} {_bl(before.get(k))}→{_bl(after[k])}' + (' ✗' if k in bad else '')
        p = self.s.read()
        tail = f' (다시 쓴 횟수 {retried})' if retried else ''
        for k, why in list(bad.items()):            # 아이콘을 계속 못 찾음 → 창에 가려졌을 수도 → 확인 쉼
            if why.startswith('아이콘 없음'):
                self.buff_miss[k] += 1
                if self.buff_miss[k] >= C.BUFF_BLIND_AFTER:
                    self.buff_blind.add(k)
                    del bad[k]
                    rt.log(f'[buff] 버프 {k} 아이콘을 {self.buff_miss[k]}번 연속 못 찾음 — 창에 가려졌거나 아이콘이 '
                           f'달라진 듯. 확인은 쉬고 시간 맞춰 쓰기만 함 (다시 보이면 확인 재개)')
        if bad:
            for k in bad:
                self.buff_next[k] = time.time() + C.BUFF_FAIL_RETRY_SEC
            rt.log(f'[buff] !! 버프 {", ".join(bad)} 안 걸림 — {", ".join(_st(k) for k in keys)}{tail} '
                   f'→ {C.BUFF_FAIL_RETRY_SEC:.0f}초 뒤 다시 (MP 부족·쿨타임·맞아서 끊김 확인)')
            rt.beep(700, 200)
        nxt = min(self.buff_next.values()) - time.time()
        if not bad:
            rt.log(f'[buff] 버프 {", ".join(keys)} 시전 {_fmt(p)} — {", ".join(_st(k) for k in keys)}{tail} '
                   f'— 다음 버프 {max(0.0, nxt):.0f}초 후')
        if bad or not self.icons or not self.icons.keys:
            self._save_buffbar(before_img, self._buffbar(), ''.join(keys))

    def _buff_read(self, keys) -> dict:
        """버프 아이콘 읽기 — {키: [(점수, 밝은 비율, x, y), ...]}. 확인 기능 없으면 {}."""
        if not self.icons or not self.icons.keys:
            return {}
        try:
            return self.icons.read()                 # 다른 버프 아이콘도 같이 (버프 줄이 보이는지 판단용)
        except Exception as e:
            rt.log(f'[buff] 아이콘 읽기 오류(무시): {e}')
            return {}

    def _buff_failed(self, keys, before: dict, after: dict) -> dict:
        """확실히 안 걸린 버프 {키: 이유}.

        버프 줄은 순서가 바뀌고 상시 버프와 섞이므로 자리로 비교하지 않음 —
        그 버프와 닮은 아이콘 중 '막 쓴(전부 밝은)' 것이 쓰기 전보다 늘었으면 성공.
        이미 막 쓴 상태였으면(닮은 아이콘이 전부 밝음) 성공. 어두운 게 그대로 남았으면 실패.
        아이콘이 없음 → 다른 버프 아이콘은 보일 때만 실패 (버프 줄이 통째로 안 보이면 확인 불가로 넘어감).
        아이콘을 계속 못 찾는 버프는 확인 쉼."""
        if not after:
            return {}
        visible = any(after.values())
        fresh = lambda cs: sum(1 for c in cs if c[1] >= FRESH_MIN)
        bad = {}
        for k in keys:
            if k not in after:
                continue
            a, b = after[k], before.get(k, [])
            if a:
                if k in self.buff_blind:
                    self.buff_blind.discard(k)
                    rt.log(f'[buff] 버프 {k} 아이콘 다시 보임 — 확인 재개')
                self.buff_miss[k] = 0
                if fresh(a) > fresh(b) or fresh(a) == len(a):
                    continue
                bad[k] = '아이콘 안 밝아짐 ' + '/'.join(f'{c[1]:.0%}' for c in a)
            elif visible and k not in self.buff_blind:
                bad[k] = '아이콘 없음'
        return bad

    def _buffbar(self):
        """화면 오른쪽 위 버프 아이콘 줄 (진단용 캡처)."""
        try:
            img = self.s.cap.grab()
            h, w = img.shape[:2]
            return img[int(h * 0.09):int(h * 0.19), int(w * 0.5):w].copy()
        except Exception:
            return None

    def _save_buffbar(self, before, after, keys: str) -> None:
        """버프 쓰기 전/후 버프 아이콘 줄을 위아래로 붙여 logs/diag/buff_*.png 로 저장 — 실패했는지 나중에 확인용."""
        if not C.BUFF_SAVE_DIAG or before is None or after is None or before.shape != after.shape:
            return
        try:
            import cv2
            import numpy as np
            from datetime import datetime
            d = os.path.join(rt.LOG_DIR, 'diag')
            os.makedirs(d, exist_ok=True)
            sep = np.full((6, before.shape[1], 3), (0, 0, 255), np.uint8)
            ok, buf = cv2.imencode('.png', np.vstack([before, sep, after]))
            if ok:
                buf.tofile(os.path.join(d, f'buff_{datetime.now():%Y%m%d_%H%M%S}_{keys}.png'))
        except Exception as e:
            rt.log(f'[buff] 진단 저장 실패(무시): {e}')

    def _cast_skills(self, due: list) -> None:
        """주기 스킬 — 키 떼고 같은 키를 몇 번 (맞아서 끊길 때 대비), 시전 시간 기다림."""
        self._wait_atk_ready()
        rt.wait(C.BUFF_IDLE_SEC)
        for key, every, cast, presses in due:
            for n in range(max(1, presses)):
                rt.check_stop()
                io.tap(key, 0.08)
                if n < presses - 1:
                    rt.wait(C.BUFF_PRESS_GAP)
            self.skill_next[key] = time.time() + every
            rt.wait(cast)
        rt.log(f'[skill] {", ".join(sk[0] for sk in due)} 사용 — 다음 {min(sk[1] for sk in due):.0f}초 후')

    # ---------- 위치 판단 ----------
    def _step(self, now: float) -> bool:
        """한 번 판단. 행동을 했으면 True."""
        pos = self.s.read()
        if pos is None:
            return self._lost(now)
        self.lost_since = None
        x, y = pos
        r = self.route

        if self.last_x is None or abs(x - self.last_x) > self.t['stuck_delta']:
            gap = now - self.last_move_ts
            if self.last_x is not None and io.held.teleport and 0.05 < gap < 3.0:
                self.move_gap = self.move_gap * 0.8 + gap * 0.2
            self.last_x = x
            self.last_move_ts = now

        f = r.floor_of(y)
        # 텔포 거리 실측 — 포탈 앞에서 멈출 거리를 정하는 데 씀
        if (io.held.teleport and f is not None and f == self.prev_f and self.prev_x is not None
                and now - self.hold_since > 0.35):
            jump = abs(x - self.prev_x)
            if 8.0 < jump < 120.0 and jump > self.tp_jump:
                self.tp_jump = jump
                rt.log(f'[hunt] 텔포 거리 실측 {jump:.0f} → 포탈 접근 거리 {self._portal_zone():.0f}')
        self.prev_x, self.prev_f = x, f

        if f is None:                       # 공중(텔포/점프 중) 또는 경로에 없는 발판
            if self.off_since is None:
                self.off_since = now
            elif now - self.off_since > C.OFF_ROUTE_SEC and now - self.last_off_fix > 1.5:
                self.last_off_fix = now
                self._off_route(y)
                self.off_since = None
                return True
            return False
        self.off_since = None
        self._add_attack_when_turned(x, now)

        # 이동 중인데 잠깐이라도 안 움직이면 속박(좌우 연타) 상태인지 확인 — 맞으면 좌우 번갈아 연타
        if (io.held.direction and now - self.last_move_ts > C.BIND_IDLE_SEC and now >= self.next_bind_check):
            self.next_bind_check = now + C.BIND_CHECK_GAP
            if self.bind.bound():
                self._escape_bind()
                return True

        # '아래로' 지점 근처에서 발판 끝을 넘어 떨어짐 → 아래층 도착으로 처리 (착지 정리 후 다음 지점)
        tg = self.target
        if (r.points[tg]['action'] == 'down' and self.last_floor == r.pfloor[tg] and f != r.pfloor[tg]
                and abs(x - self._tx(tg)) <= 2 * self.tp_jump + 10):
            nxt = r.next_active(tg, self._loop_no())
            if r.pfloor[nxt] == f:
                self.last_floor = f
                rt.log(f'[hunt] #{tg + 1} 발판 끝에서 떨어짐 ({x:.0f},{y:.0f}) → {self._fname(f)} 도착으로 처리')
                io.held.release_all()
                self.stats['down'] += 1
                self._landed(tg, nxt)
                return True
        self.last_floor = f

        # 지금 층에 맞는 목표 지점 (+ 포탈로 나뉜 층이면 포탈 앞/뒤 구간 보정)
        nt = self.target
        if not r.active(nt, self._loop_no()):          # 이번 바퀴엔 안 들르는 지점
            nt = r.next_active(nt, self._loop_no())
        if r.pfloor[nt] != f:
            nt = r.next_on_floor(f, nt, self._loop_no())
            if nt is None:
                return False
        nt = r.segment_fix(nt, x)
        if nt != self.target:
            rt.log(f'[hunt] {self._fname(f)} X={x:.0f} 에 있음 → 목표 #{nt + 1}')
            self.target = nt
            self.heading = None
        pt = r.points[self.target]
        dx = self._tx(self.target) - x
        tol = self.t['arrive_tol']
        if pt['action'] == 'portal':
            # 숨은 포탈은 지나치면 위험 (끊긴 곳 낙하) → 근처부터 텔포 hold 멈춤.
            tol = max(tol, self._portal_zone())
        near = abs(dx) <= tol
        if pt['action'] == 'up':
            # 위+텔포는 허용 범위(지점 ±up_window, 맵 포탈 금지 구역 쪽은 잘림) 안 어디서든 바로.
            # 지나쳐도 되돌아가지 않고 그 자리에서 (_approach_up)
            lo, hi = self.up_win.get(self.target, (pt['x'] - tol, pt['x'] + tol))
            near = near or lo <= x <= hi
        elif pt['action'] == 'turn':
            # 방향 전환은 텔포 반 칸 안이면 바로 (한 칸 더 가서 지나친 뒤 도는 것 방지 — "텔포 두 번쯤 갔다가")
            near = near or abs(dx) <= self.tp_jump * 0.5
        elif pt['action'] == 'down':
            # 아래로 지점이 발판 끝 근처면 끝 너머로는 텔포가 안 나가 멈춤 → 멈춤 판정(1초+) 기다리지 말고 범위 안이면 바로
            near = near or abs(dx) <= self.t.get('down_window', 0.0)
        self.critical = pt['action'] in ('portal', 'up') and abs(dx) < self._portal_zone() + 2 * self.tp_jump

        if now >= self.next_status:
            self.next_status = now + C.STATUS_LOG_SEC
            rt.log(f'[hunt] 위치=({x:.0f},{y:.0f}) {self._fname(f)} 목표 #{self.target + 1} '
                   f'X={pt["x"]:.0f} ({"→" if dx > 0 else "←"} {abs(dx):.0f})')

        # 목표 쪽으로 방향 잡기 (목표가 바뀐 직후)
        if self.heading != self.target:
            if not near:
                self._head(toward(dx))
                return True
            self.heading = self.target

        # 도착 (또는 지나침)
        passing = (self.dir == RIGHT and dx < 0) or (self.dir == LEFT and dx > 0)
        if passing and not near and pt.get('pass_zone'):
            z = self._blocked(x, y)
            if z is not None:
                # 위+텔포 지점을 지나쳐 맵 포탈 구역 안 → 되돌아가지 말고 계속 가서 구역 너머에서.
                # 구역 끝까지 25 안이면 멈추고 걸어 나감 (_change_floor) — 텔포 한 칸 더 가면 맵 끝까지 가버리고,
                # 망각의길3 은 포탈 바로 위(X≈59~64)에서 왼쪽 텔포가 안 나가 멈춤 판정(1초+)을 기다리게 됨 (3/12번)
                far = z[0] - z[2] if self.dir == LEFT else z[0] + z[2]
                if abs(x - far) > C.PASS_ZONE_WALK:
                    passing = False
        if near or passing:
            self._arrive(self.target, x, y)
            return True

        # 텔포가 걸리는 자리 — 'walk' 면 텔포 대신 구간 끝까지 걸어서 (착지가 발판 이음새/끝 너머라 안 나가는 곳)
        spot = self._tp_spot(f, x)
        if spot is not None and spot[4] and now >= self.spot_cool and io.held.direction == self.dir:
            self.spot_cool = now + 2.0
            edge = spot[2] if self.dir == RIGHT else spot[1]
            self._walk_past(edge, self.dir, timeout=min(3.0, 0.5 + abs(edge - x) / max(5.0, self.t['walk_speed'] * 0.8)))
            self.heading = None
            self._reset_timers(time.time())
            return True

        # 정체 — 목표 근처면 끝(벽)에 닿은 것, 멀면 착지 지점이 단차에 걸려 텔포가 안 나가는 것
        idle = now - self.last_move_ts
        stall_lim = C.STALL_FAST_SEC if spot is not None else max(C.STALL_SEC, self.move_gap * 2.5)
        if abs(dx) <= self._near_dist():
            if idle > max(C.STUCK_SEC, self.move_gap * 3.0):
                rt.log(f'[hunt] 목표 근처에서 멈춤 X={x:.0f} (목표까지 {abs(dx):.0f}) → 도착으로 처리')
                self._arrive(self.target, x, y)
                return True
        elif idle > stall_lim:
            self._unstall(x, dx)
            return True

        # 같은 키 오래 누르면 게임이 무시 → 주기적으로 떼었다 다시
        if now - self.last_refresh > C.KEY_REFRESH_SEC:
            self.last_refresh = now
            io.held.release_all()
            rt.rsleep(0.05, 0.2)
            if self.atk_after is None:
                io.held.hold_all(self.dir)
            else:
                io.held.hold_dir(self.dir)
                io.held.hold_tp()
            return True
        return False

    def _tp_spot(self, f, x: float):
        """지금 층·가는 방향에 해당하는 '텔포가 걸리는 자리' (tuning.tp_spots) 또는 None."""
        for sp in self.tp_spots:
            if sp[0] == f and sp[3] == self.dir and sp[1] <= x <= sp[2]:
                return sp
        return None

    def _tx(self, i: int) -> float:
        """지점의 실제 목표 X (위+텔포 지점은 금지 구역 밖으로 당긴 값)."""
        return self.up_tx.get(i, self.route.points[i]['x'])

    def _blocked(self, x: float, y: float):
        """(x, y) 가 위 키 금지 구역 안이면 그 구역, 아니면 None."""
        f = self.route.floor_of(y)
        if f is None:
            f = self.route._nearest_floor(y)
        for z in self.no_up:
            if z[1] == f and abs(x - z[0]) < z[2]:
                return z
        return None

    def _near_dist(self) -> float:
        """이 안에서 멈추면 '목표 앞 벽/끝' 으로 봄 — 텔포 한 번 거리 정도."""
        return max(self.t['stuck_near'], self.tp_jump * 1.2)

    def _portal_zone(self) -> float:
        """포탈까지 이 거리 안이면 텔포를 멈춤 — 텔포 한 번 거리보다 넉넉하게."""
        return max(self.t['portal_approach'], self.tp_jump * 1.5 + 5.0)

    def _head(self, new_dir: str) -> None:
        """목표 쪽으로 출발.
        새로 출발하거나 방향이 바뀔 땐 **방향+텔포만 먼저** 누르고, 공격은 첫 텔포로 그쪽으로 움직인 뒤에 더함 (_step).
        공격 모션 중엔 방향 전환이 안 먹는데 공격까지 같이 누르고 있으면 계속 옛 방향을 보고 공격 → 앞으로 텔포하며
        뒤에 공격하던 것 (사용자 지적). 텔포는 앞 모션이 끝나자마자 게임이 바로 내보내니 기다림도 없음."""
        if new_dir != self.dir or not io.held.direction:
            io.held.release_all()
            io.held.hold_dir(new_dir)
            io.held.hold_tp()
            p = self.s.read()
            self.atk_after = (p[0] if p is not None else None, time.time())
        else:
            io.held.hold_all(new_dir)
        self.dir = new_dir
        self.heading = self.target
        self._reset_timers(time.time())
        self.hold_since = time.time()

    def _add_attack_when_turned(self, x: float, now: float) -> None:
        """방향 전환 뒤 첫 텔포로 새 방향으로 움직였으면 (= 그쪽을 봄) 공격 키도 누름. 안 움직여도 TURN_ATTACK_MAX_SEC 뒤엔 누름."""
        if self.atk_after is None:
            return
        x0, t0 = self.atk_after
        ahead = 0.0 if x0 is None else (x - x0) * (1 if self.dir == RIGHT else -1)
        if ahead >= 6.0 or now - t0 > C.TURN_ATTACK_MAX_SEC:
            if io.held.direction:
                io.held.hold_attack()
            self.atk_after = None

    def _arrive(self, i: int, x: float, y: float) -> None:
        r = self.route
        pt = r.points[i]
        a = pt['action']
        nxt = r.next_active(i, self._loop_no())       # 이번 바퀴에 안 들르는 지점(every)은 건너뜀
        f_now = r.pfloor[i]
        if a == 'turn':
            rt.log(f'[hunt] #{i + 1} 도착 X={x:.0f} → 방향 전환')
        elif a == 'portal':
            rt.log(f'[hunt] #{i + 1} 포탈 근처 ({x:.0f},{y:.0f}) → 포탈 위로 맞추고 위 키')
            io.held.release_all()
            ok = self._portal(i)
            self.stats['portal'] += 1
            if not ok:
                self.stats['fail'] += 1
                rt.log('[hunt] !! 포탈 실패 — 다시 접근해서 재시도 (포탈 X 가 맞는지 확인 필요)')
                rt.beep(900, 150)
                self._resume()
                return
        else:
            rt.log(f'[hunt] #{i + 1} 도착 ({x:.0f},{y:.0f}) → {"위+텔포" if a == "up" else "아래로"} '
                   f'({self._fname(f_now)} → {self._fname(r.pfloor[nxt])})')
            io.held.release_all()
            tx = self._tx(i)
            if a == 'up':
                self._approach_up(i)
            self.cur_pass_zone = bool(pt.get('pass_zone'))
            ok = self._change_floor(a, f_now, tx)
            self.cur_pass_zone = False
            self.stats[a] += 1
            if not ok:
                self.stats['fail'] += 1
                rt.log('[hunt] !! 층 이동 실패 — 같은 층에서 다시 시도')
                self._resume()
                return                      # 목표 그대로 → 다시 다가가서 재시도
        self._landed(i, nxt)

    def _landed(self, i: int, nxt: int) -> None:
        """지점 동작을 마친 뒤 (층 이동·포탈 착지, 방향 전환) — 정리 공격 후 다음 지점으로.
        정리 공격의 마지막 한 번은 모션 끝까지 안 기다림 → 바로 다음 지점으로 이동 키를 눌러
        게임이 공격 모션이 끝나자마자 이어서 움직이게 (층 이동 뒤 멈칫하던 것 줄임)."""
        r = self.route
        pt = r.points[i]
        a = pt['action']
        if a == 'turn':
            if pt['clear']:
                self._clear(pt['clear'])
        else:
            # 위+텔포 / 아래로 / 포탈 뒤엔 항상 먼저 공격 (정리 공격이 없으면 다음 지점 쪽으로 한 번)
            p = self.s.read()
            face = toward(self._tx(nxt) - p[0]) if p is not None else self.dir
            steps = pt['clear']
            if a == 'up' and pt.get('pass_zone') and self.last_up_x is not None and i in self.up_far:
                side, far = self.up_far[i]
                if (side == LEFT and self.last_up_x <= far + 0.5) or (side == RIGHT and self.last_up_x >= far - 0.5):
                    # 포탈 넘어서 올라왔으면 그쪽은 맵 끝이 코앞 → 텔포공격 대신 제자리 공격 (벽에 텔포 안 함)
                    steps = [st[3:] if st.startswith('tp_') else st for st in steps]
            if a in ('up', 'down'):
                self._land_clear(steps, pt.get('stay', 0.0))
            else:
                self._clear(steps, face)
        if r.points[nxt].get('every') and not pt.get('every'):
            rt.log(f'[hunt] {self._loop_no()}번째 바퀴 — #{nxt + 1}~ ({r.points[nxt]["every"]}바퀴마다 들르는 곳) 정리하러 감')
        if nxt <= i:
            self.stats['loop'] += 1
            rt.log(f'[hunt] {self.stats["loop"]}바퀴 완료')
        self.target = nxt
        self.stall_n = 0
        p = self.s.read()
        if p is not None and r.floor_of(p[1]) is not None:
            self.last_floor = r.floor_of(p[1])
        self._resume()

    def _loop_no(self) -> int:
        """지금 도는 바퀴 번호 (1부터)."""
        return self.stats['loop'] + 1

    def _land_clear(self, steps: list, stay: float = 0.0) -> None:
        """위·아래 텔포 착지 직후 — 공격 키를 누른 채 착지 모션이 끝날 때까지 (→ 끝나자마자 공격, 공격 빠지는 일 없음),
        이어서 정리 동작도 키를 누르고 있는 방식 (게임이 되는 대로 바로 → 멈칫 없음).
        'tp_left'/'tp_right' = 그쪽으로 텔포 한 칸 + 공격, 'left'/'right' = 그쪽을 보고 공격 (이미 그쪽을 보면 착지 공격으로 끝)."""
        io.held.release_dir()
        io.held.release_tp()
        io.held.hold_attack()
        ready = self.land_key_t + C.TP_READY_SEC + C.POST_ATTACK_EXTRA if self.land_key_t else 0.0
        rt.wait(max(C.POST_ATTACK_MIN, ready - time.time()))
        self.land_key_t = 0.0
        face = self.dir                                   # 층 이동 전 가던 쪽을 보고 있음
        names = ['착지공격' + ('→' if face == RIGHT else '←')]
        for st in steps:
            rt.check_stop()
            if st.startswith('tp_'):
                d = st[3:]
                p = self.s.read()
                x0 = p[0] if p is not None else None
                io.held.hold_dir(d)
                io.held.hold_tp()
                io.held.hold_attack()
                end = time.time() + C.CLEAR_TP_MAX_SEC
                while time.time() < end and not rt.stopped():
                    rt.wait(0.04)
                    q = self.s.read()
                    if q is not None and x0 is not None and (q[0] - x0) * (1 if d == RIGHT else -1) >= 10:
                        break
                io.held.release_tp()                      # 텔포는 한 칸만 — 공격은 누른 채 (텔포 뒤 바로 공격)
                rt.wait(C.CLEAR_TP_ATTACK_SEC)
                io.held.release_dir()
                face = d
            elif st != face:
                self._attack_toward(st)                   # 돌아서 공격
                face = st
            else:
                continue                                  # 이미 그쪽을 봄 → 착지 공격으로 끝
            names.append(CLEAR_NAMES.get(st, st))
        if stay > 0:
            # 더 머물며 좌우 번갈아 공격 — 한 번씩 공격 키를 떼고 돌아선 뒤 공격 (계속 누르고 있으면 안 돌아서서
            # 한쪽만 공격하던 것, 사용자 지적)
            d = opposite(face)
            end = time.time() + stay
            n = 0
            while time.time() < end and not rt.stopped():
                self._attack_toward(d)
                d = opposite(d)
                n += 1
            names.append(f'+{stay:.1f}초 좌우 {n}번')
        io.held.release_all()
        rt.log(f'[hunt]   정리 {" ".join(names)}')

    def _attack_toward(self, d: str) -> None:
        """그쪽을 보고 공격 한 번 — 공격 키를 누르고 있으면 공격이 끊김 없이 이어져 돌아설 틈이 없으므로,
        공격 키를 떼고 지금 공격 모션이 끝나길 기다린 뒤 방향키로 돌아서서 공격 키."""
        if io.held.attack:
            io.held.release_attack()
            self.atk_ready_at = max(self.atk_ready_at, time.time() + C.ATTACK_ANIM_SEC)
        self._wait_atk_ready()
        io.held.hold_dir(d)
        rt.wait(C.TURN_KEY_SEC)
        io.held.hold_attack()
        rt.wait(C.CLEAR_ATTACK_DOWN_SEC)
        io.held.release_attack()
        io.held.release_dir()
        self.atk_ready_at = time.time() + C.ATTACK_ANIM_SEC - C.CLEAR_ATTACK_DOWN_SEC

    def _escape_bind(self) -> None:
        """속박(← → 버튼 + 게이지) — 좌우 방향키를 번갈아 연타, 풀릴 때까지 (최대 BIND_MAX_SEC)."""
        io.held.release_all()
        sc = self.bind.last
        rt.log(f'[hunt] !! 속박 상태 (← → 표시, 점수 {max(sc.values()) if sc else 0:.2f}) → 좌우 번갈아 연타')
        t0 = time.time()
        n = 0
        freed = False
        while time.time() - t0 < C.BIND_MAX_SEC and not rt.stopped():
            for _ in range(C.BIND_BURST):
                for k in ('left', 'right'):
                    io.tap(k, C.BIND_TAP_SEC)
                    time.sleep(C.BIND_GAP_SEC)
                    n += 1
            if not self.bind.bound():
                freed = True
                break
        rt.log(f'[hunt]   → {"풀림" if freed else "아직 안 풀림"} ({n}번, {time.time() - t0:.1f}초)')
        if not freed:
            rt.beep(1200, 150)
        self._resume()

    def _attack_once(self, d: str = None, settle: bool = True) -> None:
        """그 자리에서 공격 한 번 (d 가 있으면 그쪽을 보고).
        settle=True: 공격 모션 끝날 때까지 기다림 (다음에 공격·텔포가 이어지면 씹히니까).
        settle=False: 키만 확실히 들어가게 잠깐 — 바로 이동할 때 (이동 키는 모션 끝나면 게임이 이어서 받음).
        모션이 끝나는 시각은 atk_ready_at 에 — 층 이동·포탈·버프는 그때까지 기다림."""
        io.held.release_all()
        self._wait_atk_ready()
        if d:
            io.tap(d, C.CLEAR_TURN_SEC)
            rt.wait(0.05)
        io.tap(C.KEY_ATTACK, C.CLEAR_ATTACK_DOWN_SEC)
        self.atk_ready_at = time.time() + C.CLEAR_ATTACK_SEC
        rt.wait(C.CLEAR_ATTACK_SEC if settle else C.CLEAR_LAST_WAIT)

    def _wait_atk_ready(self) -> None:
        """정리 공격 모션 중이면 끝날 때까지 (그 사이 누른 위·아래 텔포/포탈/버프 키는 씹힘)."""
        left = self.atk_ready_at - time.time()
        if left > 0:
            rt.wait(left)

    def _clear(self, steps: list, face: str = None) -> None:
        """착지한 자리에서 몹 정리 — 착지/포탈 모션이 끝난 걸 확인한 뒤(동작 중엔 공격이 씹힘) 먼저 공격.
        'left'/'right' 는 그 방향을 보고 공격, 'tp_left'/'tp_right' 는 그 방향으로 텔포 → 착지 확인 → 공격.
        steps 가 비었으면 face 쪽으로 제자리 공격 한 번. 텔포로 시작하면 제자리 공격 없이 바로 텔포+공격."""
        io.held.release_all()
        self._wait_tp_ready()
        self._still_pos(0.05, 0.5)
        plan = list(steps)
        if not plan and face:
            plan = [face]                             # 정리 지정이 없으면 다음 지점 쪽으로 제자리 공격 한 번
        # (텔포로 시작하면 제자리 공격 없이 바로 텔포+공격 — 사용자: "위텔포하고 왼쪽 텔포공격 한번 후 오른쪽으로")
        for n, st in enumerate(plan):
            rt.check_stop()
            last = n == len(plan) - 1                 # 마지막 공격은 모션 안 기다리고 바로 이동으로
            if st.startswith('tp_'):
                act.teleport(st[3:])
                self._wait_tp_ready()
                self._still_pos(0.05, 0.5)
                self._attack_once(settle=not last)
            else:
                self._attack_once(st, settle=not last)
        rt.log(f'[hunt]   정리 {" ".join(CLEAR_NAMES.get(st, st) for st in plan)}')

    def _align(self, tx: float, timeout: float = 2.0, tol: float = None, attack: bool = None) -> bool:
        """지점 X 에 걸어서 맞추기 (위+텔포/아래로/포탈 전). 맞췄으면 True.
        attack: 걸으면서 가끔 공격 (기본은 config.WALK_ATTACK — 꺼져 있음, 정리 공격으로 충분)."""
        tol = self.t['align_tol'] if tol is None else tol
        attack = C.WALK_ATTACK if attack is None else attack
        end = time.time() + timeout
        last_attack = 0.0
        best, best_t = None, time.time()
        while time.time() < end and not rt.stopped():
            p = self.s.read()
            if p is None:
                time.sleep(0.04)
                continue
            dx = tx - p[0]
            if abs(dx) <= tol:
                return True
            now = time.time()
            if best is None or abs(dx) < best - 0.5:
                best, best_t = abs(dx), now           # 다가가는 중
            elif now - best_t > 1.5:
                return False                          # 1.5초 동안 진전 없음
            # 가까울수록 짧게 — 좁은 포탈 위에서 왔다갔다 하지 않게
            act.walk(toward(dx), max(0.04, min(0.25, abs(dx) / self.t['walk_speed'])))
            if attack and now - last_attack >= C.WALK_ATTACK_GAP:
                act.attack_tap()                      # 걸은 방향을 보고 공격 (가끔만 — 걸음 안 막히게)
                last_attack = time.time()
            time.sleep(0.05)
        return False

    def _portal(self, i: int) -> bool:
        """숨은 포탈 — 포탈 X 에 정확히 서서 위 키. 위치가 크게 바뀌면 성공."""
        r = self.route
        pt = r.points[i]
        ptol = self.t['portal_tol']
        for attempt in range(4):
            if rt.stopped():
                return False
            # 3·4번째는 살짝(±tol/2) 옆으로 (기록 위치가 포탈 가장자리였을 수 있음)
            tx = pt['x'] + (0.0, 0.0, -0.5 * ptol, 0.5 * ptol)[attempt]
            p0 = None
            for _fix in range(3):
                if not self._approach(tx, ptol, allow_pass=pt.get('approach_tp', False)):
                    break
                # 멈춘 뒤 위치를 다시 확인 — 걷고 난 뒤 미끄러짐/몹 넉백으로 밀렸으면 다시 맞춤
                p0 = self._still_pos(0.12)
                if p0 is not None and abs(p0[0] - tx) <= ptol:
                    break
                p0 = None
            if p0 is None:
                p = self.s.read()
                rt.log(f'[hunt]   → 포탈 위에 못 섬 {_fmt(p)} — 위 키 안 누르고 공격 한 번 후 다시 (시도 {attempt + 1}/4)')
                self._attack_once()                   # 주변 몹이 밀거나 막는 경우가 많음
                continue
            z = self._blocked(*p0)
            if z is not None:
                self.stats['no_up'] += 1
                rt.log(f'[hunt]   !! 숨은 포탈 자리가 맵 포탈(X={z[0]:.0f}) 금지 구역 안 — 위 키 안 누름. '
                       f'셋업에서 포탈 지점 확인 필요')
                rt.beep(600, 300)
                return False
            self._wait_tp_ready()
            since = self._since_tp()
            act.enter_portal(C.PORTAL_UP_SEC)
            p = self._settled_y(0.5)
            if p is not None and p0 is not None:
                if abs(p[0] - p0[0]) > 12 or abs(p[1] - p0[1]) > r.floor_tol:
                    rt.log(f'[hunt]   → 포탈 통과 ({p0[0]:.0f},{p0[1]:.0f}) → ({p[0]:.0f},{p[1]:.0f})')
                    return True
            rt.log(f'[hunt]   → 포탈 안 탐 — 위 키 누른 자리 X={p0[0]:.0f} (포탈 X={pt["x"]:.0f}), '
                   f'지금 {_fmt(p)} (시도 {attempt + 1}/4, 텔포 후 {since:.2f}초) → 공격 한 번 후 다시')
            self._attack_once()
        return False

    def _reposition(self, tx: float, tol: float = None) -> None:
        """tx 쪽으로 위치 고치기 — 멀고 착지 지점이 안전하면 텔포 한 칸, 아니면 짧게 걷기 (tol 안으로)."""
        p = self.s.read()
        if p is None:
            return
        d = tx - p[0]
        land = p[0] + (self.tp_jump if d > 0 else -self.tp_jump)
        if abs(d) > self.tp_jump * 0.9 and self._blocked(land, p[1]) is None:
            act.teleport(toward(d))
        else:
            self._align(tx, timeout=1.5, tol=tol)

    def _escape_zone(self, z, tx: float, forward: str = None) -> None:
        """위 키 금지 구역 밖(목표 쪽 경계 + 여유, forward 가 있으면 그쪽 경계)으로 확실히 나가기 — 멀면 텔포, 가까우면 걷기."""
        zx, _zf, zr, _src = z
        if forward:
            # 포탈 넘어가는 중 — 구역만 벗어나면 바로 위+텔포 (사용자: "안전구역만 넘으면 바로 올라가, 맵 끝까지 걸을 필요 없어")
            edge = zx - zr - 1.5 if forward == LEFT else zx + zr + 1.5
            tol = 1.0
        else:
            edge = zx - zr - 3.0 if tx <= zx else zx + zr + 3.0
            tol = 1.5
        p = self.s.read()
        if p is None:
            return
        d = edge - p[0]
        land = p[0] + (self.tp_jump if d > 0 else -self.tp_jump)
        if abs(d) > self.tp_jump * 0.9 and self._blocked(land, p[1]) is None:
            act.teleport(toward(d))
        else:
            self._walk_past(edge, toward(d), timeout=min(4.0, 0.5 + abs(d) / max(5.0, self.t['walk_speed'] * 0.8)))

    def _walk_past(self, edge: float, d: str, timeout: float = 1.5):
        """방향키를 계속 누르고 걸어서 edge 를 넘을 때까지 (톡톡 끊어 걷기보다 빠름 — 포탈 구역 빠져나갈 때)."""
        sign = 1 if d == RIGHT else -1
        io.held.release_all()
        io.held.hold_dir(d)
        end = time.time() + timeout
        p = None
        try:
            while time.time() < end and not rt.stopped():
                p = self.s.read() or p
                if p is not None and (p[0] - edge) * sign >= 0:
                    break
                rt.wait(0.03)
        finally:
            io.held.release_dir()
        return p

    def _approach_up(self, i: int) -> None:
        """위+텔포 지점 — 허용 범위(지점 ±up_window, 맵 포탈 금지 구역 쪽은 잘림) 안이면 걷지 않고 그 자리에서 바로.
        지점을 지나쳤으면 되돌아가지 않고 그 자리에서 (사용자: "어쩔 수 없이 넘어가면 그대로 올라가면 돼")
        — 금지 구역 안이면 _change_floor 가 비켜남. 못 미쳤으면 텔포로 다가감, 그래도 범위 밖이면 짧게 걷기."""
        tx = self._tx(i)
        lo, hi = self.up_win.get(i, (tx - self.t['up_window'], tx + self.t['up_window']))
        p = self.s.read()
        if p is not None:
            x = p[0]
            passed = (self.dir == LEFT and x < lo) or (self.dir == RIGHT and x > hi)
            if lo <= x <= hi or (passed and abs(x - tx) <= self.t['up_window'] + 3 * self.tp_jump):
                return
        for _ in range(6):
            if rt.stopped():
                return
            p = self.s.read()
            if p is None:
                rt.wait(0.05)
                continue
            d = tx - p[0]
            if lo <= p[0] <= hi or abs(d) <= self.tp_jump * 0.5:
                break
            act.teleport(toward(d))
            p2 = self._settled_y(0.35)                      # 텔포 모션 끝날 때까지 기다렸다 확인
            if p2 is not None and abs(p2[0] - p[0]) < 3:
                break                                       # 단차 등으로 텔포 안 나감 → 걷기로
        p = self.s.read()
        if p is not None and not (lo <= p[0] <= hi):
            self._align(tx, timeout=2.5, tol=max(self.t['align_tol'], min(tx - lo, hi - tx)))

    def _approach(self, tx: float, tol: float, allow_pass: bool = False) -> bool:
        """tx 로 정확히 가기 — 텔포 한 번 해도 안 지나칠 거리면 텔포(공격 포함)로 한 칸씩,
        그보다 가까우면(또는 단차에 걸려 텔포가 안 나가면) 남은 거리만 걷기.
        allow_pass=True (지점 너머도 안전한 곳): 텔포 착지가 지점 ±텔포 반 칸 안이면 지나쳐도 텔포 → 걷는 거리 최소화."""
        for _ in range(8):
            if rt.stopped():
                return False
            p = self.s.read()
            if p is None:
                rt.wait(0.05)
                continue
            dx = tx - p[0]
            if abs(dx) <= tol:
                return True
            if abs(dx) <= self.tp_jump + tol:
                land = p[0] + (self.tp_jump if dx > 0 else -self.tp_jump)
                if not (allow_pass and abs(dx) > self.tp_jump * 0.5 and self._blocked(land, p[1]) is None):
                    break                     # 남은 건 걷기 (텔포하면 너무 지나침)
            act.teleport(toward(dx))
            p2 = self._settled_y(0.35)
            if p2 is not None and abs(p2[0] - p[0]) < 3:
                break                         # 텔포 안 나감 (착지 지점이 단차) → 걷기로
        p = self.s.read()
        dist = abs(tx - p[0]) if p else self.tp_jump
        return self._align(tx, timeout=2.0 + dist / (self.t['walk_speed'] * 0.3), tol=tol)

    def _since_tp(self) -> float:
        """텔포 키를 마지막으로 뗀 뒤 지난 시간 (초)."""
        t = io.last_up.get(C.KEY_TELEPORT)
        return 99.0 if t is None else time.time() - t

    def _wait_tp_ready(self) -> None:
        """텔포 직후엔 다음 텔포/위 키/공격이 씹힘 — TP_READY_SEC 지날 때까지 기다림.
        정리 공격 모션 중이어도(마지막 공격은 모션 안 기다리고 넘어가므로) 끝날 때까지."""
        left = max(C.TP_READY_SEC - self._since_tp(), self.atk_ready_at - time.time())
        if left > 0:
            rt.wait(left)

    def _still_pos(self, min_sec: float = 0.12, max_sec: float = 0.6):
        """멈출 때까지 기다린 뒤 위치 — min_sec 쉰 뒤, 연속 두 번 읽은 값이 1 단위 안이면 멈춘 걸로."""
        rt.wait(min_sec)
        end = time.time() + max_sec
        prev = self.s.read()
        while time.time() < end and not rt.stopped():
            rt.wait(0.06)
            p = self.s.read()
            if p is not None and prev is not None and abs(p[0] - prev[0]) <= 1.0 and abs(p[1] - prev[1]) <= 1.0:
                return p
            prev = p
        return prev

    def _settled_y(self, wait: float = 0.35):
        rt.wait(wait)
        p = self.s.read()
        if p is None:
            rt.wait(0.15)
            p = self.s.read()
        return p

    def _change_floor(self, action: str, f_now: int, tx: float) -> bool:
        """위+텔포 / 아래로(↓+텔포) 층 바꾸기 — 도착한 자리에서 바로 시도, 지금 층을 벗어나면 성공.
        실패하면 지점(tx) 쪽으로 위치를 고친 뒤 재시도."""
        r = self.route
        attempt, escapes = 0, 0
        while attempt < 3:
            if rt.stopped():
                return False
            p0 = self.s.read()
            if action == 'up':
                if p0 is None:
                    rt.wait(0.15)
                    escapes += 1
                    if escapes > 4:
                        return False
                    continue                          # 위치 모르면 위 키 안 누름
                z = self._blocked(*p0)
                if z is not None:
                    escapes += 1                      # 구역 비켜나기는 층 이동 시도 횟수에 안 셈
                    if escapes > 4:
                        return False
                    self.stats['no_up'] += 1
                    # 지점을 지나쳐 온 거면 (pass_zone) 되돌아가지 않고 가던 쪽 구역 너머로
                    # 단, 포탈 중심을 아직 안 넘었으면 (몹에 밀려 막 들어온 경우 등) 가까운 뒤쪽 경계가 훨씬 짧음 → 그쪽
                    fwd = None
                    if self.cur_pass_zone:
                        if (self.dir == LEFT and p0[0] < z[0]) or (self.dir == RIGHT and p0[0] > z[0]):
                            fwd = self.dir
                    rt.log(f'[hunt]   !! 맵 포탈 근처 X={p0[0]:.0f} (포탈 X={z[0]:.0f}) → 위 키 금지, '
                           f'{"포탈 넘어서" if fwd else "비켜남"}')
                    self._escape_zone(z, tx, fwd)
                    rt.wait(0.1)
                    continue
                self.last_up_x = p0[0]
            # 1) 층 이동 전 공격 — 공격 키만 누르고 있으면 게임이 (텔포 직후 모션이 끝나는) 되는 대로 바로 공격.
            #    직전 텔포 뒤 한 사이클(PRE_ATTACK_SEC)만큼 — 어차피 그동안은 위·아래 텔포가 씹히는 시간
            io.held.release_dir()
            io.held.release_tp()
            io.held.hold_attack()
            last_tp = max(self.last_move_ts, io.last_up.get(C.KEY_TELEPORT) or 0.0)
            rt.wait(max(C.PRE_ATTACK_MIN, last_tp + C.PRE_ATTACK_SEC - time.time()))
            io.held.release_attack()
            # 2) 위·아래 텔포 — 층이 바뀔 때까지 짧게 거듭 누름 (공격 모션 중 눌러 씹혀도 끝나자마자 다음 번이 들어감,
            #    고정 대기 없음). 위 키는 한 번에 ~0.1초만 (맵 포탈 진입은 ~0.3초 이상 눌러야 됨)
            end = time.time() + C.FLOOR_TRY_SEC
            p, n, key_t = None, 0, time.time()
            changed = False
            while not rt.stopped():
                if action == 'up':
                    p = self.s.read() or p0
                    if self._blocked(*p) is not None:
                        break                         # 혹시 밀려서 구역 안이면 그만 (다음 시도에서 비켜남)
                    if attempt == 2 and n == 0:
                        rt.log('[hunt]   → 점프 + 위+텔포로 시도')
                        act.jump_up_teleport()
                    else:
                        act.up_teleport_safe()
                else:
                    self._go_down(attempt)
                key_t = time.time()
                n += 1
                # 층이 바뀌었는지 짧게 확인
                chk_end = time.time() + C.FLOOR_POLL_SEC
                while True:
                    p = self.s.read() or p
                    if p is not None:
                        f = r.floor_of(p[1])
                        moved = False
                        if p0 is not None:
                            moved = (p[1] < p0[1] - r.floor_tol) if action == 'up' else (p[1] > p0[1] + r.floor_tol)
                        if (f is not None and f != f_now) or moved:
                            changed = True
                            break
                    if time.time() >= chk_end:
                        break
                    rt.wait(0.03)
                if changed or time.time() >= end:
                    break
            if changed:
                # 3) 착지 직후 공격 — 공격 키를 누른 채 넘김 → 착지 모션 끝나자마자 공격 (_land_clear 가 이어서)
                io.held.hold_attack()
                self.land_key_t = key_t
                rt.log(f'[hunt]   → 이동 ({p[0]:.0f},{p[1]:.0f}) {self._fname(r.floor_of(p[1]))}'
                       + (f' (누른 횟수 {n})' if n > 1 else ''))
                return True
            rt.log(f'[hunt]   → 아직 {self._fname(f_now)} {_fmt(p)} (시도 {attempt + 1}/3, {n}번 누름)')
            attempt += 1
            if self.bind.bound():
                self._escape_bind()
                continue
            if p is not None and abs(tx - p[0]) > 2.0:
                self._reposition(tx, tol=2.0)         # 실패했으면 지점에 더 정확히 (±2) 맞춰서 재시도
        return False

    def _unstall(self, x: float, dx: float) -> None:
        """텔포 착지 지점이 단차에 걸려 앞 텔포가 안 나가고 제자리 — 살짝 옮겨서 착지 지점을 바꾼 뒤 다시 텔포.
        1-2: 앞으로 한 발(짧게/조금 길게)  3: 뒤로 한 발  4: 점프 텔포  5+: 경보 후 처음부터."""
        if self.stall_x is not None and abs(x - self.stall_x) < max(10.0, self.tp_jump * 0.6):
            self.stall_n += 1
        else:
            self.stall_n = 1
        self.stall_x = x
        n = self.stall_n
        fwd = toward(dx)
        io.held.release_all()
        if n <= 2:
            rt.log(f'[hunt] 텔포 안 나감 X={x:.0f} (단차 착지?) → 앞으로 한 발 #{n}')
            act.walk(fwd, C.UNSTALL_WALK_SEC[0] if n == 1 else C.UNSTALL_WALK_SEC[1])
        elif n == 3:
            rt.log(f'[hunt] 텔포 안 나감 X={x:.0f} → 뒤로 한 발')
            act.walk(opposite(fwd), 0.20)
        elif n == 4:
            rt.log(f'[hunt] 텔포 안 나감 X={x:.0f} → 점프 텔포')
            act.jump_teleport(fwd)
        else:
            rt.log(f'[hunt] !! X={x:.0f} 에서 계속 막힘 (목표 #{self.target + 1} 까지 {abs(dx):.0f}) — 처음부터 다시')
            rt.beep(2500, 200)
            self.stall_n = 0
        self._resume()

    def _off_route(self, y: float) -> None:
        """경로의 어느 층도 아닌 곳에 있음 — 맨 아래보다 아래면 위로, 그 외엔 아래로."""
        r = self.route
        io.held.release_all()
        if y > r.floors[-1] + r.floor_tol:
            p = self.s.read()
            z = self._blocked(*p) if p else None
            if p is None:
                rt.log(f'[hunt] 경로 아래로 떨어짐 (Y={y:.0f}) — 위치 불확실해서 위 키 안 누름')
            elif z is not None:
                rt.log(f'[hunt] 경로 아래로 떨어짐 (Y={y:.0f}) — 맵 포탈 근처라 위 키 대신 옆으로 텔포')
                act.teleport(toward(p[0] - z[0]))
            else:
                rt.log(f'[hunt] 경로 아래로 떨어짐 (Y={y:.0f}) → 위+텔포')
                act.up_teleport()
        else:
            rt.log(f'[hunt] 경로에 없는 발판 (Y={y:.0f}) → 아래로')
            self._go_down(0)
        self._resume()

    def _go_down(self, attempt: int) -> None:
        """아래층으로 — 기본 ↓+텔포 (두 번 안 되면 ↓+점프), DOWN_METHOD='jump' 면 반대 순서."""
        first_tp = C.DOWN_METHOD != 'jump'
        use_tp = (attempt < 2) if first_tp else (attempt >= 1)
        if use_tp:
            act.down_teleport()
        else:
            act.drop_down()

    def _lost(self, now: float) -> bool:
        if self.lost_since is None:
            self.lost_since = now
        if now - self.lost_since > C.LOST_RECOVER_SEC and now - self.last_lost_fix > C.LOST_RECOVER_GAP_SEC:
            self.last_lost_fix = now
            self.lost_since = None
            io.held.release_all()
            if self.s.verify() < C.MINIMAP_MATCH_MIN:
                if not self.s.relocate('캐릭 점이 계속 안 보임'):
                    rt.log('[hunt] 미니맵 못 찾음 — 미니맵 창 확인 필요')
            else:
                rt.log('[hunt] 캐릭 점이 3초 이상 안 보임 (다른 유저 점과 겹침?) → 제자리 점프로 확인')
                io.tap(C.KEY_JUMP, 0.05)
            self._resume()
            return True
        return False


def _fmt(p) -> str:
    return 'None' if p is None else f'({p[0]:.0f},{p[1]:.0f})'
