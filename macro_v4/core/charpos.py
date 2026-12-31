"""화면에서 내 캐릭 위치 (발끝) 찾기.

1) 이름표(예: '르에')의 흰 글자 모양 매칭 — 보이면 정확함.
   이름표 상자는 반투명이라 뒤 배경(눈·하늘·로프)이 비쳐서, 그림 그대로가 아니라 '흰 글자' 만 뽑아 비교.
   하지만 몹 사이에 서면 몹 이름표·HP 바·힐 이펙트에 가려서 안 보임 (사용자 지적).
2) 그래서 이름표가 보일 때마다 '미니맵 위치 → 화면 위치' 를 기록해 둠 (구역별, X 4칸 단위).
   카메라는 같은 자리에선 같은 식으로 따라오므로(맵 끝에선 멈춤), 이름표가 가려지면 기록으로 어림.
3) 기록도 없으면 마지막으로 본 위치, 그것도 없으면 화면 가운데.

기록은 맵 프로필(data.camera)에 클라이언트 크기별로 저장 → 다음 실행부터 바로 씀.
이름표 그림: profiles/char_name.png (+ char_name.json {"client_h": 캡처 당시 높이}) — 캐릭이 바뀌면 다시 잡기.
"""
import json
import os

import cv2
import numpy as np

from .profiles import PROFILES_DIR

NAME_PATH = os.path.join(PROFILES_DIR, 'char_name.png')
NAME_META = os.path.join(PROFILES_DIR, 'char_name.json')
FOUND_MIN = 0.60       # 흰 글자 모양 일치도 (같은 이름표 0.8~1.0, 다른 곳 ≤0.4)
FULL_EVERY = 1.0       # 마지막 위치 근처에서 못 찾을 때 화면 전체 검사 간격 (전체는 ~60ms)
BIN = 4.0           # 미니맵 X 몇 단위마다 기록
EMA = 0.3


def _white(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    return ((hsv[..., 2] > 190) & (hsv[..., 1] < 50)).astype(np.uint8) * 255


def save_name_template(img, rect, client_h: int) -> None:
    x1, y1, x2, y2 = rect
    crop = img[y1:y2, x1:x2]
    cv2.imencode('.png', crop)[1].tofile(NAME_PATH)
    with open(NAME_META, 'w', encoding='utf-8') as f:
        json.dump({'client_h': client_h}, f)


class CharLocator:
    def __init__(self, prof, client_size: tuple):
        self.prof = prof
        self.tpl0 = None
        self.ref_h = 1440.0
        if os.path.exists(NAME_PATH):
            col = cv2.imdecode(np.fromfile(NAME_PATH, dtype=np.uint8), cv2.IMREAD_COLOR)
            if col is not None:
                self.tpl0 = _white(col)
            try:
                with open(NAME_META, encoding='utf-8') as f:
                    self.ref_h = float(json.load(f).get('client_h', 1440))
            except Exception:
                pass
        self.tpl = None
        self.tpl_h = None
        self.key = f'{client_size[0]}x{client_size[1]}'
        cam = prof.data.setdefault('camera', {})
        self.table = cam.setdefault(self.key, {})      # "구역:칸" → [x비율, y비율, 횟수]
        self.last = None            # (x, y) 마지막으로 이름표로 본 발끝
        self.last_src = ''
        self.dirty = False
        self.next_full = 0.0

    @property
    def ok(self) -> bool:
        return self.tpl0 is not None

    def _prep(self, h: int):
        if self.tpl_h == h or self.tpl0 is None:
            return
        s = h / self.ref_h
        self.tpl = self.tpl0 if abs(s - 1) < 1e-3 else cv2.resize(self.tpl0, None, fx=s, fy=s, interpolation=cv2.INTER_NEAREST)
        self.tpl_h = h

    def find_tag(self, img):
        """이름표 → (발끝 x, 발끝 y, 점수) 또는 None."""
        if self.tpl0 is None:
            return None
        h, w = img.shape[:2]
        self._prep(h)
        # 마지막 위치 근처부터 (빠르고 다른 유저 이름표에 덜 헷갈림), 못 찾으면 가끔 전체
        import time as _t
        regions = []
        if self.last is not None:
            rx, ry = int(self.last[0]), int(self.last[1])
            regions.append((max(0, rx - w // 4), max(0, ry - h // 5), min(w, rx + w // 4), min(h, ry + h // 5)))
        if self.last is None or _t.time() >= self.next_full:
            regions.append((0, 0, w, int(h * 0.9)))
        th, tw = self.tpl.shape[:2]
        for x1, y1, x2, y2 in regions:
            if x2 - x1 < tw or y2 - y1 < th:
                continue
            if (x1, y1, x2, y2) == (0, 0, w, int(h * 0.9)):
                self.next_full = _t.time() + FULL_EVERY
            r = np.nan_to_num(cv2.matchTemplate(_white(img[y1:y2, x1:x2]), self.tpl, cv2.TM_CCOEFF_NORMED))
            _, mx, _, (lx, ly) = cv2.minMaxLoc(r)
            if mx >= FOUND_MIN:
                cx = x1 + lx + tw / 2.0
                top = y1 + ly
                return cx, top - 3.0 * h / 1440.0, float(mx)
        return None

    def _bin(self, zone_idx, ux: float) -> str:
        return f'{zone_idx}:{int(ux // BIN)}'

    def _learn(self, zone_idx, ux: float, sx: float, sy: float, w: int, h: int) -> None:
        k = self._bin(zone_idx, ux)
        v = self.table.get(k)
        rx, ry = sx / w, sy / h
        if v is None:
            self.table[k] = [round(rx, 4), round(ry, 4), 1]
        else:
            self.table[k] = [round(v[0] + (rx - v[0]) * EMA, 4), round(v[1] + (ry - v[1]) * EMA, 4), min(99, v[2] + 1)]
        self.dirty = True

    def _lookup(self, zone_idx, ux: float, w: int, h: int):
        if zone_idx is None:
            return None
        b = int(ux // BIN)
        near = []
        for k, v in self.table.items():
            zi, bi = k.split(':')
            if zi == str(zone_idx) and abs(int(bi) - b) <= 3:
                near.append((abs(int(bi) - b), v))
        if not near:
            return None
        near.sort(key=lambda t: t[0])
        d0, v0 = near[0]
        return v0[0] * w, v0[1] * h

    def locate(self, img, pos, zone_idx):
        """→ (x, y, 출처) 출처 = 'tag' / 'learned' / 'last' / 'center'."""
        h, w = img.shape[:2]
        tag = self.find_tag(img)
        if tag is not None:
            self.last = (tag[0], tag[1])
            if pos is not None and zone_idx is not None:
                self._learn(zone_idx, pos[0], tag[0], tag[1], w, h)
            self.last_src = 'tag'
            return tag[0], tag[1], 'tag'
        if pos is not None:
            est = self._lookup(zone_idx, pos[0], w, h)
            if est is not None:
                self.last_src = 'learned'
                return est[0], est[1], 'learned'
        if self.last is not None:
            self.last_src = 'last'
            return self.last[0], self.last[1], 'last'
        self.last_src = 'center'
        return w / 2.0, h * 0.62, 'center'

    def save(self) -> None:
        if self.dirty:
            self.prof.save()
            self.dirty = False
