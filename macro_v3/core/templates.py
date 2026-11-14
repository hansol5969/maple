"""해상도 무관 템플릿 매칭 — 여러 배율로 찾고, 한 번 확실히 찾으면 그 배율로 고정.

게임 UI 는 창 높이에 비례해 커지고 작아지므로 (1280x720 ↔ 3126x1758 스크린샷으로 확인)
기대 배율 = 현재 화면 높이 / 템플릿 캡처 당시 화면 높이 를 중심으로 앞뒤를 탐색합니다.

속도: 먼저 템플릿 높이가 ~16px 이 되도록 줄인 흑백 이미지로 빠르게 거르고(~5-40ms),
      걸렸을 때만 원본 해상도 컬러로 그 주변을 정밀 매칭해 최종 점수를 냅니다.
      (최종 점수는 컬러 TM_CCOEFF_NORMED — 기존 임계값과 같은 기준)
"""
import os

import cv2
import numpy as np

GATE_TPL_H = 16.0   # 1차 거르기에서 템플릿 높이 목표 (px)


class ScaledTemplate:
    COARSE = (1.0, 0.9, 1.1, 0.8, 1.22, 0.7, 1.35)
    WIDE = tuple(float(s) for s in np.geomspace(0.4, 1.8, 22))  # 기대 배율을 모를 때

    def __init__(self, path: str, ref_client_h: float, name: str, gate: float = 0.62):
        self.name = name
        self.path = path
        self.img = None
        if os.path.exists(path):
            self.img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.gray = cv2.cvtColor(self.img, cv2.COLOR_BGR2GRAY) if self.img is not None else None
        self.ref_h = float(ref_client_h)
        self.gate = gate
        self.locked = None
        self._cache = {}

    @property
    def ok(self) -> bool:
        return self.img is not None

    def _tpl(self, s: float, gray: bool):
        key = (round(s, 4), gray)
        t = self._cache.get(key)
        if t is None:
            src = self.gray if gray else self.img
            h, w = src.shape[:2]
            tw, th = max(4, int(round(w * s))), max(4, int(round(h * s)))
            t = cv2.resize(src, (tw, th), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
            if len(self._cache) > 300:
                self._cache.clear()
            self._cache[key] = t
        return t

    def match(self, img, client_h: float = None, wide: bool = False, explore: bool = False):
        """img(BGR) 안에서 찾기 → (점수, (x, y, w, h) 또는 None, 배율).
        1차 거르기를 통과 못 하면 box=None (점수는 흑백 거르기 점수).
        explore=True 면 배율이 고정돼 있어도 기대 배율 주변을 같이 탐색 (UI 배율 설정이 바뀐 경우 대비)."""
        if not self.ok or img is None or img.size == 0:
            return -1.0, None, None
        if wide or not client_h:
            scales, s_ref = self.WIDE, 1.0
        elif self.locked and explore:
            base = client_h / self.ref_h
            scales, s_ref = (self.locked,) + tuple(base * f for f in self.COARSE), base
        elif self.locked:
            scales, s_ref = (self.locked,), self.locked
        else:
            base = client_h / self.ref_h
            scales, s_ref = tuple(base * f for f in self.COARSE), base
        th0 = self.img.shape[0]
        work = min(1.0, GATE_TPL_H / (th0 * s_ref))

        # 1) 축소 흑백으로 배율·위치 후보
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if work < 1.0:
            g = cv2.resize(g, (max(1, int(g.shape[1] * work)), max(1, int(g.shape[0] * work))),
                           interpolation=cv2.INTER_AREA)
        best_g = (-1.0, None, None)
        for s in scales:
            t = self._tpl(s * work, gray=True)
            if t.shape[0] > g.shape[0] or t.shape[1] > g.shape[1]:
                continue
            r = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
            _, v, _, loc = cv2.minMaxLoc(r)
            if v > best_g[0]:
                best_g = (float(v), s, loc)
        vg, s0, loc = best_g
        if s0 is None or vg < self.gate:
            return vg, None, s0

        # 2) 원본 해상도 컬러로 후보 주변만 정밀 매칭
        cx, cy = loc[0] / work, loc[1] / work
        exact = self.locked and not wide and s0 == self.locked
        fine = (0.0, -0.015, 0.015) if exact else np.linspace(-0.04, 0.04, 9)
        best = (-1.0, None, s0)
        for f in fine:
            s = s0 * (1.0 + float(f))
            t = self._tpl(s, gray=False)
            m = int(6 / work) + 4
            x0, y0 = max(0, int(cx) - m), max(0, int(cy) - m)
            x1 = min(img.shape[1], int(cx) + t.shape[1] + m)
            y1 = min(img.shape[0], int(cy) + t.shape[0] + m)
            roi = img[y0:y1, x0:x1]
            if roi.shape[0] < t.shape[0] or roi.shape[1] < t.shape[1]:
                continue
            r = cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED)
            _, v, _, l2 = cv2.minMaxLoc(r)
            if v > best[0]:
                best = (float(v), (x0 + l2[0], y0 + l2[1], t.shape[1], t.shape[0]), s)
        return best

    def lock(self, s: float) -> None:
        self.locked = float(s)

    def unlock(self) -> None:
        self.locked = None
