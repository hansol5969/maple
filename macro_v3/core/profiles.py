"""프로필 저장/불러오기.

profiles/maps/<맵>.json + <맵>_minimap.png   — 맵별 (해상도 무관, setup_map.py)
profiles/cache.json                          — 자동으로 알아낸 값 (해상도별 템플릿 배율 등)
"""
import glob
import json
import os
import re
import time

import cv2
import numpy as np

from .minimap import DEFAULT_DOT, UNIT_CLIENT_H
from .route import Route

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILES_DIR = os.path.join(ROOT, 'profiles')
MAPS_DIR = os.path.join(PROFILES_DIR, 'maps')
CACHE_PATH = os.path.join(PROFILES_DIR, 'cache.json')

# 맵 단위 기준 기본 튜닝값
DEFAULT_TUNING = {
    'floor_tol': None,    # 층 판정 Y 여유 — None 이면 층 사이 간격으로 자동 (최대 8)
    'arrive_tol': 4.0,    # 지점 도착 X 여유
    'align_tol': 6.0,     # 층 이동 재시도 때 이 안으로 맞춤
    'up_window': 6.0,     # 위+텔포 지점 ±이 안이면 걷지 않고 그 자리에서 바로 위+텔포 (맵 포탈 금지 구역 제외)
    'down_window': 4.0,   # 아래로 지점 ±이 안이면 그 자리에서 바로 아래로 — 지점이 발판 끝 근처면 크게
                          #   (끝 너머로는 텔포가 안 나가 멈춤 → 멈춤 판정 기다리는 시간 없애기, 텔포 거리 - 끝까지 거리 이상)
    'portal_tol': 3.0,    # 숨은 포탈 위에 맞출 때 X 여유 (포탈은 좁음)
    'portal_guard': 20.0,     # 맵 포탈 중심에서 이 거리 안(같은 층)에선 위 키 절대 금지
    'portal_margin': 8.0,     #   또는 미니맵 포탈 아이콘 반지름 + 이만큼 (둘 중 큰 쪽)
    'tp_spots': [],           # 텔포가 걸리는 자리 [{y, x0, x1, dir, walk}] — walk=true 면 그 구간에선 텔포 대신 끝까지 걸어감,
                              #   아니면 거기서 멈추면 빨리(STALL_FAST_SEC) 비켜 걷기
    'portal_approach': 45.0,  # 포탈까지 이 거리 안이면 텔포 멈추고 걸어서 접근 (실측 텔포 거리×1.5 가 더 크면 그걸 씀)
    'stuck_delta': 3.0,   # X 가 이만큼도 안 움직이면 정체로 봄
    'stuck_near': 40.0,   # 멈췄을 때 목표가 이 안이면 도착으로 처리 (실측 텔포 거리×1.2 가 더 크면 그 값)
    'near_radius': 40.0,  # 캐릭 점 추적 반경 (파티원/NPC 점과 구분)
    'walk_speed': 35.0,   # 걷기 tap 길이 계산용 대략 속도 (맵 단위/초)
}

_BAD_NAME = re.compile(r'[\\/:*?"<>|\s]')


def valid_map_name(name: str) -> bool:
    return bool(name) and not _BAD_NAME.search(name) and len(name) <= 40


def _read_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _imread(path):
    """한글 경로 안전한 imread."""
    if not os.path.exists(path):
        return None
    buf = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def _imwrite(path, img) -> bool:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ok, buf = cv2.imencode('.png', img)
    if ok:
        buf.tofile(path)
    return ok


class MapProfile:
    def __init__(self, name: str, data: dict = None):
        self.name = name
        self.data = data or {}
        self._normalize()

    def _normalize(self):
        d = self.data
        d['version'] = 1
        d['name'] = self.name
        d.setdefault('minimap', {})
        d['dot'] = {**DEFAULT_DOT, **(d.get('dot') or {})}
        d.setdefault('route', {'points': []})
        d.setdefault('no_up', [])            # 직접 표시한 '위 키 금지' 자리 [{x, y}] (맵 포탈 등)
        d['route'].setdefault('points', [])
        for old in ('hunt', 'lower', 'safe', 'collect'):   # 예전 구조 (사냥 라인/상점/회수) — 이제 안 씀
            d.pop(old, None)
        tun = {**DEFAULT_TUNING, **(d.get('tuning') or {})}
        for old in ('upper_delta', 'fall_delta', 'floor_tol_auto', 'up_overshoot'):
            tun.pop(old, None)
        d['tuning'] = tun

    # ---------- 파일 ----------
    @property
    def path(self) -> str:
        return os.path.join(MAPS_DIR, f'{self.name}.json')

    @property
    def ref_path(self) -> str:
        return os.path.join(MAPS_DIR, f'{self.name}_minimap.png')

    @staticmethod
    def list_names() -> list:
        names = []
        for p in sorted(glob.glob(os.path.join(MAPS_DIR, '*.json'))):
            names.append(os.path.splitext(os.path.basename(p))[0])
        return names

    @classmethod
    def exists(cls, name: str) -> bool:
        return os.path.exists(os.path.join(MAPS_DIR, f'{name}.json'))

    @classmethod
    def load(cls, name: str) -> 'MapProfile':
        return cls(name, _read_json(os.path.join(MAPS_DIR, f'{name}.json')))

    def save(self) -> None:
        self.data['saved_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _write_json(self.path, self.data)

    @property
    def mask_path(self) -> str:
        return os.path.join(MAPS_DIR, f'{self.name}_minimap_mask.png')

    def load_ref(self):
        return _imread(self.ref_path)

    def save_ref(self, img) -> None:
        _imwrite(self.ref_path, img)

    def load_mask(self):
        """고정 픽셀 마스크 (255 = 안 변함). 없으면 None (전체 비교)."""
        m = _imread(self.mask_path)
        if m is None:
            return None
        return (cv2.cvtColor(m, cv2.COLOR_BGR2GRAY) > 127).astype(np.uint8) * 255

    def save_mask(self, mask) -> None:
        if mask is None:
            if os.path.exists(self.mask_path):
                os.remove(self.mask_path)
            return
        _imwrite(self.mask_path, mask)

    # ---------- 값 ----------
    @property
    def minimap(self) -> dict:
        return self.data['minimap']

    @property
    def dot(self) -> dict:
        return self.data['dot']

    @property
    def points(self) -> list:
        return self.data['route']['points']

    def route(self) -> Route:
        return Route(self.points, self.tuning.get('floor_tol'))

    @property
    def tuning(self) -> dict:
        return self.data['tuning']

    @property
    def ref_client_h(self) -> float:
        rc = self.minimap.get('ref_client')
        return float(rc[1]) if rc else UNIT_CLIENT_H

    def k_for_scale(self, scale: float) -> float:
        """기준 이미지 대비 배율 → 미니맵 픽셀/맵 단위."""
        return float(scale) * self.ref_client_h / UNIT_CLIENT_H

    def problems(self) -> list:
        """실행 전에 꼭 있어야 하는 값 점검."""
        out = []
        if not os.path.exists(self.ref_path):
            out.append('미니맵 기준 이미지 없음')
        if not self.minimap.get('ref_client'):
            out.append('미니맵 기준 해상도 정보 없음')
        if len(self.points) < 2:
            out.append('순회 경로 지점이 2개 미만')
        return out

    def summary_lines(self) -> list:
        r = self.route()
        floors = ', '.join(f'{r.floor_name(i)} Y={y:.0f}' for i, y in enumerate(r.floors))
        lines = [f'층: {floors}  (층 판정 ±{r.floor_tol:.1f})'] + r.describe()
        lines += [f'[경고] {w}' for w in r.check()]
        return lines


def load_cache() -> dict:
    try:
        return _read_json(CACHE_PATH)
    except Exception:
        return {}


def cache_get(section: str, key: str, default=None):
    return load_cache().get(section, {}).get(key, default)


def cache_set(section: str, key: str, value) -> None:
    c = load_cache()
    c.setdefault(section, {})[key] = value
    try:
        _write_json(CACHE_PATH, c)
    except Exception:
        pass


__all__ = ['MapProfile', 'valid_map_name', 'cache_get', 'cache_set', 'MAPS_DIR', 'ROOT']
