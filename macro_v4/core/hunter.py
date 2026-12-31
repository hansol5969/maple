"""군집 사냥 — 화면에서 몹을 찾아, 힐(주변 광역)이 가장 많이 맞는 자리로 다가가 공격.

판단 (매 사이클, 화면 검사는 SCAN_SEC 마다)
  1. 미니맵 → 내 위치(맵 단위) → 지금 사냥 구역 (core/zones.py)
     1층에서 안전 범위 밖(함정 쪽)으로 밀렸으면 → 무조건 안쪽으로 먼저
  2. 화면 → 몹 위치 (core/mobs.py), 내 캐릭 화면 위치 (core/charpos.py — 이름표, 가려지면 기록으로 어림)
  3. 같은 층 몹(발끝 높이 비슷) 중 힐 반경 안에 가장 많이 들어오는 자리
     - 그 자리 근처면 → 멈춰서 공격 키 계속 (힐 연타)
     - 멀면 → 그쪽으로 텔포+공격, 가까우면 걸어서 (미끄러운 지형 — 텔포로 지나치지 않게)
     - 다음 텔포 착지가 구역 밖(1층 함정)이면 텔포 안 함 → 걷거나 그 자리에서 공격
  4. 같은 층에 몹이 없으면 → 구역 끝까지 순회, 다른 층에 몹이 많이 보이거나 한참 없으면 층 바꿈
     - 1층 → 위: 가까운 로프 밑으로 가서 위 키로 매달려 올라감 (맵 포탈 근처 위 키 금지)
     - 위 → 1층: 1층 안전 범위 위에서 ↓+점프
"""
import time
from collections import deque

import config as C
from . import actions as act
from . import alert
from . import inputs as io
from . import runtime as rt
from .actions import LEFT, RIGHT, opposite, toward
from .bind import BindDetector
from .charpos import CharLocator
from .mobs import MobDetector, best_cluster, hp_bars
from .portal_watch import NewPortalWatch
from .zones import EDGE_PAD as EDGE_PAD_UP, Zones

OFF_WALK_MAX = 1.6     # 구역 밖에서 걸어서 발판 끝 떨어지기 최대 시간 (초)
OFF_WALK_LAND = 15.0   # 반대쪽으로 뛰어내릴 때 착지 어림 거리 (맵 단위) — 1층 안전 범위 안이어야 그쪽으로


class Hunter:
    def __init__(self, session, captcha):
        self.s = session
        self.captcha = captcha
        prof = session.prof
        self.t = prof.tuning
        self.zones = Zones.from_points(prof.points)
        self.mobs = MobDetector(self.t.get('mob'))
        self.char = CharLocator(prof, session.win.size)
        self.portal_watch = NewPortalWatch(session)
        self.bind = BindDetector(session.cap)
        self.no_up = session.no_up_zones()
        now = time.time()
        self.lims = self._build_lims(self.t.get('ends') or [])
        # 주기적으로 가서 정리할 자리 (tuning.camps) — 몹이 포탈 등에 가려 안 보여도 오래 안 가면 쌓이는 곳
        self.camps = []
        for i, cp in enumerate(self.t.get('camps') or []):
            zn = self.zones.bottom if str(cp.get('zone', 'bottom')) in ('bottom', '1층') else \
                next((z for z in self.zones.zones if z.name == cp.get('zone')), None)
            if zn is None:
                continue
            if 'x' in cp:
                x = float(cp['x'])
            else:
                # 끝에서 offset 만큼 안쪽 (힐이 끝 쪽 몹까지 닿게 — 그 끝의 텔포로 피하는 선(flee)보다는 안쪽)
                side = 'left' if cp.get('side', 'left') == 'left' else 'right'
                L = self.lims[zn.idx][side]
                edge = zn.x0 if side == 'left' else zn.x1
                sign = 1.0 if side == 'left' else -1.0
                off = max(float(cp.get('offset', (L['stand'] - edge) * sign + 1.0)), (L['flee'] - edge) * sign + 2.0)
                x = edge + sign * off
            ev = float(cp.get('every', C.CAMP_EVERY_SEC))
            self.camps.append({'zone': zn.idx, 'x': x, 'every': ev, 'stay': float(cp.get('stay', C.CAMP_STAY_SEC)),
                               'name': cp.get('name', f'정리 자리 {i + 1}'), 'last': now - ev * 0.5})
        self.camp = None             # 지금 하는 정리 {'c': 자리, 'phase': 'go'/'stay', ...}
        self.last_up = now - C.UP_VISIT_EVERY_SEC * 0.5     # 마지막으로 위 구역(2층)에 있던 때 — 시작하면 1분쯤 뒤 첫 방문
        self.up_every = rt.jitter(C.UP_VISIT_EVERY_SEC, C.TIMING_JITTER)
        self.next_win = now + C.WINDOW_REFRESH_SEC
        self.next_verify = now + C.MINIMAP_VERIFY_SEC
        self.next_status = 0.0
        self.next_scan = 0.0
        self.next_bind = 0.0
        self.next_cam_save = now + 60.0
        self.next_diag = 0.0
        self.view = None
        self.last_img = None
        self.next_fp_diag = 0.0
        self.mem = {}                # {구역: {칸: [몹 수, 본 시각]}} — 화면 밖 몹 기억 (양 끝 따로 셈)
        self.goal = None             # (구역, 맵 X, 이유, 시작 시각) — 끝에 쌓인 몹 처리하러 가는 중
        self.dens = deque()          # (시각, 닿는 몹 수) — 최근 DENSITY_WINDOW_SEC
        self.dens_zone = None
        self.zone_since = now
        self.low_since = None
        self.up_leave_confirm = rt.jitter(C.UP_LEAVE_CONFIRM_SEC, C.TIMING_JITTER)
        self.max_stay_up = rt.jitter(C.MAX_STAY_UP_SEC, C.TIMING_JITTER)
        self.prev_mobs = None
        self.last_mob_ts = 0.0
        self.dir = RIGHT
        self.mode = None            # None / 'tp' / 'walk' / 'attack' — 지금 누르고 있는 방식
        self.last_refresh = now
        self.tp_units = float(self.t.get('tp_units', 20.0))   # 텔포 한 번 거리 (맵 단위) — 실측으로 갱신
        self.prev = None
        self.last_move_ts = now
        self.empty_since = None
        self.sweep_dir = None
        self.ends_seen = set()
        self.lost_since = None
        self.last_lost_fix = 0.0
        self.off_since = None
        self.off_tries = 0          # 구역 밖에서 내려가기 시도 횟수 (구역에 들어오면 0)
        self.off_climbed = False    # 이번 구역 밖에서 이미 위 키로 올라가 봤음
        self.off_alarmed = False
        self.off_alarm = alert.Alarm('캐릭이 사냥 구역 밖에서 못 빠져나와요')
        self.last_action = ''
        self.mode_since = now
        self.flee_until = 0.0
        self.refresh_after = rt.jitter(C.KEY_REFRESH_SEC, C.TIMING_JITTER)
        self.min_attack = C.MIN_ATTACK_SEC
        self.switch_confirm = rt.jitter(C.SWITCH_CONFIRM_SEC, C.TIMING_JITTER)
        self.min_move = C.MIN_MOVE_SEC
        self.move_n = 0
        self.stuck_after = rt.jitter(C.STUCK_MOVE_SEC, C.TIMING_JITTER)
        self.stats = {'climb': 0, 'climb_fail': 0, 'drop': 0, 'edge': 0, 'bind': 0, 'captcha': 0}

    # ---------- 공통 ----------
    def _release(self) -> None:
        io.held.release_all()
        self.mode = None

    def _resume(self) -> None:
        self._release()
        self.prev = None
        self.last_move_ts = time.time()

    def _s(self) -> float:
        """화면 배율 (1440 기준)."""
        v = self.view
        return (v['h'] if v else self.s.win.size[1]) / 1440.0

    def _blocked(self, x: float, y: float):
        for z in self.no_up:
            if abs(x - z['x']) < z['r'] and abs(y - z['y']) < 12:
                return z
        return None

    # ---------- 메인 루프 ----------
    def run(self) -> None:
        for line in self.zones.describe():
            rt.log(f'[hunt]   {line}')
        for w in self.zones.warnings:
            rt.log(f'[hunt]   [확인] {w}')
        for z in self.no_up:
            rt.log(f'[hunt]   위 키 금지: X={z["x"]:.0f} Y={z["y"]:.0f} ±{z["r"]:.0f} ({z["src"]})')
        for zn in self.zones.zones:
            L = self.lims[zn.idx]
            rt.log(f'[hunt]   {zn.name} 끝 한계 — 스스로 X={L["left"]["stand"]:.0f}~{L["right"]["stand"]:.0f}'
                   f' / 밀리면 텔포 {L["left"]["flee"]:.0f}·{L["right"]["flee"]:.0f}'
                   + (f' / 안전 범위 {L["left"]["out"]:.0f}~{L["right"]["out"]:.0f}' if zn.bottom else ''))
        for c in self.camps:
            rt.log(f'[hunt]   정리 자리: {c["name"]} X={c["x"]:.0f} ({c["every"]:.0f}초마다)')
        rt.log(f'[hunt] 몹: {self.mobs.cfg.get("name")}   힐 반경 {C.HEAL_RADIUS_PX}px(1440 기준)'
               f'   이름표 {"있음" if self.char.ok else "없음 — 화면 가운데로 어림"}')
        observe = False
        if not self.zones.zones:
            if not io.DRY_RUN:
                rt.request_stop('사냥 구역이 없어요 — python setup_map.py 로 구역 양 끝을 F8 로 찍어 주세요')
                return
            observe = True
            rt.log('[hunt] 사냥 구역이 아직 없음 → 관찰만: 몹·캐릭 위치 인식을 로그와 그림(logs/diag/view_*.png)으로 남김')
        unfocused = False
        try:
            while not rt.stopped():
                now = time.time()
                if C.PAUSE_WHEN_UNFOCUSED and not self.s.win.is_foreground():
                    if not unfocused:
                        unfocused = True
                        self._release()
                        rt.log('[hunt] 게임 창이 맨 앞이 아님 → 키 떼고 대기 (게임 창 클릭하면 재개)')
                    rt.rsleep(0.2, C.TIMING_JITTER)
                    continue
                if unfocused:
                    unfocused = False
                    rt.log('[hunt] 게임 창 포커스 복귀 → 재개')
                    self._resume()
                    continue
                if self.captcha.poll(defer=False):
                    self.stats['captcha'] += 1
                    self._resume()
                    continue
                if now >= self.next_win:
                    self.next_win = now + C.WINDOW_REFRESH_SEC
                    st = self.s.win.refresh()
                    if not st['ok']:
                        self._release()
                        rt.log('[hunt] 게임 창을 못 찾음 → 대기')
                        rt.wait(2.0)
                        self._resume()
                        continue
                    if st['resized']:
                        self._release()
                        self.captcha.on_resolution()
                        if not self.s.relocate('창 크기 변경'):
                            rt.request_stop('창 크기가 바뀌었는데 미니맵을 못 찾음 — run.py 다시 실행')
                            break
                        self.char.save()
                        self.char = CharLocator(self.s.prof, self.s.win.size)
                        self._resume()
                        continue
                self.portal_watch.tick(now)
                if now >= self.next_verify:
                    self.next_verify = now + C.MINIMAP_VERIFY_SEC
                    if self.s.verify() < C.MINIMAP_MATCH_MIN:
                        self._release()
                        if not self.s.relocate('미니맵이 안 보임'):
                            rt.log('[hunt] 미니맵을 못 찾음 — 미니맵 창이 열려 있는지 확인. 10초 후 재시도')
                            self.next_verify = now + 10.0
                        self._resume()
                        continue
                if now >= self.next_cam_save:
                    self.next_cam_save = now + 60.0
                    self.char.save()
                if observe:
                    self._observe(now)
                    rt.rsleep(0.05, C.TIMING_JITTER)
                    continue
                if self._step(now):
                    continue
                rt.rsleep(0.03, C.TIMING_JITTER)
        finally:
            self._release()
            io.release_everything()
            self.char.save()
            rt.log(f'[hunt] 종료 — 통계 {self.stats}')

    # ---------- 화면 검사 ----------
    def _scan(self, pos, zone, now: float) -> None:
        self.next_scan = now + rt.jitter(C.SCAN_SEC, C.TIMING_JITTER)
        img = self.s.cap.grab()
        excl = []
        if self.s.mm is not None:
            x1, y1, x2, y2 = self.s.mm.rect
            pad = int(0.06 * img.shape[0])
            excl.append((x1 - pad, y1 - pad * 3, x2 + pad, y2 + pad))     # 미니맵 창 (제목줄 포함)
        mobs = self.mobs.detect(img, excl)
        bars = hp_bars(img, excl) if self.camps else []
        # 힐 이펙트에 얼굴이 잠깐 가려져 깜빡이는 것 줄이기 — 직전 검사(0.35초 안)에서 본 몹도 같이 (가까운 건 하나로)
        if self.prev_mobs and now - self.prev_mobs[0] <= C.MOB_MEMORY_SEC:
            merged = list(mobs)
            for m in self.prev_mobs[1]:
                if all(abs(m[0] - o[0]) > 40 or abs(m[1] - o[1]) > 60 for o in mobs):
                    merged.append(m)
            self.prev_mobs = (now, mobs)
            mobs = merged
        else:
            self.prev_mobs = (now, mobs)
        cx, cy, src = self.char.locate(img, pos, zone.idx if zone else None)
        self.view = {'t': now, 'char': (cx, cy, src), 'mobs': mobs, 'h': img.shape[0], 'w': img.shape[1], 'bars': bars}
        self.last_img = img
        if io.DRY_RUN and now >= self.next_diag:
            self.next_diag = now + C.DRY_DIAG_SEC
            self._save_view(img)
        if now >= self.next_bind:
            self.next_bind = now + rt.jitter(C.BIND_SCAN_SEC, C.TIMING_JITTER)
            if self.bind.bound(img):
                self._escape_bind()

    def _observe(self, now: float) -> None:
        """사냥 구역이 없을 때 (--dry) — 인식 결과만 로그."""
        if now < self.next_scan:
            return
        pos = self.s.read()
        self._scan(pos, None, now)
        v = self.view
        cx, cy, src = v['char']
        s = self._s()
        dy = C.FLOOR_DY_PX * s
        same = [m for m in v['mobs'] if abs(m[1] - cy) <= dy]
        above = sum(m[2] for m in v['mobs'] if m[1] < cy - dy)
        below = sum(m[2] for m in v['mobs'] if m[1] > cy + dy)
        R = C.HEAL_RADIUS_PX * s
        tx, n = best_cluster(same, cx, R)
        if now >= self.next_status:
            self.next_status = now + 1.0
            if n:
                dx = tx - cx
                plan = '공격' if abs(dx) <= C.STAND_RATIO * R else ('텔포로 다가감' if abs(dx) > C.TP_MIN_PX * s else '걸어서 다가감')
                tgt = f'힐 최다 자리 {dx:+.0f}px ({n}마리) → {plan}'
            else:
                tgt = '같은 층 몹 없음 → 순회/층 바꿈'
            where = 'None' if pos is None else f'({pos[0]:.0f},{pos[1]:.0f})'
            rt.log(f'[관찰] 미니맵 {where}  캐릭 화면 ({cx:.0f},{cy:.0f}) {src}  |  몹 같은 층 {sum(m[2] for m in same)}'
                   f' / 위 {above} / 아래 {below}  |  {tgt}')

    def _save_crop(self, cx: float, cy: float, tag: str) -> None:
        """캐릭 주변을 잘라 저장 (몹이 캐릭 자리에 딱 한 마리 — 힐 이펙트 등을 몹으로 잘못 본 건지 확인용)."""
        try:
            import os
            from datetime import datetime
            import cv2
            img = self.last_img
            if img is None:
                return
            h, w = img.shape[:2]
            x1, x2 = int(max(0, cx - 450)), int(min(w, cx + 450))
            y1, y2 = int(max(0, cy - 350)), int(min(h, cy + 120))
            d = os.path.join(rt.LOG_DIR, 'diag')
            os.makedirs(d, exist_ok=True)
            cv2.imencode('.png', img[y1:y2, x1:x2])[1].tofile(os.path.join(d, f'{tag}_{datetime.now():%H%M%S}.png'))
        except Exception:
            pass

    def _save_view(self, img) -> None:
        """인식 결과를 그림으로 (--dry 확인용): 몹 발끝 초록, 내 캐릭 노랑, 힐 반경 하늘색."""
        try:
            import os
            from datetime import datetime
            import cv2
            v = self.view
            vis = img.copy()
            s = v['h'] / 1440.0
            cx, cy, src = v['char']
            R = int(C.HEAL_RADIUS_PX * s)
            dy = int(C.FLOOR_DY_PX * s)
            cv2.rectangle(vis, (int(cx - R), int(cy - dy)), (int(cx + R), int(cy + 6)), (255, 200, 0), 3)
            cv2.drawMarker(vis, (int(cx), int(cy)), (0, 255, 255), cv2.MARKER_TRIANGLE_UP, 40, 4)
            cv2.putText(vis, f'char ({src})', (int(cx) - 60, int(cy) + 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
            for x, y, c in v['mobs']:
                same = abs(y - cy) <= dy
                cv2.circle(vis, (int(x), int(y)), 18, (0, 255, 0) if same else (0, 140, 255), 4)
                if c > 1:
                    cv2.putText(vis, f'x{c}', (int(x) + 20, int(y)), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2)
            d = os.path.join(rt.LOG_DIR, 'diag')
            os.makedirs(d, exist_ok=True)
            small = cv2.resize(vis, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
            cv2.imencode('.png', small)[1].tofile(os.path.join(d, f'view_{datetime.now():%H%M%S}.png'))
        except Exception as e:
            rt.log(f'[hunt] 확인 그림 저장 실패(무시): {e}')

    # ---------- 한 번 판단 ----------
    def _step(self, now: float) -> bool:
        pos = self.s.read()
        if pos is None:
            return self._lost(now)
        self.lost_since = None
        self._measure(pos, now)
        zone = self.zones.classify(*pos)
        if now >= self.next_scan:
            self._scan(pos, zone, now)
            if rt.stopped():
                return True
        if zone is None:
            return self._off_zone(pos, now)
        self.off_since = None
        if self.off_alarmed:
            rt.log(f'[hunt] 사냥 구역으로 돌아옴 ({zone.name} X={pos[0]:.0f}) → 이어서 사냥')
        self.off_tries = 0
        self.off_climbed = False
        self.off_alarmed = False
        if not zone.bottom:
            self.last_up = now
        if zone.bottom and not self._within(zone, 'out', pos[0]):
            return self._back_inside(zone, pos)
        if not self._within(zone, 'flee', pos[0]) and now >= self.flee_until:
            return self._flee_edge(zone, pos, now)
        if self.mode in ('tp', 'walk') and now - max(self.last_move_ts, self.mode_since) > self.stuck_after:
            return self._unstick(pos)
        if self.camps and self._camp(zone, pos, now):
            return False
        v = self.view
        if v is None:
            return False
        s = self._s()
        cx, cy, src = v['char']
        dy = C.FLOOR_DY_PX * s
        R = C.HEAL_RADIUS_PX * s
        # 같은 높이라도 이 구역에서 닿을 수 없는 몹(옆의 다른 작은 발판, 1층 함정 너머)은 뺌 —
        # 화면 X → 미니맵 X 로 바꿔서 '설 수 있는 범위 ± 힐 반경' 안인 것만
        ppu = self._px_per_unit()
        reach = R / ppu
        s_lo, s_hi = self._rng(zone, 'stand')
        lo_u, hi_u = s_lo - reach, s_hi + reach
        same, far_same = [], 0
        for m in v['mobs']:
            if abs(m[1] - cy) > dy:
                continue
            ux = pos[0] + (m[0] - cx) / ppu
            if lo_u <= ux <= hi_u:
                same.append(m)
            else:
                far_same += m[2]
        above = sum(m[2] for m in v['mobs'] if m[1] < cy - dy)
        below = sum(m[2] for m in v['mobs'] if m[1] > cy + dy)
        tx, n = best_cluster(same, cx, R)
        here = sum(m[2] for m in same if abs(m[0] - cx) <= R)     # 지금 자리에서 힐에 맞는 몹
        if len(same) == 1 and abs(same[0][0] - cx) < 80 * s and now >= self.next_fp_diag:
            self.next_fp_diag = now + 20.0
            self._save_crop(cx, cy, 'one_mob_at_char')
        # 양 끝 따로 세서 기억 (화면 밖으로 벗어나도) — 끝 벽에 쌓인 몹 처리하러 가기
        vis_lo = pos[0] + (0 - cx) / ppu
        vis_hi = pos[0] + (v['w'] - cx) / ppu
        self._remember(zone, same, cx, pos, ppu, vis_lo, vis_hi, now)
        if zone.bottom and self._up_visit(zone, pos, here, now, src, sum(m[2] for m in same), above, below):
            return True
        if self._end_goal(zone, pos, here, n, now, reach):
            return False
        # 몹 밀도 기록 (구역별) — 몹이 계속 1~2마리씩만 다시 생기면 '없음' 이 안 되므로 평균으로 판단
        n_reach = sum(m[2] for m in same)
        if self.dens_zone != zone.idx:
            self.dens_zone = zone.idx
            self.dens.clear()
            self.zone_since = now
            self.low_since = None
            self.up_leave_confirm = rt.jitter(C.UP_LEAVE_CONFIRM_SEC, C.TIMING_JITTER)
        self.dens.append((now, n_reach))
        while self.dens and now - self.dens[0][0] > C.DENSITY_WINDOW_SEC:
            self.dens.popleft()
        if not zone.bottom:
            # 위 큰 발판: 닿는 몹이 UP_LEAVE_MAX 이하(왼·오 하나씩이어도)로 UP_LEAVE_CONFIRM_SEC 이어지면 내려감 (사용자)
            if n_reach <= C.UP_LEAVE_MAX:
                if self.low_since is None:
                    self.low_since = now
                if (self._can_switch(zone) and now - self.low_since >= self.up_leave_confirm
                        and now - self.zone_since >= C.UP_MIN_STAY_SEC):
                    self._log_status(now, pos, zone, src, n_reach, above, below,
                                     f'층 바꿈 ({zone.name} 몹 {n_reach}마리 — {C.UP_LEAVE_MAX}마리 이하 {now - self.low_since:.1f}초째)',
                                     force=True)
                    self._switch(zone, pos)
                    return True
            else:
                self.low_since = None
        elif self._can_switch(zone) and self._sparse(zone, now):
            avg = sum(c for _t, c in self.dens) / len(self.dens)
            self._log_status(now, pos, zone, src, n_reach, above, below,
                             f'층 바꿈 ({zone.name} 몹 적음: {C.DENSITY_WINDOW_SEC:.0f}초 평균 {avg:.1f}마리)', force=True)
            self._switch(zone, pos)
            return True
        stay = now - self.zone_since
        if (not zone.bottom and C.MAX_STAY_UP_SEC > 0 and self._can_switch(zone) and stay > self.max_stay_up and here <= 1):
            # 위 큰 발판에서는 1층이 화면에 안 보여 비교를 못 함 → 오래 있었으면 내려가서 1층에 모인 몹도 잡음
            self._log_status(now, pos, zone, src, n_reach, above, below,
                             f'층 바꿈 ({zone.name}에 {stay:.0f}초 — 1층에 몹 모였을 것)', force=True)
            self._switch(zone, pos)
            return True

        if n > 0:
            self.last_mob_ts = now
        if n == 0 and self.mode == 'attack' and now - self.last_mob_ts < C.EMPTY_HOLD_SEC:
            self._log_status(now, pos, zone, src, 0, above, below, '공격 유지 (몹 잠깐 안 보임)')
            return False
        if n > 0:
            self.empty_since = None
            self.ends_seen.clear()
            self.sweep_dir = None
            dx = tx - cx
            keep = self.mode == 'attack' and now - self.mode_since < self.min_attack
            better = n >= max(here + C.BETTER_GAIN, here * 2)     # 1마리 맞는 중 → 2마리 무리면 옮김
            if here > 0 and (not better or keep):
                # 힐 범위에 몹이 있으면 계속 공격 — 다른 곳이 훨씬(+BETTER_GAIN) 많을 때만 옮김 (왔다갔다 방지)
                act_ = f'공격 (힐 범위 {here}마리)'
                self._attack_here()
            elif abs(dx) <= C.STAND_RATIO * R:
                act_ = f'공격 (몹 {n}마리 힐 범위)'
                self._attack_here()
            else:
                d = toward(dx)
                if (self.mode in ('tp', 'walk') and d != self.dir and now - self.mode_since < self.min_move
                        and n < self.move_n + 2):
                    d = self.dir                     # 방금 출발한 방향 유지 (반대쪽이 확실히 많을 때만 돌아섬)
                    act_ = f'{"→" if d == RIGHT else "←"} 쪽 유지 (반대쪽 군집 {n}마리)'
                else:
                    self.move_n = n
                    act_ = f'군집 {n}마리 쪽으로 {"→" if dx > 0 else "←"} {abs(dx):.0f}px'
                if not self._go(d, zone, pos, abs(dx) > C.TP_MIN_PX * s):
                    act_ += ' — 구역 끝(함정 앞)이라 그 자리에서 공격'
        else:
            if self.empty_since is None:
                self.empty_since = now
                self.switch_confirm = rt.jitter(C.SWITCH_CONFIRM_SEC, C.TIMING_JITTER)
            other = above if zone.bottom else below
            waited = now - self.empty_since
            empty_ok = (waited > C.EMPTY_SWITCH_UP_SEC) if not zone.bottom else                 (waited > C.EMPTY_SWITCH_SEC and self.ends_seen)     # 위 큰 발판은 화면에 다 보임 → 끝까지 안 돌아도 됨
            if self._can_switch(zone) and ((other >= C.SWITCH_MIN_MOBS and waited > self.switch_confirm) or empty_ok):
                why = (f'{"위" if zone.bottom else "아래"} 층에 몹 {other}마리' if other >= C.SWITCH_MIN_MOBS
                       else f'{zone.name}에 {waited:.0f}초째 몹 없음')
                self._log_status(now, pos, zone, src, len(same), above, below, f'층 바꿈 ({why})', force=True)
                self._switch(zone, pos)
                return True
            act_ = self._sweep(zone, pos)
        if far_same:
            act_ += f'  (닿지 않는 곳 몹 {far_same} 제외)'
        ends = self._end_counts(zone, now)
        act_ += '  [끝 ' + ' / '.join(f'{"왼" if k == "left" else "오"} {c}' + (f'({a:.0f}초)' if a < 1e8 else '(못 봄)')
                                    for k, (c, a) in ends.items()) + ']'
        if zone.bottom and C.UP_VISIT_EVERY_SEC > 0 and self._can_switch(zone):
            act_ += f'  [2층 {now - self.last_up:.0f}/{self.up_every:.0f}초]'
        self._log_status(now, pos, zone, src, sum(m[2] for m in same), above, below, act_)
        self._refresh_keys(now)
        return False

    def _log_status(self, now, pos, zone, src, n_same, above, below, act_, force=False) -> None:
        if not force and now < self.next_status and act_.split(' ')[0] == self.last_action.split(' ')[0]:
            return
        self.next_status = now + C.STATUS_LOG_SEC
        self.last_action = act_
        rt.log(f'[hunt] {zone.name} X={pos[0]:.0f} (캐릭 화면위치: {src})  같은 층 몹 {n_same} / 위 {above} / 아래 {below}'
               f'  → {act_}')

    def _up_visit(self, zone, pos, here, now, src, n_same, above, below) -> bool:
        """2층 주기 방문 — 1층에선 2층 큰 발판이 화면 밖이라 몹이 쌓여도 모르고, 안 잡으면 다시 안 나옴 (사용자 OK).
        2층에 다녀온 지 UP_VISIT_EVERY_SEC 지나면 올라감. 큰 무리(힐 범위 UP_VISIT_BUSY+) 잡는 중·정리·끝 가는 중이면 그 뒤에.
        내려오는 건 2층 규칙 그대로 (닿는 몹 UP_LEAVE_MAX 이하가 이어지면)."""
        if C.UP_VISIT_EVERY_SEC <= 0 or not self._can_switch(zone):
            return False
        waited = now - self.last_up
        if waited < self.up_every or self.camp is not None or self.goal is not None or here >= C.UP_VISIT_BUSY:
            return False
        self._log_status(now, pos, zone, src, n_same, above, below,
                         f'층 바꿈 (2층 다녀온 지 {waited:.0f}초 — 화면 밖 2층에 몹 쌓였을 것)', force=True)
        self._switch(zone, pos)
        q = self.s.read()
        zq = self.zones.classify(*q) if q is not None else None
        self.up_every = rt.jitter(C.UP_VISIT_EVERY_SEC, C.TIMING_JITTER)
        if zq is None or zq.bottom:                  # 로프 못 탐 → 조금 뒤 다시
            self.last_up = time.time() - self.up_every + C.UP_VISIT_RETRY_SEC
        else:
            self.last_up = time.time()
        return True

    def _camp(self, zone, pos, now: float) -> bool:
        """주기 정리 자리 — 때가 되면 가서 stay 초 공격 (그동안 맞은 몹 HP 바가 보이면 CAMP_MAX_SEC 까지 더).
        몹이 포탈 이펙트 등에 가려 안 보여도 오래 안 가면 쌓이는 곳 (사용자: '왼쪽 끝은 오랜만에 가면 무조건 많음')."""
        v = self.view
        if self.camp is None:
            due = [c for c in self.camps if c['zone'] == zone.idx and now - c['last'] >= c['every']]
            if not due or self.goal is not None:
                return False
            if v is not None:                                # 지금 큰 무리(3+)를 잡는 중이면 끝나고
                s = self._s()
                cx, cy = v['char'][0], v['char'][1]
                if sum(m[2] for m in v['mobs'] if abs(m[0] - cx) <= C.HEAL_RADIUS_PX * s
                       and abs(m[1] - cy) <= C.FLOOR_DY_PX * s) >= 3:
                    return False
            c = min(due, key=lambda c: abs(c['x'] - pos[0]))
            self.camp = {'c': c, 'phase': 'go', 'since': now, 'stay_end': 0.0, 'stay_start': now}
            rt.log(f'[hunt] {c["name"]} 정리하러 감 (X={c["x"]:.0f}, {c["every"]:.0f}초마다 — 가려서 안 보여도 쌓임)')
        cp = self.camp
        c = cp['c']
        if c['zone'] != zone.idx or now - cp['since'] > C.CAMP_MAX_SEC + 15.0:
            c['last'] = now
            self.camp = None
            return False
        dx = c['x'] - pos[0]
        if cp['phase'] == 'go':
            if abs(dx) <= C.CAMP_TOL:
                cp['phase'] = 'stay'
                cp['stay_start'] = now
                cp['stay_end'] = now + rt.jitter(c['stay'], C.TIMING_JITTER)
                self._attack_here()
                if v is not None:                            # 포탈 뒤 몹 모양 모으기 (나중에 직접 알아보게)
                    self._save_crop(v['char'][0], v['char'][1], 'camp')
            else:
                self._go(toward(dx), zone, pos, abs(dx) > self.tp_units * 0.8)
            return True
        # stay — 그 자리에서 힐 (밀려났으면 다시 붙음)
        if abs(dx) > C.CAMP_TOL * 2.5:
            self._go(toward(dx), zone, pos, abs(dx) > self.tp_units * 0.8)
            return True
        self._attack_here()
        bars = 0
        if v is not None:
            s = self._s()
            cx, cy = v['char'][0], v['char'][1]
            bars = sum(1 for bx, by in v.get('bars', []) if abs(bx - cx) <= C.HEAL_RADIUS_PX * s * 1.2
                       and cy - 420 * s <= by <= cy)
        if bars and now < cp['stay_start'] + C.CAMP_MAX_SEC:
            cp['stay_end'] = max(cp['stay_end'], now + 1.0)   # 맞은 몹 HP 바가 보이면 조금 더
        if now >= cp['stay_end']:
            rt.log(f'[hunt]   → {c["name"]} 정리 끝 ({now - cp["stay_start"]:.1f}초)')
            c['last'] = now
            self.camp = None
            return False
        return True

    def _remember(self, zone, same, cx, pos, ppu, vis_lo, vis_hi, now) -> None:
        """지금 화면에 보이는 범위의 칸마다 몹 수를 기록 (안 보이는 칸은 마지막 값을 그대로 기억)."""
        bins = self.mem.setdefault(zone.idx, {})
        W = C.MEM_BIN
        counts = {}
        for m in same:
            ux = pos[0] + (m[0] - cx) / ppu
            counts[int(ux // W)] = counts.get(int(ux // W), 0) + m[2]
        b0, b1 = int(max(vis_lo, zone.x0 - 20) // W), int(min(vis_hi, zone.x1 + 20) // W)
        for b in range(b0, b1 + 1):
            bins[b] = [counts.get(b, 0), now]

    def _end_counts(self, zone, now):
        """구역 양 끝(END_W 칸씩)의 기억된 몹 수와 가장 오래된 기록 나이 → {'left': (수, 나이초), 'right': ...}."""
        bins = self.mem.get(zone.idx, {})
        W = C.MEM_BIN
        out = {}
        for side, a, b in (('left', zone.x0 - 20, zone.x0 + C.END_W), ('right', zone.x1 - C.END_W, zone.x1 + 20)):
            cs, ages = 0, []
            for bi in range(int(a // W), int(b // W) + 1):
                if bi in bins:
                    cs += bins[bi][0]
                    ages.append(now - bins[bi][1])
            out[side] = (cs, max(ages) if ages else 1e9)
        return out

    def _end_goal(self, zone, pos, here, n, now, reach) -> bool:
        """끝에 몹이 쌓였으면(또는 오래 못 봤으면) 그쪽 끝으로 — 가는 중이면 계속 감. 움직였으면 True."""
        s_lo, s_hi = self._rng(zone, 'stand')
        lo, hi = s_lo + 2.0, s_hi - 2.0
        if self.goal is not None:
            gz, gx, why, since = self.goal
            arrived = abs(pos[0] - gx) <= max(reach * 0.6, 4.0)
            if gz != zone.idx or arrived or now - since > C.GOAL_MAX_SEC or here >= 3:
                if arrived:
                    rt.log(f'[hunt] {why} — 도착 X={pos[0]:.0f}')
                self.goal = None
            else:
                self._go(toward(gx - pos[0]), zone, pos, abs(gx - pos[0]) > reach)
                return True
        if here > 1 or hi <= lo:
            return False
        ends = self._end_counts(zone, now)
        best = None
        for side, (cnt, age) in ends.items():
            gx = lo if side == 'left' else hi
            if abs(gx - pos[0]) <= reach:
                continue                                 # 이미 그 끝 근처
            name = '왼쪽' if side == 'left' else '오른쪽'
            if cnt >= max(C.END_MIN, n + 2) and age <= C.MEM_MAX_AGE:
                cand = (cnt * 10, gx, f'{zone.name} {name} 끝에 몹 {cnt}마리 쌓임({age:.0f}초 전 봄) → 처리하러 감')
            elif age > C.END_REVISIT_SEC and n <= 1 and here == 0:
                cand = (1, gx, f'{zone.name} {name} 끝을 {min(age, 999):.0f}초째 못 봄 → 확인하러 감')
            else:
                continue
            if best is None or cand[0] > best[0]:
                best = cand
        if best is None:
            return False
        self.goal = (zone.idx, best[1], best[2], now)
        rt.log(f'[hunt] {best[2]}')
        self._go(toward(best[1] - pos[0]), zone, pos, True)
        return True

    def _sparse(self, zone, now: float) -> bool:
        """이 구역에 몹이 계속 적었나 — 최근 DENSITY_WINDOW_SEC 동안 평균 ≤ LOW_DENSITY, 최대 ≤ LOW_DENSITY_MAX.
        1층(넓어서 화면 밖에도 몹이 있을 수 있음)은 끝까지 한 번 돌아본 뒤에만."""
        if not self.dens or now - self.dens[0][0] < C.DENSITY_WINDOW_SEC * 0.9:
            return False
        if zone.bottom and not self.ends_seen:
            return False
        cs = [c for _t, c in self.dens]
        if zone.bottom:
            return sum(cs) / len(cs) <= C.LOW_DENSITY and max(cs) <= C.LOW_DENSITY_MAX
        return sum(cs) / len(cs) <= C.LOW_DENSITY_UP and max(cs) <= C.LOW_DENSITY_MAX_UP

    def _build_lims(self, ends: list) -> dict:
        """구역 양 끝마다 한계 X 세 개 (찍은 끝에서 안쪽으로 +, 바깥으로 −):
          stand = 스스로 가는 데까지 (기본 EDGE_MARGIN) / flee = 이 밖으로 밀리면 바로 안쪽 텔포 (기본 DANGER_MARGIN)
          out   = 이 밖이면 '안전 범위 밖' — 1층만, 무조건 안쪽으로 (기본 0 = 찍은 끝)
        맵 프로필 tuning.ends 로 끝마다 바꿈 — 예) 죽은나무의 숲 IV 1층 왼쪽 끝은 포탈이라 몹이 쌓이고
        함정은 포탈보다 더 왼쪽 → 포탈 앞까지 붙어서 힐."""
        out = {}
        for zn in self.zones.zones:
            dm = (C.EDGE_MARGIN, C.DANGER_MARGIN) if zn.bottom else (C.EDGE_MARGIN_UP, C.DANGER_MARGIN_UP)
            out[zn.idx] = {}
            for side, edge, sign in (('left', zn.x0, 1.0), ('right', zn.x1, -1.0)):
                offs = {'stand': dm[0], 'flee': dm[1], 'out': 0.0}
                for e in ends:
                    ez = str(e.get('zone', 'bottom'))
                    hit = (zn.bottom and ez in ('bottom', '1층')) or ez == zn.name
                    if hit and e.get('side', 'left') == side:
                        for k in offs:
                            if k in e:
                                offs[k] = float(e[k])
                # 순서 보장: out ≤ flee - 2 ≤ stand - 4 (안쪽 방향 기준)
                offs['flee'] = min(offs['flee'], offs['stand'] - 2.0)
                offs['out'] = min(offs['out'], offs['flee'] - 2.0)
                out[zn.idx][side] = {k: edge + sign * v for k, v in offs.items()}
        return out

    def _rng(self, zone, kind: str):
        L = self.lims[zone.idx]
        return L['left'][kind], L['right'][kind]

    def _within(self, zone, kind: str, x: float) -> bool:
        lo, hi = self._rng(zone, kind)
        return lo <= x <= hi

    def _px_per_unit(self) -> float:
        """화면 px / 미니맵 1단위 — 미니맵은 맵을 1/16 로 줄인 그림 (죽은나무의 숲 IV 실측: 큰 발판 75단위 ≈ 1620px ≈ 16×k).
        맵 프로필 tuning.px_per_unit 으로 직접 지정 가능."""
        v = self.t.get('px_per_unit')
        if v:
            return float(v) * self._s()
        return C.MINIMAP_WORLD_SCALE * float(self.s.k or 1.333)

    def _refresh_keys(self, now: float) -> None:
        """같은 키를 오래 누르고 있으면 게임이 무시 → 가끔 떼었다 다시."""
        if self.mode and now - self.last_refresh > self.refresh_after:
            self.last_refresh = now
            self.refresh_after = rt.jitter(C.KEY_REFRESH_SEC, C.TIMING_JITTER)
            mode, d = self.mode, self.dir
            self._release()
            rt.rsleep(0.05, C.TIMING_JITTER)
            if mode == 'attack':
                io.held.hold_attack()
            elif mode == 'tp':
                io.held.hold_all(d)
            elif mode == 'walk':
                io.held.hold_dir(d)
            self.mode = mode

    def _measure(self, pos, now: float) -> None:
        """움직였는지 / 텔포 한 번 거리 실측."""
        if self.prev is not None:
            dxu = abs(pos[0] - self.prev[0])
            if dxu > 2.0:
                self.last_move_ts = now
            if self.mode == 'tp' and 6.0 < dxu < 100.0 and abs(pos[1] - self.prev[1]) < 4.0:
                self.tp_units = self.tp_units * 0.85 + dxu * 0.15
        self.prev = pos

    # ---------- 동작 ----------
    def _attack_here(self) -> None:
        """멈춰서 공격 키 계속 (힐은 주변 광역이라 방향 상관없음)."""
        if self.mode != 'attack':
            io.held.release_dir()
            io.held.release_tp()
            io.held.hold_attack()
            self.mode = 'attack'
            self.mode_since = time.time()
            self.min_attack = rt.jitter(C.MIN_ATTACK_SEC, C.TIMING_JITTER)
            self.last_refresh = time.time()

    def _go(self, d: str, zone, pos, far: bool) -> bool:
        """d 쪽으로 — 멀면 텔포+공격, 가까우면 걷기. 구역 밖(1층 함정)으로는 안 감."""
        lo, hi = self._rng(zone, 'stand')
        if self.camp is not None and self.camp['c']['zone'] == zone.idx:      # 정리 자리까지는 감
            cx_ = self.camp['c']['x']
            lo, hi = min(lo, cx_ - 1.0), max(hi, cx_ + 1.0)
        sign = 1 if d == RIGHT else -1
        room = (hi - pos[0]) if d == RIGHT else (pos[0] - lo)
        if room <= 1.0 + C.SLIDE_WALK_UNITS:
            self._attack_here()                      # 구역 끝 — 더 안 가고 그 자리에서 공격 (멈춰도 조금 미끄러짐)
            return False
        land = pos[0] + sign * self.tp_units
        # 텔포 뒤엔 8~10 더 미끄러짐 (실측: 스스로 가는 선 50 에서 42·40·33 까지) → 착지가 그만큼 안쪽일 때만
        if far and lo + C.SLIDE_TP_UNITS <= land <= hi - C.SLIDE_TP_UNITS:
            if self.mode != 'tp' or self.dir != d:
                self._release()
                io.held.hold_all(d)                  # 방향 + 텔포 + 공격 (힐은 방향 상관없음)
                self.mode = 'tp'
                self.mode_since = time.time()
                self.min_move = rt.jitter(C.MIN_MOVE_SEC, C.TIMING_JITTER)
                self.stuck_after = rt.jitter(C.STUCK_MOVE_SEC, C.TIMING_JITTER)
                self.dir = d
                self.last_refresh = time.time()
            return True
        # 가까움 / 텔포하면 구역 밖 → 걷기 (공격 키를 누르고 있으면 안 걸어지므로 뗌)
        if self.mode != 'walk' or self.dir != d:
            self._release()
            io.held.hold_dir(d)
            self.mode = 'walk'
            self.mode_since = time.time()
            self.min_move = rt.jitter(C.MIN_MOVE_SEC, C.TIMING_JITTER)
            self.stuck_after = rt.jitter(C.STUCK_MOVE_SEC, C.TIMING_JITTER)
            self.dir = d
            self.last_refresh = time.time()
        return True

    def _unstick(self, pos) -> bool:
        """이동 키를 누르는데 안 움직임 (로프에 매달림·단차 등) → 그쪽으로 점프."""
        d = self.dir
        rt.log(f'[hunt] {C.STUCK_MOVE_SEC:.0f}초째 안 움직임 X={pos[0]:.0f} Y={pos[1]:.0f} → {"→" if d == RIGHT else "←"} 점프')
        self._release()
        io.key_down(d)
        rt.rsleep(0.08, C.TIMING_JITTER)
        io.tap(C.KEY_JUMP, 0.08)
        rt.rsleep(0.35, C.TIMING_JITTER)
        io.key_up(d)
        self.stats['unstick'] = self.stats.get('unstick', 0) + 1
        self._resume()
        return True

    def _sweep(self, zone, pos) -> str:
        """같은 층에 몹이 안 보임 → 구역 끝까지 순회 (끝에 닿으면 반대로)."""
        if self.sweep_dir is None:
            self.sweep_dir = RIGHT if (zone.x1 - pos[0]) > (pos[0] - zone.x0) else LEFT
        s_lo, s_hi = self._rng(zone, 'stand')
        end = s_hi if self.sweep_dir == RIGHT else s_lo
        if abs(end - pos[0]) <= 4.0:
            self.ends_seen.add(self.sweep_dir)
            self.sweep_dir = opposite(self.sweep_dir)
        if not self._go(self.sweep_dir, zone, pos, True):
            self.ends_seen.add(self.sweep_dir)
            self.sweep_dir = opposite(self.sweep_dir)
        return f'몹 없음 → 순회 {"→" if self.sweep_dir == RIGHT else "←"}'

    def _flee_edge(self, zone, pos, now: float) -> bool:
        """구역 끝 가까이 밀려옴 (1층 = 함정 앞, 위 구역 = 발판 끝 — 미끄러워서 맞으면 바로 떨어짐) → 기다리지 않고 안쪽으로 텔포.
        로프로 막 올라선 자리가 발판 끝이면 이걸로 바로 안쪽으로 들어감."""
        f_lo, f_hi = self._rng(zone, 'flee')
        d = RIGHT if (pos[0] - f_lo) < (f_hi - pos[0]) else LEFT
        self.stats['flee'] = self.stats.get('flee', 0) + 1
        rt.log(f'[hunt] !! {zone.name} 끝 근처 X={pos[0]:.0f} (피하는 선 {f_lo:.0f}/{f_hi:.0f})'
               f' → 바로 {"→" if d == RIGHT else "←"} 텔포')
        self._release()
        # 텔포 한 번 탭은 맞아서 경직·공격 모션 중이면 씹혀서 반대로 미끄러져 떨어진 적 있음 →
        # 안쪽 방향키 + 텔포를 실제로 안쪽으로 움직일 때까지 누르고 있음 (경직 풀리자마자 나감, 텔포 안 되면 걸어서라도)
        io.held.hold_dir(d)
        io.turn_before_tp(d)                         # 돌아서기 전에 텔포하면 보던 쪽(함정 쪽)으로 나감 — 실제로 빠졌음
        io.held.hold_tp()
        sign = 1 if d == RIGHT else -1
        x0 = pos[0]
        target = (f_lo + 5.0) if d == RIGHT else (f_hi - 5.0)   # 피하는 선 확실히 안쪽
        need = max(C.FLEE_MIN_MOVE, (target - x0) * sign)
        end = time.time() + rt.jitter(C.FLEE_HOLD_MAX, C.TIMING_JITTER)
        moved = 0.0
        try:
            while time.time() < end and not rt.stopped():
                rt.wait(0.04)
                q = self.s.read()
                if q is None:
                    continue
                moved = (q[0] - x0) * sign
                if moved >= need:
                    break
                if moved <= -max(10.0, self.tp_units * 0.5) and io.held.teleport:
                    # 텔포 한 번만큼 바깥으로 튐 = 텔포가 반대로 나감 → 텔포 멈추고 걸어서만.
                    # (몹에 맞아 몇 칸 밀리는 건 여기 해당 안 됨 — 그때 텔포를 멈추면 얼음 위라 걸어선 못 버텨서
                    #  2층 왼쪽 끝에서 -11 까지 밀린 적 있음. 돌아서기 전 텔포는 TURN_SEC 로 막음)
                    io.held.release_tp()
                    rt.log(f'[hunt]   !! 바깥쪽으로 {moved:+.0f} 튐 (텔포가 반대로?) — 텔포 멈추고 안쪽으로 걷기')
        finally:
            self._release()
        if moved < C.FLEE_MIN_MOVE:
            rt.log(f'[hunt]   → 안쪽으로 {moved:+.0f} 밖에 못 움직임 — 바로 다시')
            self.flee_until = 0.0                    # 맞아서 경직·밀림 중이었음 → 기다리지 않고 다시 피함
        else:
            self.flee_until = time.time() + rt.jitter(0.3, C.TIMING_JITTER)
        self._resume()
        return True

    def _back_inside(self, zone, pos) -> bool:
        """1층 안전 범위 밖(함정 쪽) — 무조건 안쪽으로."""
        self.stats['edge'] += 1
        d = toward(zone.mid - pos[0])
        o_lo, o_hi = self._rng(zone, 'out')
        rt.log(f'[hunt] !! {zone.name} 안전 범위 밖 X={pos[0]:.0f} (범위 {o_lo:.0f}~{o_hi:.0f}) → 안쪽으로')
        self._release()
        act.teleport(d)
        rt.wait(0.35)
        p = self.s.read()
        if p is not None and not self._within(zone, 'out', p[0]):
            act.walk(d, 0.4)
        self._resume()
        return True

    # ---------- 층 바꾸기 ----------
    def _can_switch(self, zone) -> bool:
        if zone.bottom:
            return bool(self.zones.ropes_from(zone.idx))
        return self.zones.bottom is not None

    def _switch(self, zone, pos) -> None:
        self.goal = None
        self.camp = None
        self.dens.clear()
        self.max_stay_up = rt.jitter(C.MAX_STAY_UP_SEC, C.TIMING_JITTER)
        self.empty_since = None
        self.ends_seen.clear()
        self.sweep_dir = None
        if zone.bottom:
            rope = min(self.zones.ropes_from(zone.idx), key=lambda r: abs(r.x - pos[0]))
            self._climb(rope)
        else:
            self._drop(zone, pos)
        self._resume()

    def _climb(self, rope) -> bool:
        """로프 밑으로 가서 위 키로 매달려 올라감. 오르다 몹에 맞아 떨어지면 한 번 더 (CLIMB_TRIES).
        미끄러운 맵이라 '정확히 로프 밑에 멈춰 서기'가 안 됨 (사용자: 정렬이 미끄러져서 아예 못 매달림),
        로프 끝이 바닥에 안 닿아 점프해야 잡힘 (사용자) → 로프 근처(ROPE_NEAR)까지만 가서, 위 키 누른 채 로프 쪽으로 달려가다
        점프 꼭대기가 로프 위에 오도록 점프 (지나쳐 착지하면 반대로 다시)."""
        up_zone = self.zones.zones[rope.upper]
        rt.log(f'[hunt] 로프 X={rope.x:.0f} 로 올라감 → {up_zone.name}')
        self._release()
        bottom = self.zones.zones[rope.lower]
        t_all = time.time()
        for attempt in range(C.CLIMB_TRIES):
            # 1) 로프 근처까지 (멀면 텔포, 가까우면 걷기) — 딱 맞춰 서려고 하지 않음
            for _ in range(14):
                if rt.stopped():
                    return False
                p = self.s.read()
                if p is None:
                    rt.wait(0.1)
                    continue
                d = rope.x - p[0]
                if abs(d) <= C.ROPE_NEAR:
                    break
                land = p[0] + (self.tp_units if d > 0 else -self.tp_units)
                if abs(d) > self.tp_units * 0.9 and self._within(bottom, 'stand', land) and abs(rope.x - land) >= 2.0:
                    act.teleport(toward(d))
                    rt.wait(0.35)
                else:
                    act.walk(toward(d), max(0.05, min(0.3, (abs(d) - C.ROPE_NEAR * 0.5) / max(5.0, self.t['walk_speed']))))
                    rt.wait(0.2)
            p = self.s.read()
            if p is None:
                return False
            z = self._blocked(*p)
            if z is not None:
                rt.log(f'[hunt]   !! 맵 포탈 근처라 위 키 안 누름 (X={p[0]:.0f}, 포탈 X={z["x"]:.0f})')
                return False
            # 2) 위 키 누른 채 로프 쪽으로 달려가다 점프 → 공중에서 로프 잡기 (로프 끝이 바닥에 안 닿음 — 사용자: 점프해서 잡아야 함)
            #    미끄러워서 멈춰 서서 점프는 안 맞음 → 지금 속도로 점프 꼭대기가 로프 위에 오도록 (속도 × JUMP_LEAD_SEC 앞에서) 점프.
            #    못 잡고 지나쳐 착지하면 반대로 다시.
            y0 = p[1]                                    # 1층이 계단처럼 높낮이가 달라서 잡기 시작한 높이 기준
            top_y = y0
            io.key_down('up')
            dkey = None
            t0 = time.time()
            next_jump = t0 + 0.15
            climbing = False
            ok = False
            fell = False
            passes = 0
            jumps = 0
            prev = (t0, p[0])
            vx = 0.0
            try:
                while time.time() - t0 < C.CLIMB_MAX_SEC and not rt.stopped():
                    rt.wait(0.03)
                    q = self.s.read()
                    if q is None:
                        continue
                    tn = time.time()
                    if tn - prev[0] >= 0.06:
                        vx = vx * 0.5 + 0.5 * (q[0] - prev[1]) / (tn - prev[0])
                        prev = (tn, q[0])
                    zq = self.zones.classify(*q)
                    if zq is not None and zq.idx == rope.upper and abs(q[1] - zq.y) <= C.ON_FLOOR_DY:
                        rt.rsleep(C.CLIMB_EXTRA_SEC, C.TIMING_JITTER)     # 꼭대기에서 조금 더 눌러 발판에 올라섬
                        ok = True
                        break
                    top_y = min(top_y, q[1])
                    # 점프만으로도 ≈5 단위 올라감 → 그보다 높이 올라가야 '매달려 오르는 중'
                    if not climbing and q[1] < y0 - C.CLIMB_CONFIRM_DY:
                        climbing = True
                        if dkey:
                            io.key_up(dkey)
                            dkey = None
                    if climbing:
                        if q[1] > top_y + 6.0 and zq is bottom:
                            fell = True                  # 오르다 몹에 맞아 1층으로 떨어짐
                            break
                        continue
                    if tn - t0 > C.GRAB_MAX_SEC:
                        break
                    on_ground = q[1] >= y0 - 1.0
                    d = rope.x - q[0]
                    if not on_ground:
                        continue                         # 공중 — 방향키 그대로 (위 키 누른 채라 로프에 닿으면 잡힘)
                    want = toward(d) if abs(d) > 0.3 else None
                    if want != dkey:
                        if dkey:
                            io.key_up(dkey)
                            if want:
                                passes += 1              # 지나쳐서 반대로
                        dkey = want
                        if dkey:
                            io.key_down(dkey)
                    lead = max(C.ROPE_TOL * 0.6, abs(vx) * C.JUMP_LEAD_SEC)
                    if abs(d) <= lead and (vx * d > 0 or abs(vx) < 1.5) and tn >= next_jump:
                        if self._blocked(*q) is not None:
                            break
                        io.tap(C.KEY_JUMP, 0.06)         # 점프 꼭대기가 로프 위 (위 키 누른 채)
                        jumps += 1
                        next_jump = tn + 0.45
            finally:
                if dkey:
                    io.key_up(dkey)
                io.key_up('up')
            if ok:
                self.stats['climb'] += 1
                rt.log(f'[hunt]   → {up_zone.name} 도착 ({time.time() - t_all:.1f}초, 점프 {jumps}번' + (f', {attempt + 1}번째 시도' if attempt else '') + ')')
                return True
            q = self.s.read()
            why = ('오르다 떨어짐 (몹에 맞음?)' if fell else
                   f'매달렸지만 {C.CLIMB_MAX_SEC:.0f}초 안에 위까지 못 감' if climbing else
                   f'안 잡힘 — 로프 X={rope.x:.0f}, 지금 X={q[0]:.0f}, 점프 {jumps}번, 지나침 {passes}번' if q is not None else '안 잡힘')
            rt.log(f'[hunt]   → 로프 못 탐 ({why}, Y {y0:.0f}→{top_y:.0f})'
                   + (' — 한 번 더' if fell and attempt + 1 < C.CLIMB_TRIES and not rt.stopped() else ''))
            if not fell:
                break                                    # 안 잡힘/시간 초과는 다시 해도 같음
        self.stats['climb_fail'] += 1
        rt.log('[hunt]   → 다시 사냥하다 재시도')
        return False

    def _drop(self, zone, pos) -> bool:
        """위 구역 → 1층: 1층 안전 범위 위에서 ↓+점프."""
        b = self.zones.bottom
        # 위 구역 어디서든 내려가도 됨 (사용자) — 1층 안전 범위 위가 아닐 때만 그 안쪽으로 옮긴 뒤
        s_lo, s_hi = self._rng(b, 'stand')
        tx = max(s_lo + 6.0, min(s_hi - 6.0, pos[0]))
        if abs(tx - pos[0]) > 6.0:
            rt.log(f'[hunt] 1층으로 내려갈 자리 X={tx:.0f} 쪽으로')
            for _ in range(10):
                p = self.s.read()
                if p is None or abs(tx - p[0]) <= 6.0 or rt.stopped():
                    break
                act.teleport(toward(tx - p[0])) if abs(tx - p[0]) > self.tp_units * 0.9 else \
                    act.walk(toward(tx - p[0]), 0.2)
                rt.wait(0.3)
        rt.log(f'[hunt] {zone.name} → 1층 (↓+점프)')
        self._release()
        act.drop_down()
        end = time.time() + 1.5
        while time.time() < end:
            rt.wait(0.1)
            q = self.s.read()
            if q is not None and self.zones.classify(*q) is b:
                self.stats['drop'] += 1
                return True
        rt.log('[hunt]   → 아직 안 내려감')
        return False

    # ---------- 이상할 때 ----------
    def _off_zone(self, pos, now: float) -> bool:
        """사냥 구역이 아닌 곳 (로프 위·공중·다른 작은 발판) — 잠깐이면 기다리고, 오래면 복구."""
        if self.off_since is None:
            self.off_since = now
            return False
        if now - self.off_since < C.OFF_ZONE_SEC:
            return False
        self._release()
        if self.off_tries >= (C.TRAP_MAX_TRIES if self._trap_exit(pos) is not None else C.OFF_MAX_TRIES):
            # 여러 번 해도 못 빠져나옴 → 키 안 누르고 경보, 사람이 빼 주면(사냥 구역에 들어오면) 자동으로 이어서
            if not self.off_alarmed:
                self.off_alarmed = True
                rt.log(f'[hunt] !! 구역 밖 ({pos[0]:.0f},{pos[1]:.0f})에서 {self.off_tries}번 해도 못 빠져나옴 → 키 떼고 경보.'
                       ' 직접 사냥 구역으로 옮겨 주면 이어서 해요')
            self.off_alarm.tick()
            return True
        self.off_since = None
        ex = self._trap_exit(pos)
        if ex is not None:
            self.stats['trap'] = self.stats.get('trap', 0) + (0 if self.off_tries else 1)
            self.off_tries += 1
            self._trap_escape(ex)
            self._resume()
            return True
        rope = next((r for r in self.zones.ropes if abs(r.x - pos[0]) <= 4.0 and pos[1] < r.y - 8.0), None)
        # 등록 안 된 로프: 바로 위가 사냥 구역일 때만, 한 번만 올라가 봄
        # (죽은나무의 숲 IV 가운데 작은 발판 X≈140 은 밑에 로프가 달려 있어서 — ↓ 누르면 그 로프를 잡고,
        #  위 키로 다시 발판에 올라가는 걸 반복했음. 그 위엔 사냥 구역이 없으니 올라갈 이유가 없음)
        if rope is None and not self.off_climbed and self._under_zone(*pos):
            self.off_climbed = True
            if self._try_climb(pos):
                self._resume()
                return True
        if rope is not None:
            rt.log(f'[hunt] 로프에 매달려 있음 (X={pos[0]:.0f}) → 위로 끝까지')
            io.key_down('up')
            try:
                end = time.time() + C.CLIMB_MAX_SEC
                while time.time() < end and not rt.stopped():
                    rt.wait(0.1)
                    q = self.s.read()
                    zq = self.zones.classify(*q) if q is not None else None
                    if zq is not None and abs(q[1] - zq.y) <= C.ON_FLOOR_DY:
                        rt.rsleep(C.CLIMB_EXTRA_SEC, C.TIMING_JITTER)
                        break
            finally:
                io.key_up('up')
        else:
            self._get_down(pos)
        self._resume()
        return True

    def _trap_exit(self, pos):
        """함정에 빠져 옮겨지는 곳(맵 프로필 tuning.trap_exits 의 범위) 안이면 그 항목."""
        for ex in self.t.get('trap_exits') or []:
            if ex['x0'] <= pos[0] <= ex['x1'] and ex['y0'] <= pos[1] <= ex['y1']:
                return ex
        return None

    def _trap_escape(self, ex) -> bool:
        """함정 → 꼭대기 발판으로 옮겨짐 (죽은나무의 숲 IV: 1층 왼쪽 끝 너머 함정 → 맨 위 발판).
        1) 발판 오른쪽 구간(down_tp_x0 이상)에선 ↓+텔포로 내려가짐 (사용자 확인) — 먼저 이걸로
        2) 안 되면 로프 꼭대기(rope_x) 위에서 ↓ 로 로프 잡고 내려감 (사용자)."""
        if self.off_tries <= 1:
            rt.log(f'[hunt] !! 함정에 빠져 {ex.get("name", "꼭대기")}로 옮겨짐 → 내려감')
        speed = max(5.0, float(self.t.get('walk_speed') or 13.0))
        x0 = ex.get('down_tp_x0')
        if x0 is not None:
            x0 = float(x0)
            tx = min(float(ex['x1']) - 3.0, x0 + 4.0)
            for i in range(2):
                p = self.s.read()
                for _ in range(10):                      # 오른쪽 구간으로 (미끄러우니 톡톡)
                    if p is None or p[0] >= x0 + 1.0 or rt.stopped():
                        break
                    act.walk(RIGHT, max(0.04, min(0.25, (tx - p[0]) / speed * 0.6)))
                    rt.wait(0.3)
                    p = self.s.read()
                if p is None or rt.stopped():
                    return False
                if self._trap_exit(p) is not ex:
                    return True
                act.down_teleport()
                rt.wait(0.7)
                q = self.s.read()
                if q is not None and self._trap_exit(q) is not ex:
                    rt.log(f'[hunt]   → ↓+텔포로 내려옴 (X={p[0]:.0f} → 지금 ({q[0]:.0f},{q[1]:.0f}))')
                    return True
            rt.log(f'[hunt]   → ↓+텔포로 안 내려가짐 (X={p[0]:.0f}) — 로프로')
        if 'rope_x' not in ex:
            return False
        return self._rope_down(ex, speed)

    def _rope_down(self, ex, speed: float) -> bool:
        """로프 꼭대기(rope_x) 위에 서서 ↓ → 로프를 잡고 내려감. 미끄러워서 한 번에 딱 못 서므로
        짧게 톡톡 걸어 맞추고, 안 잡히면 rope_x ±0.8, ±1.6 에서 다시."""
        rx = float(ex['rope_x'])
        tol = float(ex.get('tol', C.TRAP_ROPE_TOL))
        for off in (0.0, 0.8, -0.8, 1.6, -1.6):
            if rt.stopped():
                return False
            tx = rx + off
            # 1) 로프 꼭대기 위로 — 톡톡 걸어서 맞추고 미끄러짐이 멈출 때까지 기다림
            p = self.s.read()
            for _ in range(12):
                if p is None or abs(tx - p[0]) <= tol or rt.stopped():
                    break
                dx = tx - p[0]
                act.walk(toward(dx), max(0.03, min(0.15, abs(dx) / speed * 0.6)))
                rt.wait(0.35)
                p = self.s.read()
            if p is None:
                return False
            if self._trap_exit(p) is not ex:
                return True                              # 이미 빠져나옴 (떨어졌거나 밀림)
            # 2) ↓ 누름 → 로프를 잡으면 Y 가 커짐(내려감) → 바닥/발판에 닿아 멈출 때까지 계속
            y0 = p[1]
            io.key_down('down')
            grabbed = False
            try:
                t0 = time.time()
                last_y, still_since = y0, time.time()
                while time.time() - t0 < C.CLIMB_MAX_SEC and not rt.stopped():
                    rt.wait(0.08)
                    q = self.s.read()
                    if q is None:
                        continue
                    if not grabbed:
                        if q[1] > y0 + 1.5:
                            grabbed = True
                        elif time.time() - t0 > 0.8:
                            break                        # 안 잡힘 — 로프 위가 아님
                        continue
                    if abs(q[1] - last_y) > 0.3:
                        last_y, still_since = q[1], time.time()
                    elif time.time() - still_since > 0.6:
                        break                            # 다 내려옴 (발판·바닥에 닿음)
            finally:
                io.key_up('down')
            if grabbed:
                q = self.s.read()
                rt.log(f'[hunt]   → 로프 타고 내려옴 (X={rx + off:.1f}' + (f', 지금 ({q[0]:.0f},{q[1]:.0f})' if q else '') + ')')
                return True
        rt.log(f'[hunt]   → 로프를 못 잡음 (X={rx:.0f} ±1.6 에서 ↓) — 다시 시도')
        return False

    def _under_zone(self, x: float, y: float) -> bool:
        """(x, y) 바로 위에 위 사냥 구역이 있나 — 있어야 등록 안 된 로프로 올라가 볼 가치가 있음."""
        return any(not zn.bottom and zn.y < y - 3.0 and zn.x0 - EDGE_PAD_UP <= x <= zn.x1 + EDGE_PAD_UP
                   for zn in self.zones.zones)

    def _get_down(self, pos) -> bool:
        """사냥 구역 밖(작은 발판·로프 위) → 1층으로. 방법을 번갈아 씀:
          0) 1층 안쪽 방향으로 걸어서 발판 끝에서 떨어지기 — 로프에 매달려 있으면(좌우로 안 움직임) 그 방향+점프로 뛰어내림
          1) ↓+점프 — 발판 밑에 로프가 달려 있으면 ↓ 에 로프를 잡을 수 있어서 두 번째로
          2) 반대 방향으로 걷기/뛰어내리기 (1층 안전 범위 안에 떨어질 때만)"""
        b = self.zones.bottom
        if b is None:
            return False
        k = self.off_tries % 3
        self.off_tries += 1
        d_in = toward(b.mid - pos[0])
        if k == 1:
            rt.log(f'[hunt] 사냥 구역 밖 ({pos[0]:.0f},{pos[1]:.0f}) → ↓+점프로 1층')
            act.drop_down()
            return self._wait_bottom(1.0)
        d = d_in
        if k == 2:
            other = opposite(d_in)
            land = pos[0] + (-OFF_WALK_LAND if other == LEFT else OFF_WALK_LAND)
            if self._within(b, 'stand', land):
                d = other
        rt.log(f'[hunt] 사냥 구역 밖 ({pos[0]:.0f},{pos[1]:.0f}) → {"오른쪽" if d == RIGHT else "왼쪽"}으로 걸어서/뛰어내려 1층')
        x0, y0 = pos
        io.key_down(d)
        t0 = time.time()
        jumped = False
        ok = False
        try:
            while time.time() - t0 < rt.jitter(OFF_WALK_MAX, C.TIMING_JITTER) and not rt.stopped():
                rt.wait(0.08)
                q = self.s.read()
                if q is None:
                    continue
                zq = self.zones.classify(*q)
                if zq is b:
                    ok = True
                    break
                if zq is not None:                        # 다른 사냥 구역(2층)에 섬 — 거기서 사냥
                    ok = True
                    break
                if not jumped and time.time() - t0 > 0.35 and abs(q[0] - x0) < 1.5 and q[1] <= y0 + 2.0:
                    io.tap(C.KEY_JUMP, 0.06)              # 좌우로 안 움직임 = 로프에 매달림 → 방향+점프로 뛰어내림
                    jumped = True
        finally:
            io.key_up(d)
        return ok or self._wait_bottom(0.8)

    def _wait_bottom(self, sec: float) -> bool:
        b = self.zones.bottom
        end = time.time() + sec
        while time.time() < end and not rt.stopped():
            rt.wait(0.1)
            q = self.s.read()
            if q is not None and self.zones.classify(*q) is b:
                return True
        return False

    def _try_climb(self, pos) -> bool:
        """구역 밖 공중에 멈춰 있음 — 등록 안 된 로프에 매달린 것일 수 있음 → 위 키를 잠깐 눌러 올라가지면 끝까지."""
        if self._blocked(*pos) is not None:
            return False
        io.key_down('up')
        climbed = False
        try:
            t0 = time.time()
            y0 = pos[1]
            while time.time() - t0 < C.CLIMB_MAX_SEC and not rt.stopped():
                rt.wait(0.1)
                q = self.s.read()
                if q is None:
                    continue
                if not climbed and time.time() - t0 > 0.6 and q[1] > y0 - 2.0:
                    break                                # 안 올라감 → 로프 아님
                if q[1] < y0 - 2.0:
                    climbed = True
                zq = self.zones.classify(*q)
                if climbed and zq is not None and abs(q[1] - zq.y) <= C.ON_FLOOR_DY:
                    rt.rsleep(C.CLIMB_EXTRA_SEC, C.TIMING_JITTER)
                    break
        finally:
            io.key_up('up')
        if climbed:
            rt.log(f'[hunt] 구역 밖 X={pos[0]:.0f} 에서 로프에 매달려 있었음 → 위로 올라감')
        return climbed

    def _lost(self, now: float) -> bool:
        if self.lost_since is None:
            self.lost_since = now
        if now - self.lost_since > C.LOST_RECOVER_SEC and now - self.last_lost_fix > C.LOST_RECOVER_GAP_SEC:
            self.last_lost_fix = now
            self.lost_since = None
            self._release()
            if self.s.verify() < C.MINIMAP_MATCH_MIN:
                if not self.s.relocate('캐릭 점이 계속 안 보임'):
                    rt.log('[hunt] 미니맵 못 찾음 — 미니맵 창 확인 필요')
            else:
                rt.log('[hunt] 캐릭 점이 3초 이상 안 보임 (다른 유저 점과 겹침?) → 제자리 점프로 확인')
                io.tap(C.KEY_JUMP, 0.05)
            self._resume()
            return True
        return False

    def _escape_bind(self) -> None:
        """속박(← → 버튼 + 게이지) — 좌우 방향키를 번갈아 연타, 풀릴 때까지 (최대 BIND_MAX_SEC)."""
        self._release()
        self.stats['bind'] += 1
        rt.log('[hunt] !! 속박 상태 (← → 표시) → 좌우 번갈아 연타')
        t0 = time.time()
        n = 0
        freed = False
        while time.time() - t0 < C.BIND_MAX_SEC and not rt.stopped():
            for _ in range(C.BIND_BURST):
                for k in ('left', 'right'):
                    io.tap(k, C.BIND_TAP_SEC)
                    rt.rsleep(C.BIND_GAP_SEC, C.TIMING_JITTER)
                    n += 1
            if not self.bind.bound():
                freed = True
                break
        rt.log(f'[hunt]   → {"풀림" if freed else "아직 안 풀림"} ({n}번, {time.time() - t0:.1f}초)')
        if not freed:
            rt.beep(1200, 150)
        self._resume()
