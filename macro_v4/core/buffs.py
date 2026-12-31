"""버프 아이콘 확인 — 화면 오른쪽 위 버프 줄에서 버프마다 아이콘을 찾아, 남은 비율(밝은 부분)을 읽음.

메이플어스 버프 아이콘은 시간이 지날수록 **아래부터 어둡게** 덮임 → 위쪽 밝은 부분 비율 ≈ 남은 시간 비율.
  갱신 성공 = 아이콘이 다시 전부 밝아짐 / 실패 = 그대로 어두움 (또는 아이콘이 없음).

기준 아이콘: profiles/buffs/<키>.png — 막 쓴(전부 밝은) 아이콘, 테두리 안쪽만.
             profiles/buffs/meta.json {"client_h": 캡처 당시 클라이언트 높이} — UI 는 창 높이에 비례해 커짐.

어둡게 덮인 부분은 밝기만 바뀌므로, 아이콘을 가로 띠 여러 개로 나눠 띠마다 정규화 상관(TM_CCOEFF_NORMED)
→ 평균. 덮인 정도와 상관없이 같은 아이콘이면 0.85 이상, 다른 곳은 0.4 이하.
아래쪽 띠는 왼쪽에 남은 시간 숫자가 있어서 오른쪽만 비교.

버프 줄은 순서가 바뀌고(새로 쓴 게 앞으로 등) 상시 버프 아이콘과 섞임 → 자리 대신 줄 전체에서 찾고,
닮은 아이콘이 여럿이면 전부 후보로 돌려줌. 갱신 판정은 hunter 에서 '쓰기 전보다 밝은 후보가 늘었나'.
"""
import json
import os

import cv2
import numpy as np

from .profiles import PROFILES_DIR

BUFF_DIR = os.path.join(PROFILES_DIR, 'buffs')

STRIPS = 6            # 가로 띠 개수
DIGIT_ROW = 0.70      # 이 아래 띠는 숫자 때문에
DIGIT_COL = 0.55      #   이 오른쪽만 비교
FOUND_MIN = 0.65      # 이 점수 이상이면 그 버프 아이콘 (같은 아이콘 0.85+, 다른 아이콘 0.4 이하)
COARSE_MIN = 0.50     # 1차(절반 크기 흑백) 후보 기준
MAX_CANDS = 4         # 버프 하나당 볼 후보 수 (닮은 아이콘이 여럿일 때)
FRESH_MIN = 0.85      # 밝은 부분이 이 비율 이상이면 막 쓴 것 (갱신 성공)
BAR_Y = (0.03, 0.30)  # 버프 줄을 찾을 화면 범위 (높이 비율 — 버프가 많아 두 줄이 돼도)
BAR_X = (0.25, 1.00)  #                        (너비 비율 — 버프가 많아 왼쪽으로 길어져도)


class BuffIcons:
    def __init__(self, cap, keys):
        self.cap = cap
        self.ref_h = 1402.0
        try:
            with open(os.path.join(BUFF_DIR, 'meta.json'), encoding='utf-8') as f:
                self.ref_h = float(json.load(f).get('client_h', self.ref_h))
        except Exception:
            pass
        self.base = {}
        for k in keys:
            p = os.path.join(BUFF_DIR, f'{k}.png')
            if os.path.exists(p):
                img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    self.base[k] = img
        self.scale = None
        self.tpl = {}

    @property
    def keys(self) -> list:
        return list(self.base)

    # ---------- 준비 ----------
    def _prepare(self, client_h: int) -> None:
        s = client_h / self.ref_h
        if self.scale is not None and abs(s - self.scale) < 1e-3:
            return
        self.scale = s
        self.tpl = {}
        for k, img in self.base.items():
            t = img if abs(s - 1) < 1e-3 else cv2.resize(
                img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
            c = 0.5 if t.shape[0] * 0.5 >= 24 else 1.0          # 1차 찾기는 절반 크기 흑백으로 (빠르게)
            tc = t if c == 1.0 else cv2.resize(t, None, fx=c, fy=c, interpolation=cv2.INTER_AREA)
            tc = cv2.cvtColor(tc, cv2.COLOR_BGR2GRAY)
            self.tpl[k] = (t, self._strips(t), c, tc, self._strips(tc))

    @staticmethod
    def _strips(t) -> list:
        th, tw = t.shape[:2]
        out = []
        edges = np.linspace(0, th, STRIPS + 1).astype(int)
        for a, b in zip(edges[:-1], edges[1:]):
            x0 = int(tw * DIGIT_COL) if b > th * DIGIT_ROW else 0
            if b > a and t[a:b, x0:tw].std() > 3:               # 단색 띠는 상관이 안 나와서 뺌
                out.append((a, b, x0))
        return out

    @staticmethod
    def _score_map(bar, t, strips):
        H, W = bar.shape[:2]
        th, tw = t.shape[:2]
        if H < th or W < tw or not strips:
            return None
        acc = None
        for a, b, x0 in strips:
            r = cv2.matchTemplate(bar, np.ascontiguousarray(t[a:b, x0:tw]), cv2.TM_CCOEFF_NORMED)
            r = np.clip(np.nan_to_num(r, nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)
            rr = r[a:a + H - th + 1, x0:x0 + W - tw + 1]       # 아이콘 왼쪽 위 기준으로 맞춤
            acc = rr if acc is None else acc + rr
        return acc / len(strips)

    # ---------- 읽기 ----------
    def bar(self, img=None):
        if img is None:
            img = self.cap.grab()
        h, w = img.shape[:2]
        return img[int(h * BAR_Y[0]):int(h * BAR_Y[1]), int(w * BAR_X[0]):w], h

    def read(self, keys=None, img=None) -> dict:
        """{키: [(점수, 밝은 비율, x, y), ...]} — 그 버프와 닮은 아이콘 전부 (점수 높은 순, 없으면 []).

        버프 줄은 순서가 바뀌고 다른 상시 버프와 섞이므로 자리로 찾지 않고 줄 전체에서 찾음.
        닮은 아이콘이 여럿이면 다 돌려줌 → 판정은 '쓰기 전보다 밝은 아이콘이 늘었나' 로 (hunter)."""
        bar, client_h = self.bar(img)
        self._prepare(client_h)
        bc_cache = {}
        out = {}
        for k in (keys if keys is not None else self.keys):
            if k not in self.tpl:
                continue
            t, st, c, tc, stc = self.tpl[k]
            if c not in bc_cache:
                bc = bar if c == 1.0 else cv2.resize(bar, None, fx=c, fy=c, interpolation=cv2.INTER_AREA)
                bc_cache[c] = cv2.cvtColor(bc, cv2.COLOR_BGR2GRAY)
            out[k] = self._find_all(bar, bc_cache[c], t, st, c, tc, stc)
        return out

    def _find_all(self, bar, bar_c, t, st, c, tc, stc) -> list:
        m = self._score_map(bar_c, tc, stc)
        if m is None:
            return []
        th, tw = t.shape[:2]
        tch, tcw = tc.shape[:2]
        m = m.copy()
        found = []
        for _ in range(MAX_CANDS):
            _, mx, _, (X, Y) = cv2.minMaxLoc(m)
            if mx < COARSE_MIN:
                break
            # 이 자리 주변은 다음 후보에서 뺌 (아이콘 하나 크기만큼)
            m[max(0, Y - int(tch * 0.7)):Y + int(tch * 0.7) + 1, max(0, X - int(tcw * 0.7)):X + int(tcw * 0.7) + 1] = -1
            # 원래 크기 컬러로 그 주변만 다시 → 최종 점수/위치
            X, Y = int(round(X / c)), int(round(Y / c))
            pad = int(4 / c)
            x0, y0 = max(0, X - pad), max(0, Y - pad)
            sub = bar[y0:min(bar.shape[0], Y + th + pad), x0:min(bar.shape[1], X + tw + pad)]
            m2 = self._score_map(sub, t, st)
            if m2 is None:
                continue
            _, sc, _, (dx, dy) = cv2.minMaxLoc(m2)
            X, Y = x0 + dx, y0 + dy
            if sc < FOUND_MIN or any(abs(X - f[2]) < tw * 0.5 and abs(Y - f[3]) < th * 0.5 for f in found):
                continue
            found.append((float(sc), self._bright(bar, t, X, Y), X, Y))
        found.sort(key=lambda f: -f[0])
        return found

    @staticmethod
    def _bright(bar, t, X, Y) -> float:
        """아이콘 오른쪽 부분을 줄마다 기준과 밝기 비교 → 밝은 줄 비율 (= 남은 시간 비율)."""
        th, tw = t.shape[:2]
        cell = bar[Y:Y + th, X:X + tw].astype(np.float32)
        c0, c1 = int(tw * DIGIT_COL), int(tw * 0.95)
        tg = t[:, c0:c1].astype(np.float32).mean(axis=(1, 2))
        lg = cell[:, c0:c1].mean(axis=(1, 2))
        ok = tg > 25
        if not ok.any():
            return 1.0
        return float(np.mean(lg[ok] / tg[ok] >= 0.8))
