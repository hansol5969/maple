"""OpenCV 창 도우미 — 한글 글자(맑은 고딕), 화면 맞춤, 미니맵 위에 프로필 표시."""
import os

import cv2
import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None

_FONT_FILES = [r'C:\Windows\Fonts\malgun.ttf', r'C:\Windows\Fonts\gulim.ttc',
               r'C:\Windows\Fonts\batang.ttc']
_fonts = {}

GREEN = (80, 220, 80)
YELLOW = (0, 230, 255)
CYAN = (230, 210, 60)
BLUE = (230, 120, 40)
MAGENTA = (220, 80, 220)
RED = (60, 60, 240)
GRAY = (150, 150, 150)
WHITE = (255, 255, 255)
ORANGE = (0, 150, 255)


def _font(size: int):
    if Image is None:
        return None
    f = _fonts.get(size)
    if f is None:
        for path in _FONT_FILES:
            if os.path.exists(path):
                try:
                    f = ImageFont.truetype(path, size)
                    break
                except Exception:
                    continue
        _fonts[size] = f
    return f


def text_panel(lines, width: int, size: int = 17, color=WHITE, bg=(32, 32, 32), pad: int = 8):
    """여러 줄 한글 텍스트 패널 (BGR). lines 항목은 str 또는 (str, BGR색)."""
    items = [(l, color) if isinstance(l, str) else (l[0], l[1]) for l in lines]
    line_h = int(size * 1.45)
    h = pad * 2 + line_h * max(1, len(items))
    panel = np.full((h, width, 3), bg, np.uint8)
    f = _font(size)
    if f is None:
        for i, (s, c) in enumerate(items):
            cv2.putText(panel, s.encode('ascii', 'replace').decode(), (pad, pad + (i + 1) * line_h - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, size / 30.0, c, 1, cv2.LINE_AA)
        return panel
    img = Image.fromarray(cv2.cvtColor(panel, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(img)
    for i, (s, c) in enumerate(items):
        d.text((pad, pad + i * line_h), s, font=f, fill=(c[2], c[1], c[0]))
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def fit(img, max_w: int, max_h: int):
    """(축소된 이미지, 배율) — 화면보다 크면 줄임."""
    h, w = img.shape[:2]
    s = min(max_w / w, max_h / h, 1.0)
    if s < 1.0:
        img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    return img, s


def stack(parts, width: int):
    """세로로 이어 붙이기 (폭 맞춤)."""
    out = []
    for p in parts:
        if p is None:
            continue
        if p.shape[1] != width:
            nh = max(1, int(p.shape[0] * width / p.shape[1]))
            p = cv2.resize(p, (width, nh), interpolation=cv2.INTER_AREA if p.shape[1] > width else cv2.INTER_NEAREST)
        out.append(p)
    return np.vstack(out)


def window_closed(name: str) -> bool:
    try:
        return cv2.getWindowProperty(name, cv2.WND_PROP_VISIBLE) < 1
    except cv2.error:
        return True


def open_window(name: str, topmost: bool = True) -> None:
    cv2.namedWindow(name, cv2.WINDOW_AUTOSIZE)
    try:
        cv2.moveWindow(name, 20, 20)
    except cv2.error:
        pass
    if topmost:
        try:
            cv2.setWindowProperty(name, cv2.WND_PROP_TOPMOST, 1)
        except cv2.error:
            pass


def close_all() -> None:
    for _ in range(4):
        cv2.destroyAllWindows()
        cv2.waitKey(1)


def minimap_view(mm_img, k: float, route=None, pos=None, width: int = 640, no_up=None):
    """미니맵 확대 + 순회 경로 표시.
    k: 미니맵 픽셀/맵 단위, route: core.route.Route, pos: 내 위치(맵 단위),
    no_up: 위 키 금지 구역 [{'x','y','r'}] (맵 단위)."""
    up = max(1.0, width / max(1, mm_img.shape[1]))
    vis = cv2.resize(mm_img, (int(mm_img.shape[1] * up), int(mm_img.shape[0] * up)),
                     interpolation=cv2.INTER_NEAREST)
    f = k * up
    W = vis.shape[1]

    def P(x, y):
        return int(round(x * f)), int(round(y * f))

    if route is not None and len(route):
        full = W / f
        for i, fy in enumerate(route.floors):            # 층 판정 띠
            cv2.line(vis, P(0, fy - route.floor_tol), P(full, fy - route.floor_tol), GRAY, 1)
            cv2.line(vis, P(0, fy + route.floor_tol), P(full, fy + route.floor_tol), GRAY, 1)
            cv2.putText(vis, f'{len(route.floors) - i}F', (4, P(0, fy)[1] - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, GRAY, 1, cv2.LINE_AA)
        n = len(route)
        for i, p in enumerate(route.points):              # 이동 구간 + 층 이동 화살표
            j = (i + 1) % n
            q = route.points[j]
            fy_next = route.floors[route.pfloor[j]]
            start = (p['x'], p['y'])
            if p['action'] == 'portal' and p.get('land_x') is not None:
                land = (p['land_x'], p['land_y'])
                cv2.arrowedLine(vis, P(p['x'], p['y'] - 5), P(land[0], land[1] - 5), ORANGE, 2,
                                cv2.LINE_AA, tipLength=0.08)
                cv2.drawMarker(vis, P(*land), ORANGE, cv2.MARKER_DIAMOND, 12, 2)
                start = land
            elif p['action'] in ('up', 'down') and n > 1:
                color = MAGENTA if p['action'] == 'up' else CYAN
                cv2.arrowedLine(vis, P(p['x'], p['y']), P(p['x'], fy_next), color, 3, cv2.LINE_AA,
                                tipLength=0.25)
                start = (p['x'], fy_next)
            if n > 1 and abs(q['x'] - start[0]) > 1:
                cv2.arrowedLine(vis, P(*start), P(q['x'], fy_next), GREEN, 2, cv2.LINE_AA,
                                tipLength=min(0.3, 18.0 / max(1.0, abs(q['x'] - start[0]) * f)))
        base = [i for i, p in enumerate(route.points) if not p.get('every')]
        if 1 < len(base) < n:                             # 가끔 들르는 구간을 건너뛰는 평소 이동
            for a, b in zip(base, base[1:] + base[:1]):
                if b == (a + 1) % n:
                    continue
                p, q = route.points[a], route.points[b]
                fy_next = route.floors[route.pfloor[b]]
                sx = p['land_x'] if p['action'] == 'portal' and p.get('land_x') is not None else p['x']
                if abs(q['x'] - sx) > 1:
                    cv2.arrowedLine(vis, P(sx, fy_next + 3), P(q['x'], fy_next + 3), GREEN, 2, cv2.LINE_AA,
                                    tipLength=min(0.3, 18.0 / max(1.0, abs(q['x'] - sx) * f)))
        for i, p in enumerate(route.points):              # 지점 번호
            c = P(p['x'], p['y'])
            tag = {'up': 'U', 'down': 'D', 'turn': 'T', 'portal': 'P'}.get(p['action'], '?')
            ev = p.get('every')
            col = ORANGE if ev else WHITE
            cv2.circle(vis, c, 7, col, 2, cv2.LINE_AA)
            cv2.putText(vis, f'{i + 1}{tag}' + (f'/{ev}' if ev else ''), (c[0] + 8, c[1] - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2, cv2.LINE_AA)
    for z in no_up or []:                                # 위 키 금지 구역 (맵 포탈)
        x0, y0 = P(z['x'] - z['r'], z['y'] - 8)
        x1, y1 = P(z['x'] + z['r'], z['y'] + 8)
        cv2.rectangle(vis, (x0, y0), (x1, y1), RED, 2)
        cv2.line(vis, (x0, y0), (x1, y1), RED, 1)
        cv2.line(vis, (x0, y1), (x1, y0), RED, 1)
        cv2.putText(vis, 'NO UP', (x0, y0 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, RED, 1, cv2.LINE_AA)
    if pos is not None:
        c = P(*pos)
        cv2.circle(vis, c, 9, YELLOW, 2, cv2.LINE_AA)
        cv2.line(vis, (c[0] - 14, c[1]), (c[0] + 14, c[1]), YELLOW, 1)
        cv2.line(vis, (c[0], c[1] - 14), (c[0], c[1] + 14), YELLOW, 1)
    return vis


LEGEND = [('흰 원=경로 지점 (U 위+텔포 / D 아래 점프 / P 포탈 / T 방향 전환)   주황 원 /5=5바퀴마다만   초록=공격하며 이동', GRAY),
          ('분홍/하늘=위/아래 층 이동   주황=포탈 → 도착(◇)   빨간 X 상자=위 키 금지(맵 포탈)   노란 원=내 캐릭', GRAY)]
