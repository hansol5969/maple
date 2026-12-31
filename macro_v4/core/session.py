"""게임 창 + 캡처 + 미니맵을 묶어서 관리 — 해상도/창 크기가 바뀌면 미니맵을 다시 찾음."""
import cv2

import config as C
from . import runtime as rt
from .minimap import LocateResult, Minimap, find_map_portals, locate, match_at


class Session:
    def __init__(self, prof, win, cap):
        self.prof = prof
        self.win = win
        self.cap = cap
        self.ref = prof.load_ref()
        self.mask = prof.load_mask()
        if self.mask is not None and self.ref is not None and self.mask.shape[:2] != self.ref.shape[:2]:
            self.mask = None
        self.mm = None
        self.result = None

    @property
    def k(self) -> float:
        return self.mm.k if self.mm else 0.0

    def expected_scale(self) -> float:
        """UI 는 창 높이에 비례 → 기준 캡처 당시 높이 대비 지금 높이."""
        return self.win.height / self.prof.ref_client_h

    def locate(self, screen=None) -> LocateResult:
        if self.ref is None:
            return LocateResult(None, 0.0, -1.0)
        screen = self.cap.grab() if screen is None else screen
        r = locate(screen, self.ref, expected=self.expected_scale(), mask=self.mask)
        if not r.ok(C.MINIMAP_MATCH_MIN):
            r2 = locate(screen, self.ref, broad=True, mask=self.mask)
            if r2.score > r.score:
                r = r2
        self.result = r
        return r

    def apply(self, r: LocateResult) -> None:
        k = self.prof.k_for_scale(r.scale)
        self.mm = Minimap(r.rect, k, self.prof.dot, self.prof.tuning['near_radius'])
        mmc = self.prof.minimap
        mmc['last_rect'] = list(r.rect)
        mmc['last_client'] = [self.win.width, self.win.height]
        mmc['last_scale'] = round(r.scale, 4)
        mmc['last_score'] = round(r.score, 3)

    def locate_and_apply(self) -> LocateResult:
        r = self.locate()
        if r.ok(C.MINIMAP_MATCH_MIN):
            self.apply(r)
        return r

    def no_up_zones(self) -> list:
        """위 키 금지 구역 — 기준 이미지에서 자동으로 찾은 맵 포탈 + 셋업에서 직접 표시한 자리."""
        guard = float(self.prof.tuning.get('portal_guard', 20.0))
        margin = float(self.prof.tuning.get('portal_margin', 8.0))
        zones = []
        if self.ref is not None:
            for x, y, r in find_map_portals(self.ref, self.prof.k_for_scale(1.0)):
                zones.append({'x': x, 'y': y, 'r': max(guard, r + margin), 'src': '자동(맵 포탈)'})
        for z in self.prof.data.get('no_up') or []:
            zones.append({'x': float(z['x']), 'y': float(z['y']), 'r': float(z.get('r', guard)), 'src': '직접 표시'})
        return zones

    def read(self):
        """내 캐릭 위치 (맵 단위) 또는 None."""
        if self.mm is None:
            return None
        return self.mm.read(self.cap)

    def verify(self) -> float:
        """지금 미니맵 자리에 기준 이미지가 그대로 있는지 (조금 밀렸으면 따라감)."""
        if self.mm is None or self.ref is None:
            return -1.0
        x1, y1, x2, y2 = self.mm.rect
        w, h = x2 - x1, y2 - y1
        m = max(6, int(0.05 * w))
        x0, y0 = max(0, x1 - m), max(0, y1 - m)
        roi = self.cap.grab(x0, y0, w + (x1 - x0) + m, h + (y1 - y0) + m)
        v, (dx, dy) = match_at(roi, self.ref, (w, h), self.mask)
        if v >= C.MINIMAP_MATCH_MIN:
            nx, ny = x0 + dx, y0 + dy
            if (nx, ny) != (x1, y1):
                rt.log(f'[minimap] 위치 보정 ({x1},{y1}) → ({nx},{ny})')
                self.mm.rect = (nx, ny, nx + w, ny + h)
                self.mm.det.last = None
        return v

    def relocate(self, reason: str = '') -> bool:
        rt.log(f'[minimap] 다시 찾기{" — " + reason if reason else ""}')
        r = self.locate()
        if not r.ok(C.MINIMAP_MATCH_MIN):
            rt.log(f'[minimap] !! 못 찾음 (일치도 {r.score:.2f})')
            return False
        self.apply(r)
        rt.log(f'[minimap] 찾음 rect={r.rect} 배율={r.scale:.3f} 일치도={r.score:.2f} k={self.mm.k:.3f}')
        return True


def ref_overlay(screen, rect, color=(0, 255, 0)):
    vis = screen.copy()
    if rect:
        cv2.rectangle(vis, tuple(rect[:2]), tuple(rect[2:]), color, max(2, screen.shape[0] // 400))
    return vis
