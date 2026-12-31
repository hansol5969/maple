"""몹 찾기 — 몹의 특징 색 덩어리(쿨리 좀비 = 연두색 얼굴)로 화면에서 위치를 찾음.

맞은 몹만 HP 바·이름이 뜨므로, 안 맞은 몹까지 찾으려면 몹 몸 색으로 찾아야 함.
그림 매칭보다 빠르고 몹이 왼쪽/오른쪽을 봐도, 걷는 동작이 바뀌어도 상관없음.

값은 맵 프로필 tuning.mob 에서 맵마다 바꿀 수 있음 (몹이 다르면 색·크기가 다름):
  hsv_lo / hsv_hi   특징 색 범위 (OpenCV HSV — H 0~179)
  blob_h            그 색 덩어리 높이 (클라이언트 높이 1440 기준 px)
  aspect_min        덩어리 높이/너비 최소 (가로로 넓은 배경·아이콘 거르기)
  blob_w / blob_area   몹 하나의 덩어리 너비 / 넓이 (겹친 몹 마릿수 어림용 — 최대 8)
  feet_dy           덩어리 위쪽 → 몹 발끝까지 (1440 기준 px) — 같은 층 판단용
  top_lo / top_hi / top_min   덩어리 바로 위에 이 색이 이 비율 이상 있어야 몹 (좀비 머리카락 — 힐 이펙트 거르기)
기본값 = 엘나스 죽은나무의 숲 IV 쿨리 좀비 (2560x1440 캡처에서 측정: 얼굴 덩어리 ≈28x40~75, 발끝까지 +133)
"""
import cv2
import numpy as np

REF_H = 1440.0
WORK = 0.5          # 검사할 때 줄이는 배율 (속도)

DEFAULT_MOB = {
    'name': '쿨리 좀비 (연두색 얼굴)',
    'hsv_lo': [30, 40, 140],
    'hsv_hi': [50, 140, 255],
    'blob_h': 41.0,
    'aspect_min': 0.9,
    'blob_w': 30.0,
    'blob_area': 550.0,
    'min_area': 120.0,
    'feet_dy': 133.0,
    # 얼굴 바로 위 확인 색 (쿨리 좀비 = 올리브색 머리카락) — 힐 이펙트의 연두빛 줄기를 몹으로 잘못 보는 것 거르기
    # (실측: 좀비 얼굴 위 머리카락 비율 0.08~0.70, 힐 줄기 0.00). top_min=0 이면 확인 안 함.
    'top_lo': [12, 80, 50],
    'top_hi': [34, 255, 215],
    'top_min': 0.05,
}


class MobDetector:
    def __init__(self, cfg: dict = None):
        self.cfg = {**DEFAULT_MOB, **(cfg or {})}
        self.lo = np.array(self.cfg['hsv_lo'], np.uint8)
        self.hi = np.array(self.cfg['hsv_hi'], np.uint8)
        self.top_lo = np.array(self.cfg['top_lo'], np.uint8)
        self.top_hi = np.array(self.cfg['top_hi'], np.uint8)
        self.rejected = 0          # 마지막 검사에서 '위 색' 확인으로 뺀 덩어리 수 (힐 이펙트 등)
        self.last = []

    def detect(self, img, exclude=()) -> list:
        """[(x, 발끝 y, 마릿수), ...] 클라이언트 px. exclude = 무시할 사각형 [(x1, y1, x2, y2), ...] (미니맵 등).
        붙어 있는 몹 둘이 한 덩어리가 되면 덩어리 너비로 마릿수를 어림 (최대 3)."""
        h, w = img.shape[:2]
        s = h / REF_H
        small = cv2.resize(img, None, fx=WORK, fy=WORK, interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        m = cv2.inRange(hsv, self.lo, self.hi)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
        top_mask = cv2.inRange(hsv, self.top_lo, self.top_hi) if self.cfg.get('top_min', 0) > 0 else None
        # 눈·이빨 때문에 얼굴이 위아래로 끊김 → 세로로 길게 이어 붙임
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 9)))
        n, _lab, st, _ce = cv2.connectedComponentsWithStats(m, connectivity=8)
        bh_ref = self.cfg['blob_h'] * s
        cand = []
        self.rejected = 0
        for i in range(1, n):
            bx, by, bw, bhh, area = st[i]
            fw, fh, fa = bw / WORK, bhh / WORK, area / (WORK * WORK)
            if not (0.8 * bh_ref <= fh <= 2.4 * bh_ref):
                continue
            if fh / max(1.0, fw) < self.cfg['aspect_min'] or fa < self.cfg['min_area'] * s * s:
                continue
            x = (bx + bw / 2.0) / WORK
            top = by / WORK
            if top > h * 0.885 or x < w * 0.045:          # 아래 UI 줄 / 왼쪽 이벤트 아이콘 줄
                continue
            if any(r[0] <= x <= r[2] and r[1] <= top <= r[3] for r in exclude):
                continue
            if top_mask is not None:
                y0 = max(0, by - int(bhh * 0.8))
                x0, x1 = max(0, bx - int(bw * 0.3)), bx + int(bw * 1.3)
                above = top_mask[y0:by + 2, x0:x1]
                if above.size == 0 or (above > 0).mean() < self.cfg['top_min']:
                    self.rejected += 1                 # 얼굴 위에 머리카락 색이 없음 → 힐 이펙트 줄기 등
                    continue
            # 겹겹이 쌓인 몹(끝 벽 등)은 한 덩어리 — 너비와 넓이로 마릿수 어림 (최대 8)
            by_w = fw / (self.cfg['blob_w'] * s)
            by_a = fa / (self.cfg['blob_area'] * s * s)
            cnt = int(max(1, min(8, round(max(by_w, by_a)))))
            cand.append((float(x), float(top), cnt))
        # 같은 몹의 손·팔 덩어리 겹침 제거 (가까우면 위쪽 = 얼굴만)
        cand.sort(key=lambda c: c[1])
        out = []
        for x, top, cnt in cand:
            if any(abs(x - o[0]) < 0.7 * bh_ref and abs(top - o[3]) < 1.5 * bh_ref for o in out):
                continue
            out.append((x, top + self.cfg['feet_dy'] * s, cnt, top))
        self.last = [(o[0], o[1], o[2]) for o in out]
        return self.last


def best_cluster(mobs: list, cx: float, radius: float):
    """같은 층 몹들 중 힐(주변 광역) 한 번에 가장 많이 맞는 자리 → (x, 마릿수). 같은 수면 가까운 쪽.
    mobs = [(x, y, 마릿수), ...], cx = 지금 내 화면 X."""
    if not mobs:
        return None, 0
    pts = sorted((m[0], m[2] if len(m) > 2 else 1) for m in mobs)
    best = (None, 0, -1e9)
    for i, (a, _c) in enumerate(pts):
        # a 를 왼쪽 끝으로 하는 폭 2r 안의 몹들 → 그 가운데에 서면 다 맞음
        grp = [p for p in pts[i:] if p[0] - a <= 2 * radius]
        n = sum(c for _x, c in grp)
        center = (grp[0][0] + grp[-1][0]) / 2.0
        score = n - abs(center - cx) * 1e-4
        if score > best[2]:
            best = (center, n, score)
    return best[0], best[1]


def hp_bars(img, exclude=()) -> list:
    """맞은 몹 머리 위 HP 바 → [(바 가운데 x, 바 y), ...] 클라이언트 px.
    흰 테두리 + 검은 바탕 + 아주 진한 초록(H≈60, 채도·밝기 최대) 막대. 초록 막대 위아래에 흰 테두리가 있어야 함
    (힐 이펙트 초록 반짝이는 테두리가 없어서 걸러짐). 포탈 이펙트 위에 그려져서 몹이 가려져도 보임."""
    h, w = img.shape[:2]
    s = h / REF_H
    hsv = cv2.cvtColor(img[:int(h * 0.885)], cv2.COLOR_BGR2HSV)
    g = cv2.inRange(hsv, (52, 200, 200), (68, 255, 255))
    white = (hsv[..., 1] < 50) & (hsv[..., 2] > 190)
    n, _l, st, _c = cv2.connectedComponentsWithStats(g, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, _a = st[i]
        if not (2 * s <= bh <= 12 * s) or bw < 3 * s or bw > 120 * s or bw < bh * 0.8:
            continue
        span = max(bw, int(20 * s))
        top = white[max(0, y - int(7 * s)):max(0, y - int(2 * s)), x:x + span]
        bot = white[y + bh + int(2 * s):y + bh + int(8 * s), x:x + span]
        if top.size == 0 or bot.size == 0 or top.mean(axis=1).max() < 0.8 or bot.mean(axis=1).max() < 0.8:
            continue
        cx = x + 45.0 * s                                    # 바 전체 폭 ≈90 (채워진 길이는 HP 따라 다름)
        if any(r[0] <= cx <= r[2] and r[1] <= y <= r[3] for r in exclude):
            continue
        out.append((float(cx), float(y)))
    return out
