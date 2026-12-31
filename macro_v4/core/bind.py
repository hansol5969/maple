"""속박(좌우 연타) 상태 감지 — 캐릭 머리 위에 ← → 버튼 두 개 + 노랑/빨강 게이지(오른쪽 끝 해골)가 뜨면
좌우 방향키를 번갈아 연타해야 풀림 (사용자 캡처 2026-11-14, 망각의길3 몹).

기준 그림: assets/bind/left.png, right.png (← → 버튼 — 지금 눌러야 할 쪽이 밝게 바뀜), skull.png (게이지 끝 해골).
캡처 당시 클라이언트 높이 1402 기준 → 창 크기에 맞춰 배율.
화면 전체를 절반 크기 흑백으로 찾음 (장당 ~20ms) — 사냥 루프에서 캐릭이 안 움직일 때만 검사.
점수: 같은 그림 0.96~1.0, 평소 사냥/마을 화면 최고 0.70 → 버튼이나 해골 하나가 0.86 이상, 또는 둘 다 0.78 이상이면 속박.
"""
import os

import cv2
import numpy as np

from . import runtime as rt

REF_H = 1402.0
SCALE = 0.5            # 찾을 때 줄이는 배율 (빠르게)
ONE_MIN = 0.86         # 하나만으로 속박 판정
BOTH_MIN = 0.78        # 버튼 + 해골 둘 다 이 이상이면 속박
SEARCH_Y = (0.0, 0.88)  # 화면 아래 UI 줄은 뺌


class BindDetector:
    def __init__(self, cap):
        self.cap = cap
        d = os.path.join(rt.ROOT, 'assets', 'bind')
        self.base = {}
        for name in ('left', 'right', 'skull'):
            p = os.path.join(d, f'{name}.png')
            if os.path.exists(p):
                img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
                if img is not None:
                    self.base[name] = img
        self.h = None
        self.tpl = {}
        self.last = {}

    @property
    def ok(self) -> bool:
        return bool(self.base)

    def _prepare(self, client_h: int) -> None:
        if self.h == client_h:
            return
        self.h = client_h
        s = client_h / REF_H * SCALE
        self.tpl = {k: cv2.resize(v, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) for k, v in self.base.items()}

    def scores(self, img=None) -> dict:
        if img is None:
            img = self.cap.grab()
        h, w = img.shape[:2]
        self._prepare(h)
        g = cv2.cvtColor(img[int(h * SEARCH_Y[0]):int(h * SEARCH_Y[1])], cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
        out = {}
        for k, t in self.tpl.items():
            if g.shape[0] < t.shape[0] or g.shape[1] < t.shape[1]:
                out[k] = 0.0
                continue
            r = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
            out[k] = float(np.nan_to_num(r, nan=0.0, posinf=0.0, neginf=0.0).max())
        self.last = out
        return out

    def bound(self, img=None) -> bool:
        if not self.ok:
            return False
        sc = self.scores(img)
        btn = max(sc.get('left', 0.0), sc.get('right', 0.0))
        sk = sc.get('skull', 0.0)
        return btn >= ONE_MIN or sk >= ONE_MIN or (btn >= BOTH_MIN and sk >= BOTH_MIN)
