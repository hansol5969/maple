"""순회 경로 — 도는 순서대로 찍은 지점들 + 각 지점에서 할 동작.

예) 또 다른 망각의 길 3 (2층, 시계 방향, 숨은 포탈 안 씀 — 2층 오른쪽 끊긴 발판은 5바퀴마다만 들름)
    #1 1층 왼쪽 끝              action='up'                (위+텔포로 2층 왼쪽)
    #2 2층 가운데 구간 오른쪽 끝   action='down'              (↓+텔포로 1층)
    #3 1층 오른쪽 (끊긴 발판 아래) action='up',   every=5     (5바퀴마다만: 위+텔포로 끊긴 발판)
    #4 2층 끊긴 발판 오른쪽       action='down', every=5     (정리하고 1층으로 → #1)

action
    'up'      여기서 위+텔포 → 윗층으로
    'down'    여기서 ↓+텔포 (안 되면 ↓+점프, config.DOWN_METHOD) → 아랫층으로
    'portal'  여기서 위 키로 숨은 포탈 → land_x/land_y 로 순간이동
    'turn'    같은 층에서 방향만 바꿈 (한 층 왕복 끝 등)

approach_tp (선택, 포탈)  true 면 포탈에 다가갈 때 지나쳐도 텔포 (포탈 너머가 안전한 발판일 때) → 걷는 거리 최소화

clear (선택)  동작이 끝난 뒤(착지한 자리에서) 순서대로:
                "left"/"right"       그 방향을 보고 공격 (제자리)
                "tp_left"/"tp_right" 그 방향으로 텔포 + 공격 (한 칸 이동)
              예) ["left", "right"] = 좌우 한 번씩, ["tp_right"] = 오른쪽으로 텔포 공격 한 번

window (선택, up)  이 지점만 위+텔포 허용 범위 ±window (없으면 tuning.up_window)
pass_zone (선택, up)  true 면 지점을 지나쳐 맵 포탈 금지 구역에 들어가도 되돌아오지 않고 계속 가서
              구역 너머에서 위+텔포 (구역 너머 위에도 윗층 발판이 있을 때만)

stay (선택)   위·아래 텔포 착지 정리 뒤 이 초만큼 더 머물며 좌우 번갈아 공격 (몹 많은 곳)

every (선택)  N 이면 N바퀴마다만 들르는 지점 (N, 2N, … 번째 바퀴). 안 들르는 바퀴엔 건너뜀.
              연달아 붙은 every 지점들 = 가끔 들르는 곁가지 구간.

층은 지점들의 Y 를 묶어서 자동으로 만듭니다 (맵 단위, Y 가 작을수록 위층).
"""

ACTIONS = {'up': '위+텔포', 'down': '아래로(↓+텔포)', 'portal': '포탈(위 키)', 'turn': '방향 전환'}
CLEAR_NAMES = {'left': '←공격', 'right': '→공격', 'tp_left': '←텔포공격', 'tp_right': '→텔포공격'}
SAME_FLOOR_GAP = 6.0     # 이 이하로 Y 가 가까운 지점은 같은 층


def _f(v):
    return None if v is None else float(v)


class Route:
    def __init__(self, points: list, floor_tol: float = None):
        self.points = []
        for p in points or []:
            q = {'x': float(p['x']), 'y': float(p['y']), 'action': str(p.get('action', 'turn')),
                 'clear': [str(d) for d in (p.get('clear') or []) if d in CLEAR_NAMES]}
            if q['action'] == 'portal':
                q['land_x'], q['land_y'] = _f(p.get('land_x')), _f(p.get('land_y'))
                q['approach_tp'] = bool(p.get('approach_tp', False))
            if q['action'] == 'up':
                if p.get('window') is not None:
                    q['window'] = float(p['window'])
                if p.get('pass_zone'):
                    q['pass_zone'] = True
            if p.get('stay'):
                q['stay'] = float(p['stay'])
            ev = int(p.get('every') or 0)
            if ev > 1:
                q['every'] = ev
            self.points.append(q)
        # 층 묶기 — Y 정렬 후 가까운 것끼리 (포탈 도착 위치도 층 정보로 씀)
        ys = [p['y'] for p in self.points]
        ys += [p['land_y'] for p in self.points if p.get('land_y') is not None]
        groups = []
        for y in sorted(ys):
            if groups and y - groups[-1][-1] <= SAME_FLOOR_GAP:
                groups[-1].append(y)
            else:
                groups.append([y])
        self.floors = [sum(g) / len(g) for g in groups]          # 위층(작은 Y)부터
        gaps = [b - a for a, b in zip(self.floors, self.floors[1:])]
        auto_tol = max(3.0, min(8.0, min(gaps) * 0.4)) if gaps else 8.0
        self.floor_tol = float(floor_tol) if floor_tol else auto_tol
        self.pfloor = [self._nearest_floor(p['y']) for p in self.points]

    def __len__(self) -> int:
        return len(self.points)

    @property
    def ok(self) -> bool:
        return len(self.points) >= 2

    def _nearest_floor(self, y):
        if not self.floors:
            return None
        return min(range(len(self.floors)), key=lambda i: abs(self.floors[i] - y))

    def floor_of(self, y):
        """y 가 어느 층 위인지 (층 번호, 0 = 맨 위) — 어느 층도 아니면 None (공중/다른 발판)."""
        i = self._nearest_floor(y)
        if i is None or abs(self.floors[i] - y) > self.floor_tol:
            return None
        return i

    def floor_name(self, i) -> str:
        """사람이 읽는 층 이름 — 맨 아래가 1층."""
        if i is None:
            return '경로 밖'
        return f'{len(self.floors) - i}층'

    def active(self, i: int, loop_no: int) -> bool:
        """loop_no 번째 바퀴(1부터)에 지점 i 를 들르는지 — every=N 이면 N, 2N, … 번째 바퀴만."""
        ev = self.points[i].get('every', 0)
        return ev <= 1 or loop_no % ev == 0

    def next_active(self, i: int, loop_no: int) -> int:
        """i 다음으로 들를 지점 (이번 바퀴에 안 들르는 지점은 건너뜀)."""
        n = len(self.points)
        for k in range(1, n + 1):
            j = (i + k) % n
            if self.active(j, loop_no):
                return j
        return (i + 1) % n

    def next_on_floor(self, f: int, start: int, loop_no: int = None):
        """start 부터 순서대로 돌며 f 층에 있는 첫 지점 번호 (loop_no 를 주면 그 바퀴에 안 들르는 지점은 건너뜀)."""
        n = len(self.points)
        for k in range(n):
            i = (start + k) % n
            if self.pfloor[i] == f and (loop_no is None or self.active(i, loop_no)):
                return i
        return None

    def _same_floor_portal(self, i):
        """i 가 같은 층 안에서 건너가는 포탈이면 True (도착 위치가 기록된 것만)."""
        p = self.points[i]
        return (p['action'] == 'portal' and p.get('land_x') is not None
                and self._nearest_floor(p['land_y']) == self.pfloor[i])

    def segment_fix(self, i: int, x: float) -> int:
        """같은 층이 포탈로 나뉜 경우 (2층 가운데 끊김 등) — 지금 X 가 포탈 앞쪽 구간인지 뒤쪽인지 보고 목표 보정.
        포탈 지점 X 와 도착 X 중 어느 쪽에 더 가까운지로 판단."""
        n = len(self.points)
        prev = (i - 1) % n
        if self._same_floor_portal(prev) and self.pfloor[prev] == self.pfloor[i]:
            p = self.points[prev]
            if abs(x - p['x']) < abs(x - p['land_x']):
                return prev                      # 아직 포탈 앞 → 포탈부터
        if self._same_floor_portal(i):
            p = self.points[i]
            if abs(x - p['land_x']) < abs(x - p['x']):
                return (i + 1) % n               # 이미 포탈 건너편 → 다음 지점으로
        return i

    def check(self) -> list:
        """경로가 앞뒤가 맞는지 — 경고 문장 목록."""
        out = []
        n = len(self.points)
        if n < 2:
            return ['지점이 2개 이상 있어야 해요']
        base = [i for i, p in enumerate(self.points) if not p.get('every')]
        if len(base) < 2:
            return ['every 없는 (매 바퀴 도는) 지점이 2개 이상 있어야 해요']
        # 모든 지점을 도는 바퀴 + 가끔 들르는 지점을 건너뛰는 바퀴, 둘 다 앞뒤가 맞아야 함
        pairs = [(i, (i + 1) % n) for i in range(n)]
        if len(base) < n:
            pairs += [(a, b) for a, b in zip(base, base[1:] + base[:1]) if b != (a + 1) % n]
        for i, j in pairs:
            p = self.points[i]
            fi, fj = self.pfloor[i], self.pfloor[j]
            a = p['action']
            label = f'#{i + 1}({self.floor_name(fi)}) → #{j + 1}({self.floor_name(fj)})'
            if a == 'up' and not fj < fi:
                out.append(f'{label}: 위+텔포인데 다음 지점이 윗층이 아님')
            elif a == 'down' and not fj > fi:
                out.append(f'{label}: 아래로인데 다음 지점이 아랫층이 아님')
            elif a == 'portal' and p.get('land_x') is None:
                out.append(f'#{i + 1}: 포탈 도착 위치가 없음 — 셋업에서 포탈 지점을 찍은 뒤 직접 포탈을 타 주세요')
            elif a == 'turn':
                if fj != fi:
                    out.append(f'{label}: 방향 전환인데 다음 지점이 다른 층')
                elif abs(self.points[j]['x'] - p['x']) < 10:
                    out.append(f'{label}: 같은 층 두 지점이 너무 가까움')
        return out

    def describe(self) -> list:
        lines = []
        for i, p in enumerate(self.points):
            s = (f'#{i + 1} {self.floor_name(self.pfloor[i])} X={p["x"]:.0f} '
                 f'→ {ACTIONS.get(p["action"], p["action"])}')
            if p['action'] == 'portal' and p.get('land_x') is not None:
                s += f' (도착 X={p["land_x"]:.0f})'
            if p.get('approach_tp'):
                s += ' [텔포로 접근]'
            if p.get('window') is not None:
                s += f' (±{p["window"]:.0f})'
            if p.get('pass_zone'):
                s += ' (지나치면 포탈 넘어서)'
            if p['clear']:
                s += ' → ' + ' '.join(CLEAR_NAMES[d] for d in p['clear'])
            if p.get('stay'):
                s += f' → {p["stay"]:g}초 더 머물며 좌우 번갈아 공격'
            if p.get('every'):
                s += f'  [{p["every"]}바퀴마다만]'
            lines.append(s)
        return lines
