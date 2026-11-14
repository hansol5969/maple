"""새 포탈 감시 — 미니맵에 원래(기준 이미지) 없던 포탈 아이콘이 생기면 사냥은 계속하면서 음성으로 알림.

방법: 지금 미니맵을 기준 이미지 좌표로 맞춰 비교 → 기준에 없던 물체 중
      - 크기가 아이콘 정도 (지름 7~30 맵 단위)
      - 같은 자리에 NEW_PORTAL_CONFIRM 번 연속 (≈ 6초) 그대로 있음 (움직이는 유저 점은 걸러짐)
      - 꽉 찬 단색 원이 아님 (유저/NPC 점은 진한 색으로 꽉 참, 포탈은 고리 모양)
      - 내 캐릭 점 자리가 아님
알림: NEW_PORTAL_REPEAT_SEC 마다 계속 (음성 + 알림음 + 짧은 경보음).
      Ctrl+F11 을 누르거나, NEW_PORTAL_GONE_SEC 동안 한 번도 안 보일 때(진짜 사라짐)만 멈춤.
      캐릭이 아이콘 위를 지나가 잠깐 가려지는 건 사라진 걸로 안 봄.
"""
import os
import time
from datetime import datetime

import cv2
import numpy as np

import config as C
from . import alert
from . import runtime as rt


class NewPortalWatch:
    def __init__(self, session):
        self.s = session
        self.cands = []          # [x, y, 연속 횟수, 마지막 본 시각] (맵 단위)
        self.alerting = []       # 지금 알리는 중인 포탈 [[x, y, 마지막으로 본 시각]]
        self.muted = []          # 끈 자리
        self.next_check = time.time() + C.NEW_PORTAL_CHECK_SEC
        self.next_say = 0.0

    # ---------- 검출 ----------
    def _detect(self) -> list:
        s = self.s
        if s.mm is None or s.ref is None:
            return []
        ref = s.ref
        rh, rw = ref.shape[:2]
        k_ref = s.prof.k_for_scale(1.0)
        img = s.mm.grab(s.cap)
        if img.shape[0] < 8 or img.shape[1] < 8:
            return []
        cur = cv2.resize(img, (rw, rh), interpolation=cv2.INTER_AREA if img.shape[1] > rw else cv2.INTER_LINEAR)
        d = cv2.absdiff(cur, ref).max(axis=2)
        m = (d > 70).astype(np.uint8) * 255
        if s.mask is not None and s.mask.shape == m.shape:
            m = cv2.bitwise_and(m, cv2.erode(s.mask, np.ones((3, 3), np.uint8)))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _lab, st, _ce = cv2.connectedComponentsWithStats(m, connectivity=8)
        hsv = cv2.cvtColor(cur, cv2.COLOR_BGR2HSV)
        me = s.mm.det.last                         # 내 점 (현재 미니맵 픽셀)
        me_ref = None if me is None else (me[0] * rw / s.mm.w, me[1] * rh / s.mm.h)
        out = []
        for i in range(1, n):
            x, y, w, h, a = st[i]
            du = max(w, h) / k_ref
            if a / (k_ref * k_ref) < 20 or not (7 <= du <= 30) or not (0.55 <= w / max(1, h) <= 1.8):
                continue
            cx, cy = x + w / 2.0, y + h / 2.0
            if me_ref is not None and (cx - me_ref[0]) ** 2 + (cy - me_ref[1]) ** 2 < (12 * k_ref) ** 2:
                continue
            # 가장 진한 색 덩어리가 꽉 찬 원이면 유저/NPC 점 → 제외
            sub = hsv[y:y + h, x:x + w]
            sat = ((sub[..., 1] > 120) & (sub[..., 2] > 150)).astype(np.uint8)
            nn, _ll, ss, _cc = cv2.connectedComponentsWithStats(sat, connectivity=8)
            if nn > 1:
                j = 1 + int(np.argmax(ss[1:, cv2.CC_STAT_AREA]))
                fill = ss[j, cv2.CC_STAT_AREA] / float(max(1, ss[j, cv2.CC_STAT_WIDTH] * ss[j, cv2.CC_STAT_HEIGHT]))
                if fill > 0.62:
                    continue
            out.append((cx / k_ref, cy / k_ref))
        return out

    # ---------- 사냥 루프에서 호출 ----------
    def tick(self, now: float, detect: bool = True) -> None:
        """사냥 루프에서 매 사이클. detect=False 면 검사는 쉬고 알림 반복만."""
        if not C.NEW_PORTAL_ALERT:
            return
        if detect and now >= self.next_check:
            self.next_check = now + C.NEW_PORTAL_CHECK_SEC
            self._check(now)
        self._announce(now)

    def _check(self, now: float) -> None:
        try:
            found = self._detect()
        except Exception as e:
            rt.log(f'[portal] 검사 오류(무시): {e}')
            return
        near = lambda a, b, r=6.0: (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 <= r * r
        # 후보 갱신 — 같은 자리(±6)면 연속 횟수 +1
        for p in found:
            for c in self.cands:
                if near(p, c):
                    c[0], c[1], c[2], c[3] = p[0], p[1], c[2] + 1, now
                    break
            else:
                self.cands.append([p[0], p[1], 1, now])
        self.cands = [c for c in self.cands if now - c[3] <= C.NEW_PORTAL_CHECK_SEC * 1.6]
        confirmed = [(c[0], c[1]) for c in self.cands
                     if c[2] >= C.NEW_PORTAL_CONFIRM and not any(near((c[0], c[1]), m, 10) for m in self.muted)]

        for p in confirmed:
            for a in self.alerting:
                if near(p, a, 10):
                    a[2] = now                        # 아직 있음
                    break
            else:
                rt.log(f'[portal] !! 새 포탈 감지 (X={p[0]:.0f} Y={p[1]:.0f}) — 사냥은 계속, '
                       f'{C.NEW_PORTAL_REPEAT_SEC:.0f}초마다 알림, 끄려면 Ctrl+F11')
                self.alerting.append([p[0], p[1], now])
                self._save_diag()
                self.next_say = 0.0
        gone = [a for a in self.alerting if now - a[2] > C.NEW_PORTAL_GONE_SEC]
        if gone:
            rt.log(f'[portal] 새 포탈이 {C.NEW_PORTAL_GONE_SEC:.0f}초 동안 안 보임 — 사라진 걸로 보고 알림 멈춤')
            self.alerting = [a for a in self.alerting if a not in gone]

    def _announce(self, now: float) -> None:
        if self.alerting and now >= self.next_say:
            self.next_say = now + C.NEW_PORTAL_REPEAT_SEC
            alert.chime()
            alert.say(C.ALERT_TEXT_PORTAL)
            rt.beep(1500, 120)
            rt.beep(1000, 120)

    def mute(self) -> None:
        if self.alerting:
            self.muted.extend((a[0], a[1]) for a in self.alerting)
            rt.log(f'[portal] 알림 끔 (Ctrl+F11) — {len(self.alerting)}곳 이후 무시')
            self.alerting = []

    def _save_diag(self) -> None:
        try:
            d = os.path.join(rt.LOG_DIR, 'diag')
            os.makedirs(d, exist_ok=True)
            ok, buf = cv2.imencode('.png', self.s.cap.grab())
            if ok:
                buf.tofile(os.path.join(d, f'new_portal_{datetime.now():%Y%m%d_%H%M%S}.png'))
        except Exception:
            pass
