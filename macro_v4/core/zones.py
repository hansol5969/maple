"""v4 맵 구성 — setup_map.py 로 찍은 지점을 '사냥 구역 / 로프 / 내려가는 자리' 로 해석.

  F8 (turn)  사냥 구역 끝 — 높이(Y)가 비슷한 것끼리 한 구역 (찍는 순서 상관없음, 구역마다 양 끝 두 번).
             예) 1층 왼쪽 함정 앞 안전한 끝 F8 → 1층 오른쪽 함정 앞 안전한 끝 F8
                 → 2층 큰 발판 왼쪽 끝 F8 → 2층 큰 발판 오른쪽 끝 F8
  F5 (up)    로프 — 아래 구역에서 로프 바로 밑에 서서. 위 키로 매달려 윗 구역으로 올라감.
  F6 (down)  (지금은 안 씀) 위 구역 어디서든 내려감 — 1층 안전 범위 위가 아닐 때만 안쪽으로 옮긴 뒤 ↓+점프.
  F4         위 키 금지 자리 (맵 포탈) — 미니맵 포탈 아이콘(빨강·파랑 동심원)은 자동.

구역 판정
  - 제일 아래 구역(1층) — 위 구역과의 중간보다 아래면 전부 1층 (1층이 계단처럼 높낮이가 달라도 됨).
    X 가 안전 범위(찍은 두 끝) 밖이면 '위험' — 함정 쪽이라 바로 안쪽으로 돌아옴.
  - 위 구역 — 찍은 높이 ±ZONE_DY, 찍은 X 범위 ±EDGE_PAD 안.
  - 그 밖 = 로프 위·공중·다른 작은 발판 (구역 아님).
"""
from dataclasses import dataclass, field

ZONE_DY = 7.0       # 높이 비교 여유 (맵 단위) — 로프·구역 해석용
UP_DY_ABOVE = 10.0  # 위 구역: 발판 높이보다 이만큼 위(점프 중)까지는 그 구역
UP_DY_BELOW = 3.0   #          발판 높이보다 이만큼 넘게 아래면 그 구역 아님 (로프 꼭대기에 매달린 상태 등)
EDGE_PAD = 8.0      # 위 구역 X 판정 여유 — 끝에서 조금 밀려도 그 구역으로 봄
GROUP_GAP = 16.0    # F8 끼리 높이가 이만큼 넘게 다르면 다른 구역 (1층 계단 높낮이 ≈11 은 같은 구역)
ROPE_X_PAD = 30.0   # 로프가 위 구역 X 범위에서 이만큼 벗어나도 그 구역으로 올라가는 로프로 봄


@dataclass
class Zone:
    idx: int
    x0: float
    x1: float
    y: float                 # 찍은 두 지점 높이 평균
    ys: tuple = ()
    bottom: bool = False
    name: str = ''

    @property
    def mid(self) -> float:
        return (self.x0 + self.x1) / 2.0

    def inside(self, x: float, margin: float = 0.0) -> bool:
        return self.x0 + margin <= x <= self.x1 - margin

    def clamp(self, x: float, margin: float = 0.0) -> float:
        return max(self.x0 + margin, min(self.x1 - margin, x))


@dataclass
class Rope:
    x: float
    y: float                 # 로프 밑(아래 구역) 높이
    lower: int               # 아래 구역 번호
    upper: int               # 위 구역 번호


@dataclass
class Zones:
    zones: list = field(default_factory=list)       # 위에서 아래 순서 (y 작은 것 먼저)
    ropes: list = field(default_factory=list)
    drops: list = field(default_factory=list)       # 내려가는 자리 X 목록 (선택)
    warnings: list = field(default_factory=list)

    @classmethod
    def from_points(cls, points: list) -> 'Zones':
        z = cls()
        turns = sorted((p for p in points if p.get('action') == 'turn'), key=lambda p: p['y'])
        groups = []
        for p in turns:                      # 높이가 비슷한 것끼리 묶음
            if groups and p['y'] - groups[-1][-1]['y'] <= GROUP_GAP:
                groups[-1].append(p)
            else:
                groups.append([p])
        raw = []
        for g in groups:
            if len(g) < 2:
                z.warnings.append(f'구역 끝(F8) X={g[0]["x"]:.0f} Y={g[0]["y"]:.0f} — 같은 높이에 짝이 없어 무시 (양 끝 두 번)')
                continue
            xs = [p['x'] for p in g]
            ys = tuple(p['y'] for p in g)
            raw.append((min(xs), max(xs), sum(ys) / len(ys), ys))
        for i, (x0, x1, y, ys) in enumerate(raw):
            z.zones.append(Zone(idx=i, x0=x0, x1=x1, y=y, ys=ys))
        if z.zones:
            z.zones[-1].bottom = True
        n = len(z.zones)
        for zn in z.zones:
            zn.name = '1층' if zn.bottom else (f'{n - zn.idx}층' if n <= 4 else f'구역{zn.idx + 1}')
        for p in points:
            if p.get('action') == 'up':
                lo = z.classify(p['x'], p['y'])
                if lo is None:
                    # 로프에 매달린 채 찍었거나 높이 판정이 애매 → 그 아래 제일 가까운 구역
                    below = [zn for zn in z.zones if zn.y > p['y'] - ZONE_DY]
                    lo = min(below, key=lambda zn: zn.y - p['y']) if below else None
                up = z._zone_above(p['x'], p['y'] if lo is None else min(p['y'], lo.y), exclude=lo)
                if lo is None or up is None or up is lo:
                    z.warnings.append(f'로프(F5) X={p["x"]:.0f} Y={p["y"]:.0f} — '
                                      + ('아래 구역을 못 찾음' if lo is None else
                                         f'위 구역을 못 찾음 (위 구역: ' + ', '.join(f'{zn.name} X={zn.x0:.0f}~{zn.x1:.0f}' for zn in z.zones if not zn.bottom) + ')'))
                    continue
                z.ropes.append(Rope(x=p['x'], y=lo.y if lo.bottom else p['y'], lower=lo.idx, upper=up.idx))
            elif p.get('action') == 'down':
                z.drops.append(p['x'])
        if n == 0:
            z.warnings.append('사냥 구역이 없어요 — 구역 양 끝에서 F8 두 번씩')
        elif n >= 2 and not z.ropes:
            z.warnings.append('로프(F5)가 없어서 위 구역으로 못 올라가요 — 1층에서만 사냥')
        return z

    def _zone_above(self, x: float, y: float, exclude=None):
        """로프 위쪽 구역 — 바로 위(가장 낮은) 구역 중 X 범위 안, 없으면 X 범위에서 ROPE_X_PAD 안쪽으로 가장 가까운 것.
        exclude = 로프 밑 구역 (1층은 계단처럼 높낮이가 달라서 로프 밑이 1층 평균보다 낮을 수 있음 → 1층 자신은 빼야 함)."""
        cand = [zn for zn in self.zones if zn is not exclude and not zn.bottom and zn.y < y - ZONE_DY]
        inside = [zn for zn in cand if zn.x0 - EDGE_PAD <= x <= zn.x1 + EDGE_PAD]
        if inside:
            return max(inside, key=lambda zn: zn.y)
        near = [(max(zn.x0 - x, x - zn.x1, 0.0), zn) for zn in cand]
        near = [t for t in near if t[0] <= ROPE_X_PAD]
        return min(near, key=lambda t: (t[0], -t[1].y))[1] if near else None

    @property
    def bottom(self):
        return self.zones[-1] if self.zones else None

    def split_y(self) -> float:
        """이보다 아래(큰 Y)면 1층."""
        b = self.bottom
        if b is None:
            return 1e9
        above = [zn for zn in self.zones if not zn.bottom]
        top1 = min(b.ys or (b.y,))                     # 1층에서 제일 높은 곳 (찍은 끝 중)
        if not above:
            return top1 - 20.0
        # 1층 제일 높은 곳보다 조금 위까지만 1층 — 그 위(로프 중간 등)는 구역 아님으로 봐서 로프면 끝까지 오름
        return max(max(zn.y for zn in above) + ZONE_DY + 2.0, top1 - 10.0)

    def classify(self, x: float, y: float):
        """(x, y) 가 어느 구역인지 — 아니면 None (로프·공중·다른 발판)."""
        for zn in self.zones:
            if zn.bottom:
                continue
            if zn.y - UP_DY_ABOVE <= y <= zn.y + UP_DY_BELOW and zn.x0 - EDGE_PAD <= x <= zn.x1 + EDGE_PAD:
                return zn
        b = self.bottom
        if b is not None and y >= self.split_y():
            return b
        return None

    def ropes_from(self, zone_idx: int) -> list:
        return [r for r in self.ropes if r.lower == zone_idx]

    def describe(self) -> list:
        out = []
        for zn in self.zones:
            out.append(f'{zn.name} 사냥 구역 X={zn.x0:.0f}~{zn.x1:.0f}  Y≈{zn.y:.0f}'
                       + ('  (이 밖은 함정 — 안 감)' if zn.bottom else ''))
        for r in self.ropes:
            out.append(f'로프 X={r.x:.0f} ({self.zones[r.lower].name} → {self.zones[r.upper].name})')
        if self.drops:
            out.append('내려가는 자리 X=' + ', '.join(f'{x:.0f}' for x in self.drops))
        return out
