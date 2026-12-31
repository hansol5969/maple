"""미니맵 — 기준 이미지로 위치 자동 찾기 + 내 캐릭(노란 점) 좌표.

[맵 단위]
  프로필에 저장되는 모든 미니맵 좌표는 '게임 화면 높이 1080 기준 미니맵 픽셀' 입니다.
  같은 지점이면 해상도/창 크기/미니맵 배율이 달라도 같은 숫자가 나오도록 환산하므로
  한 번 기록한 맵 프로필을 어떤 해상도에서도 그대로 씁니다.

  k (px_per_unit) = 현재 미니맵 픽셀 / 맵 단위
                  = (기준 이미지 대비 현재 배율) × (기준 캡처 당시 화면 높이 / 1080)

[반투명 미니맵]
  서버/스킨에 따라 미니맵 배경이 반투명이라 뒤의 게임 화면이 비칩니다(캐릭이 움직이면 바뀜).
  셋업 중 여러 장을 모아 '안 변하는 픽셀' 마스크를 만들고, 그 픽셀로만 매칭합니다.
"""
from dataclasses import dataclass

import cv2
import numpy as np

UNIT_CLIENT_H = 1080.0

DEFAULT_DOT = {
    'hue': 28,        # 내 캐릭 점 색조 (OpenCV HSV, 노랑 25~30 / 파티 주황 ≈ 18 / 타 유저 빨강 ≈ 0)
    'hue_tol': 6,
    's_min': 150,
    'v_min': 170,
    'area': None,     # 맵 단위² 점 넓이 (셋업 때 측정) — 없으면 넓게 허용
    'fill_min': 0.45, # 점 넓이 / 외곽 사각형 넓이 — 셋업 때 내 점 모양을 재서 맞춤
                      # (메이플어스 원형 점 ≈ 0.72, 메이플 플래닛 빛나는 별 ≈ 0.55, 나뭇잎 등 ≈ 0.3)
    'ignore': [],     # 점처럼 보이지만 안 움직이는 아이콘 위치 (맵 단위) — 셋업이 자동 기록
}


@dataclass
class LocateResult:
    rect: tuple      # 클라이언트 좌표 (x1, y1, x2, y2) 또는 None
    scale: float     # 기준 이미지 대비 배율
    score: float     # 일치도 (TM_CCOEFF_NORMED, 마스크 적용)

    def ok(self, min_score: float) -> bool:
        return self.rect is not None and self.score >= min_score


def _resize(img, w, h, nearest=False):
    if nearest:
        return cv2.resize(img, (int(w), int(h)), interpolation=cv2.INTER_NEAREST)
    return cv2.resize(img, (int(w), int(h)),
                      interpolation=cv2.INTER_AREA if w < img.shape[1] else cv2.INTER_LINEAR)


def _ncc(img, tpl, mask=None):
    """TM_CCOEFF_NORMED (마스크 선택) → (최고 점수, 위치). 마스크 사용 시 nan/inf 방어."""
    if mask is not None and mask.min() < 255:
        r = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED, mask=mask)
        r = np.nan_to_num(r, nan=-1.0, posinf=-1.0, neginf=-1.0)
        np.clip(r, -1.0, 1.0, out=r)
    else:
        r = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    _, v, _, loc = cv2.minMaxLoc(r)
    return float(v), loc


def locate(screen: np.ndarray, ref: np.ndarray, expected: float = None,
           broad: bool = False, mask: np.ndarray = None) -> LocateResult:
    """screen(클라이언트 전체 BGR) 에서 ref(기준 미니맵) 찾기 — 배율 탐색 후 정밀 보정.
    mask: ref 크기의 0/255 (255 = 안 변하는 픽셀만 비교)."""
    H, W = screen.shape[:2]
    rh, rw = ref.shape[:2]
    if expected and not broad:
        scales = [expected * f for f in np.linspace(0.80, 1.25, 19)]
    else:
        scales = list(np.geomspace(0.25, 3.0, 44))

    # 1) 축소 흑백 이미지에서 배율·위치 후보
    d = min(1.0, 640.0 / max(W, H))
    small = cv2.resize(cv2.cvtColor(screen, cv2.COLOR_BGR2GRAY),
                       (max(1, int(round(W * d))), max(1, int(round(H * d)))),
                       interpolation=cv2.INTER_AREA)
    rg = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    coarse = []
    for s in scales:
        tw, th = int(round(rw * s * d)), int(round(rh * s * d))
        if tw < 10 or th < 8 or tw > small.shape[1] or th > small.shape[0]:
            continue
        t = cv2.resize(rg, (tw, th), interpolation=cv2.INTER_AREA)
        m = None
        if mask is not None:
            m = (cv2.resize(mask, (tw, th), interpolation=cv2.INTER_AREA) > 200).astype(np.uint8) * 255
            if m.mean() < 255 * 0.15:
                continue
        if float(t.std()) < 1.0:
            continue
        v, loc = _ncc(small, t, m)
        coarse.append((v, float(s), loc[0] / d, loc[1] / d))
    if not coarse:
        return LocateResult(None, 0.0, -1.0)
    coarse.sort(key=lambda c: -c[0])

    # 2) 상위 후보를 원본 해상도 컬러로 정밀 매칭 (배율 0.5% 단위)
    best = LocateResult(None, coarse[0][1], -1.0)
    tried = []
    margin = int(4 / d) + 6
    for _v, s, cx, cy in coarse[:6]:
        if any(abs(cx - px) < 12 and abs(cy - py) < 12 and abs(s - ps) / ps < 0.03
               for ps, px, py in tried):
            continue
        tried.append((s, cx, cy))
        if len(tried) > 3:
            break
        for f in np.linspace(0.97, 1.03, 13):
            s2 = s * float(f)
            tw, th = int(round(rw * s2)), int(round(rh * s2))
            if tw < 16 or th < 12 or tw > W or th > H:
                continue
            x0, y0 = max(0, int(cx) - margin), max(0, int(cy) - margin)
            x1, y1 = min(W, int(cx) + tw + margin), min(H, int(cy) + th + margin)
            roi = screen[y0:y1, x0:x1]
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            m = None if mask is None else _resize(mask, tw, th, nearest=True)
            v2, l2 = _ncc(roi, _resize(ref, tw, th), m)
            if v2 > best.score:
                x, y = x0 + l2[0], y0 + l2[1]
                best = LocateResult((x, y, x + tw, y + th), (tw / rw + th / rh) / 2.0, v2)
    return best


def match_at(screen_roi: np.ndarray, ref: np.ndarray, size: tuple, mask: np.ndarray = None):
    """정해진 크기로 ref 를 맞춰 roi 안에서 찾기 → (점수, (dx, dy))."""
    tw, th = size
    if screen_roi.shape[0] < th or screen_roi.shape[1] < tw:
        return -1.0, (0, 0)
    m = None if mask is None else _resize(mask, tw, th, nearest=True)
    v, loc = _ncc(screen_roi, _resize(ref, tw, th), m)
    return v, (int(loc[0]), int(loc[1]))


class DotDetector:
    """미니맵 이미지에서 내 캐릭 점 찾기.
    색조 게이트 → 넓이 → 모양(꽉 찬 원) → 직전 위치 연속성 → (처음/놓쳤을 때) 고정 아이콘 제외."""

    def __init__(self, dot: dict, k: float, near_units: float = 40.0):
        dot = {**DEFAULT_DOT, **(dot or {})}
        self.hue = int(dot['hue'])
        self.hue_tol = int(dot['hue_tol'])
        self.s_min = int(dot['s_min'])
        self.v_min = int(dot['v_min'])
        self.fill_min = float(dot.get('fill_min') or 0.0)
        k2 = k * k
        self.area_ref = float(dot['area']) * k2 if dot.get('area') else None
        if self.area_ref:
            self.amin = max(2.0, self.area_ref * 0.35)
            self.amax = self.area_ref * 2.2 + 6.0
        else:
            self.amin = max(2.0, 3.0 * k2)
            self.amax = max(30.0, 200.0 * k2)
        self.near = max(6.0, near_units * k)
        self.ignore = [(float(x) * k, float(y) * k) for x, y in (dot.get('ignore') or [])]
        self.ignore_r2 = max(9.0, (4.0 * k) ** 2)
        self.last = None  # 직전 위치 (미니맵 픽셀)

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        h = hsv[..., 0].astype(np.int16)
        dh = np.abs(h - self.hue)
        dh = np.minimum(dh, 180 - dh)
        m = (dh <= self.hue_tol) & (hsv[..., 1] >= self.s_min) & (hsv[..., 2] >= self.v_min)
        return m.astype(np.uint8) * 255

    def blobs(self, bgr: np.ndarray, any_size: bool = False) -> list:
        """[(넓이, cx, cy, 모양OK, 채움비율), ...] 미니맵 픽셀 좌표."""
        n, _lab, st, cents = cv2.connectedComponentsWithStats(self.mask(bgr), connectivity=8)
        out = []
        for i in range(1, n):
            a = float(st[i, cv2.CC_STAT_AREA])
            if not (any_size or self.amin <= a <= self.amax):
                continue
            w, h = int(st[i, cv2.CC_STAT_WIDTH]), int(st[i, cv2.CC_STAT_HEIGHT])
            fill = a / float(max(1, w * h))
            aspect = w / float(max(1, h))
            shape_ok = fill >= self.fill_min and 0.6 <= aspect <= 1.65
            out.append((a, float(cents[i][0]), float(cents[i][1]), shape_ok, fill))
        return out

    def _ignored(self, b) -> bool:
        return any((b[1] - x) ** 2 + (b[2] - y) ** 2 <= self.ignore_r2 for x, y in self.ignore)

    def _rank(self, b):
        if self.area_ref:
            return abs(np.log(b[0] / self.area_ref))
        return -b[0]

    def find(self, bgr: np.ndarray):
        """본인 점 (cx, cy) 미니맵 픽셀 또는 None."""
        cand = self.blobs(bgr)
        if not cand:
            return None
        good = [b for b in cand if b[3]]
        pick = None
        if self.last is not None:
            lx, ly = self.last
            r2 = self.near * self.near
            dist = lambda b: (b[1] - lx) ** 2 + (b[2] - ly) ** 2
            near_good = [b for b in good if dist(b) <= r2]
            if near_good:
                pick = min(near_good, key=lambda b: (self._ignored(b), self._rank(b), dist(b)))
            else:
                # 다른 점과 겹쳐 모양이 깨진 경우 — 가까운 것이면 모양 무시하고 인정
                near_any = [b for b in cand if dist(b) <= r2 * 0.25]
                if near_any:
                    pick = min(near_any, key=dist)
        if pick is None:
            pool = [b for b in good if not self._ignored(b)]
            if not pool:
                return None
            pick = min(pool, key=self._rank)
        self.last = (pick[1], pick[2])
        return pick[1], pick[2]


class Minimap:
    """현재 화면의 미니맵 위치 + 좌표 환산."""

    def __init__(self, rect: tuple, k: float, dot: dict, near_units: float = 40.0):
        self.rect = tuple(int(v) for v in rect)
        self.k = float(k)
        self.det = DotDetector(dot, self.k, near_units)

    @property
    def w(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def h(self) -> int:
        return self.rect[3] - self.rect[1]

    def grab(self, cap) -> np.ndarray:
        x1, y1, _, _ = self.rect
        return cap.grab(x1, y1, self.w, self.h)

    def find_units(self, img: np.ndarray):
        p = self.det.find(img)
        if p is None:
            return None
        return p[0] / self.k, p[1] / self.k

    def read(self, cap):
        """내 캐릭 위치 (맵 단위 x, y) 또는 None."""
        return self.find_units(self.grab(cap))

    def to_px(self, ux: float, uy: float) -> tuple:
        return ux * self.k, uy * self.k


# ============================================================
# 셋업용
# ============================================================
def calibrate_dot(mm_img: np.ndarray, x: int, y: int, base: dict = None):
    """클릭한 자리의 점(blob) 픽셀로 색 기준 만들기. 점이 아니면 None."""
    hsv = cv2.cvtColor(mm_img, cv2.COLOR_BGR2HSV)
    H, W = hsv.shape[:2]
    r = 5
    x0, x1, y0, y1 = max(0, x - r), min(W, x + r + 1), max(0, y - r), min(H, y + r + 1)
    patch = hsv[y0:y1, x0:x1].reshape(-1, 3).astype(int)
    if patch.size == 0:
        return None
    seed = patch[int(np.argmax(patch[:, 1] + patch[:, 2]))]
    if seed[1] < 80 or seed[2] < 120:
        return None
    # 시드 색 주변으로 느슨하게 잡은 덩어리 중 클릭 위치에 있는 것
    h = hsv[..., 0].astype(int)
    dh = np.minimum(abs(h - seed[0]), 180 - abs(h - seed[0]))
    loose = ((dh <= 8) & (hsv[..., 1] >= 80) & (hsv[..., 2] >= 120)).astype(np.uint8) * 255
    n, lab, _st, _c = cv2.connectedComponentsWithStats(loose, connectivity=8)
    ids = set(int(v) for v in lab[y0:y1, x0:x1].ravel() if v > 0)
    if not ids:
        return None
    best = max(ids, key=lambda i: int((lab == i).sum()))
    px = hsv[lab == best].astype(int)
    hue = int(np.median(px[:, 0]))
    s50, v50 = float(np.median(px[:, 1])), float(np.median(px[:, 2]))
    dot = {**DEFAULT_DOT, **(base or {})}
    dot['hue'] = hue
    dot['hue_tol'] = 6
    # 가장자리(배경과 섞인 픽셀)는 버리고 점 본체만 잡히도록 중앙값 기준
    dot['s_min'] = int(max(120, min(190, s50 * 0.7)))
    dot['v_min'] = int(max(150, min(210, v50 * 0.75)))
    return dot


def remove_dot(ref: np.ndarray, det: DotDetector, near: tuple = None) -> np.ndarray:
    """기준 이미지에서 내 캐릭 점 하나만 지움 (움직이는 것이라 매칭 방해)."""
    p = None
    if near is not None:
        bl = det.blobs(ref, any_size=True)
        if bl:
            b = min(bl, key=lambda b: (b[1] - near[0]) ** 2 + (b[2] - near[1]) ** 2)
            p = (b[1], b[2])
    else:
        det.last = None
        p = det.find(ref)
    if p is None:
        return ref.copy()
    m = np.zeros(ref.shape[:2], np.uint8)
    full = det.mask(ref)
    n, lab, _st, _c = cv2.connectedComponentsWithStats(full, connectivity=8)
    i = lab[int(round(p[1])), int(round(p[0]))]
    if i > 0:
        m[lab == i] = 255
    else:
        cv2.circle(m, (int(p[0]), int(p[1])), 6, 255, -1)
    m = cv2.dilate(m, np.ones((3, 3), np.uint8), iterations=2)
    return cv2.inpaint(ref, m, 3, cv2.INPAINT_TELEA)


def build_static(frames: list, size: tuple, dot_radius: float = 6.0, std_max: float = 14.0,
                 max_frames: int = 60):
    """여러 장의 미니맵 → (중앙값 이미지, 고정 픽셀 마스크, 변한 픽셀 비율).
    frames: [(이미지, 그 장의 내 점 위치(px) 또는 None), ...]
    각 장에서 내 점 자리는 빼고 계산 → 한 자리에 오래 서 있어도 기준 이미지에 점이 안 남음."""
    w, h = size
    if len(frames) > max_frames:
        idx = np.linspace(0, len(frames) - 1, max_frames).round().astype(int)
        frames = [frames[i] for i in idx]
    layers = []
    for img, p in frames:
        sx, sy = w / img.shape[1], h / img.shape[0]
        f = _resize(img, w, h).astype(np.float32)
        if p is not None:
            m = np.zeros((h, w), np.uint8)
            cv2.circle(m, (int(round(p[0] * sx)), int(round(p[1] * sy))), int(round(dot_radius)), 255, -1)
            f[m > 0] = np.nan
        layers.append(f)
    stack = np.stack(layers)
    with np.errstate(all='ignore'):
        med = np.nanmedian(stack, axis=0)
        plain = np.median(np.nan_to_num(stack, nan=0.0), axis=0)
        med = np.where(np.isnan(med), plain, med).astype(np.uint8)   # 항상 점이 있던 곳은 그냥 중앙값
        sd = np.nanstd(stack.mean(axis=3), axis=0)
    sd = np.nan_to_num(sd, nan=0.0)
    static = (sd <= std_max).astype(np.uint8) * 255
    static = cv2.morphologyEx(static, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    changed = 1.0 - float((static > 0).mean())
    return med, static, changed


def static_icons(img: np.ndarray, det: DotDetector) -> list:
    """고정 이미지에서 '내 점처럼 보이는' 아이콘 위치 (미니맵 픽셀) — 처음 찾을 때 제외용."""
    return [(b[1], b[2]) for b in det.blobs(img) if b[3]]


def find_map_portals(img: np.ndarray, k: float) -> list:
    """미니맵 이미지에서 맵 이동 포탈 아이콘(빨강/파랑 동심원) 찾기 → [(x, y, 반지름), ...] 맵 단위.
    기준 이미지(여러 장 중앙값)에 쓰면 움직이는 다른 유저 빨간 점은 지워져 있어 포탈만 남음."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = (((h <= 8) | (h >= 172)) & (s >= 120) & (v >= 120)).astype(np.uint8) * 255
    blue = ((h >= 95) & (h <= 115) & (s >= 120) & (v >= 120)).astype(np.uint8) * 255   # 서버마다 파란 포탈 아이콘
    out = []
    for m in (red, blue):
        n, _lab, st, ce = cv2.connectedComponentsWithStats(m, connectivity=8)
        for i in range(1, n):
            a = float(st[i, cv2.CC_STAT_AREA])
            w, hh = int(st[i, cv2.CC_STAT_WIDTH]), int(st[i, cv2.CC_STAT_HEIGHT])
            if a / (k * k) < 30.0 or not (0.6 <= w / max(1, hh) <= 1.6) or a / max(1, w * hh) < 0.35:
                continue
            out.append((float(ce[i][0]) / k, float(ce[i][1]) / k, max(w, hh) / 2.0 / k))
    return out
