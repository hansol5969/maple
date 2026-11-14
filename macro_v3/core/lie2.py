"""메이플어스 거짓말 탐지기 (2단계) 감지 — 자동으로 풀지 않습니다.
알아채는 즉시 키를 전부 떼고 사람을 불러서, 직접 푼 뒤 사냥을 이어가게 하는 용도.

 1) 클릭 단계: 모양·색이 랜덤으로 변하며 움직이는 덩어리 위에 연노랑 글씨
              '거짓말 탐지기가 / 발동 되었습니다 / 입력을 위해 먼저 / N번 클릭하세요'
    → 덩어리 색/배경과 상관없이 '연노랑 글씨 모양'만 뽑아서 비교 (굵은/얇은 글씨 템플릿 2개)
 2) 입력 단계: 보라색 창 '아래 이미지 안의 한글을 보이는 대로 입력한 후 엔터키를 눌러주세요'
    → 일반 템플릿 매칭
"""
import os

import cv2
import numpy as np

from .templates import ScaledTemplate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, 'assets')
REF_H = 1402.0     # 템플릿을 잘라낸 스크린샷의 게임 화면 높이
WORK = 0.4         # 클릭 단계 검사용 축소 배율 (속도)
BLUR = 0.8         # 축소 후 번짐 — 굵은/얇은 글씨 차이 흡수


def _imread(path, flags=cv2.IMREAD_COLOR):
    if not os.path.exists(path):
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), flags)


def yellow_mask(img: np.ndarray) -> np.ndarray:
    """탐지기 안내 글씨(연노랑) 픽셀 = 1. 흰 눈/주황 용암/초록 덩어리는 대부분 빠짐."""
    b, g, r = [c.astype(np.int16) for c in cv2.split(img)]
    return ((r > 170) & (g > 160) & (b < np.minimum(r, g) - 35)).astype(np.float32)


def _prep(mask: np.ndarray, scale: float) -> np.ndarray:
    h, w = mask.shape[:2]
    m = cv2.resize(mask, (max(4, int(round(w * scale))), max(4, int(round(h * scale)))),
                   interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(m, (0, 0), BLUR)


def _ncc(f: np.ndarray, t: np.ndarray) -> np.ndarray:
    """평균 뺀 정규화 상관 + 분산 하한 — 글씨 없는(균일한) 영역은 0점 근처가 되게."""
    tz = t - t.mean()
    tn2 = float((tz * tz).sum())
    n = t.size
    ones = np.ones_like(t)
    num = cv2.matchTemplate(f, tz, cv2.TM_CCORR)
    s1 = cv2.matchTemplate(f, ones, cv2.TM_CCORR)
    s2 = cv2.matchTemplate(f * f, ones, cv2.TM_CCORR)
    var = s2 - s1 * s1 / n
    return num / (np.sqrt(tn2 * np.maximum(var, 0.25 * tn2)) + 1e-6)


class Lie2Detector:
    def __init__(self):
        self.click_tpls = []
        for name in ('lie2_click_bold.png', 'lie2_click_thin.png'):
            m = _imread(os.path.join(ASSETS, name), cv2.IMREAD_GRAYSCALE)
            if m is not None:
                self.click_tpls.append((m > 127).astype(np.float32))
        self.input = ScaledTemplate(os.path.join(ASSETS, 'lie2_input.png'), REF_H, 'lie2_input')
        self._cache = {}

    @property
    def ok(self) -> bool:
        return bool(self.click_tpls) or self.input.ok

    def _tpl(self, i: int, s: float):
        key = (i, round(s, 3))
        t = self._cache.get(key)
        if t is None:
            t = _prep(self.click_tpls[i], s * WORK)
            self._cache[key] = t
        return t

    def click_score(self, screen: np.ndarray, client_h: float, full: bool = True):
        """클릭 단계 글씨 점수 → (점수, (x, y) 화면 좌표). full=False 면 기준 배율 하나만 (빠름)."""
        if not self.click_tpls or screen is None or screen.size == 0:
            return -1.0, None
        f = _prep(yellow_mask(screen), WORK)
        base = client_h / REF_H
        best = (-1.0, None)
        for i in range(len(self.click_tpls)):
            for k in ((0.9, 1.0, 1.1) if full else (1.0,)):
                t = self._tpl(i, base * k)
                if t.shape[0] > f.shape[0] or t.shape[1] > f.shape[1]:
                    continue
                _, v, _, loc = cv2.minMaxLoc(_ncc(f, t))
                if v > best[0]:
                    best = (float(v), (int(loc[0] / WORK), int(loc[1] / WORK)))
        return best

    def input_score(self, img: np.ndarray, client_h: float):
        v, box, _s = self.input.match(img, client_h)
        return (v if box is not None else -1.0), box
