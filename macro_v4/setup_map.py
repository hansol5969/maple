"""맵 프로필 만들기/고치기 (macro_v4 군집 사냥) — 새 맵마다 한 번.

  python setup_map.py <맵이름>           미니맵 기준 이미지 + 사냥 구역·로프 찍기
  python setup_map.py <맵이름> --name    캐릭 이름표 그림만 다시 잡기 (캐릭이 바뀌었을 때)

1단계  미니맵 기준 이미지
       - 처음이면: 캡처 화면에서 미니맵의 '지도 그림' 부분만 드래그 → 내 캐릭 노란 점 클릭(선택) → Enter
       - 이미 있으면: 자동으로 찾아서 보여줌 → Enter = 그대로 사용 / N = 새로 지정
2단계  사냥 구역·로프 찍기 — 게임 창에서 캐릭을 그 자리로 옮기고 키
       F8 = 사냥 구역 끝 (두 번에 한 구역: 왼쪽 끝 → 오른쪽 끝)
            예) 1층 왼쪽 함정 앞 안전한 끝 F8 → 1층 오른쪽 함정 앞 안전한 끝 F8
                → 2층 큰 발판 왼쪽 끝 F8 → 2층 큰 발판 오른쪽 끝 F8
       F5 = 로프 (1층에서 로프 바로 밑에 서서) — 위로 올라가는 길
       F6 = (선택) 1층으로 내려갈 자리 — 없으면 1층 안전 범위 위 아무 데서나
       F4 = 위 키 금지 자리 (맵 포탈 — 미니맵 빨강·파랑 포탈 아이콘은 자동)
       F7 = 마지막 지우기   F10 = 저장
       (단축키가 안 먹으면 셋업 창을 클릭하고 8 / 5 / 6 / 4 / 7 / 0 키)

저장: profiles/maps/<맵이름>.json + <맵이름>_minimap.png
해상도/창 크기가 바뀌어도 다시 할 필요 없습니다 (실행 때 미니맵을 자동으로 찾아 환산).
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

import config as C
from core import gui
from core import runtime as rt
from core.hotkeys import VK, HotkeyListener
from core.charpos import NAME_PATH, save_name_template
from core.minimap import (DEFAULT_DOT, DotDetector, Minimap, build_static, calibrate_dot,
                          remove_dot, static_icons)
from core.profiles import MapProfile, valid_map_name
from core.route import ACTIONS, Route
from core.screen import Capture, GameWindow
from core.session import Session, ref_overlay

WIN = 'setup_map'

# ============================================================
# 1단계 — 미니맵 기준 이미지
# ============================================================
def select_minimap(win, cap, prof):
    """미니맵 영역 드래그 + 캐릭 점 클릭. 반환 (ref_img, rect, dot) 또는 None."""
    state = {'screen': cap.grab(), 'drag0': None, 'drag1': None, 'rect': None, 'click': None, 'dot': None}
    # 이전 캡처의 넓이/모양/무시 목록은 해상도·스킨이 다를 수 있으니 버리고 시작
    base_dot = {**prof.dot, 'area': None, 'ignore': [], 'fill_min': DEFAULT_DOT['fill_min']}

    def recapture():
        win.refresh()
        state.update(screen=cap.grab(), drag0=None, drag1=None, rect=None, click=None, dot=None)

    disp = {'scale': 1.0, 'yoff': 0}
    DISP_W, DISP_H = 1000, 620

    def on_mouse(ev, mx, my, flags, _):
        s = disp['scale']
        x, y = int(mx / s), int((my - disp['yoff']) / s)
        h, w = state['screen'].shape[:2]
        x, y = max(0, min(w - 1, x)), max(0, min(h - 1, y))
        if ev == cv2.EVENT_LBUTTONDOWN and my < disp['yoff']:
            return
        if ev == cv2.EVENT_LBUTTONDOWN:
            r = state['rect']
            if r and r[0] <= x <= r[2] and r[1] <= y <= r[3] and not (flags & cv2.EVENT_FLAG_SHIFTKEY):
                state['click'] = (x, y)
                mm = state['screen'][r[1]:r[3], r[0]:r[2]]
                dot = calibrate_dot(mm, x - r[0], y - r[1], base_dot)
                state['dot'] = dot
                print('  캐릭 점 색 기록' if dot else '  그 자리는 점 색이 아니에요 — 노란 점 위를 다시 클릭')
                return
            state['drag0'] = (x, y)
            state['drag1'] = (x, y)
        elif ev == cv2.EVENT_MOUSEMOVE and state['drag0']:
            state['drag1'] = (x, y)
        elif ev == cv2.EVENT_LBUTTONUP and state['drag0']:
            (x0, y0), (x1, y1) = state['drag0'], (x, y)
            state['drag0'] = state['drag1'] = None
            if abs(x1 - x0) >= 20 and abs(y1 - y0) >= 15:
                state['rect'] = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
                state['click'] = None
                state['dot'] = None
                print(f'  미니맵 영역 {state["rect"]}')

    gui.open_window(WIN)
    cv2.setMouseCallback(WIN, on_mouse)
    try:
        while True:
            scr = state['screen']
            vis = scr.copy()
            th = max(2, scr.shape[0] // 450)
            if state['drag0'] and state['drag1']:
                cv2.rectangle(vis, state['drag0'], state['drag1'], (0, 200, 255), th)
            r = state['rect']
            det = None
            if r:
                k = win.height / 1080.0
                det = DotDetector(state['dot'] or base_dot, k, prof.tuning['near_radius'])
                mm = scr[r[1]:r[3], r[0]:r[2]]
                mask = det.mask(mm)
                tint = mm.copy()
                tint[mask > 0] = (0, 0, 255)
                vis[r[1]:r[3], r[0]:r[2]] = cv2.addWeighted(mm, 0.5, tint, 0.5, 0)
                cv2.rectangle(vis, r[:2], r[2:], (0, 255, 0), th)
                p = det.find(mm)
                if p:
                    cv2.circle(vis, (int(r[0] + p[0]), int(r[1] + p[1])), 10 * th, (0, 255, 255), th)
            if state['click']:
                cv2.drawMarker(vis, state['click'], (255, 0, 255), cv2.MARKER_CROSS, 20 * th, th)
            lines = [('1단계: 미니맵 기준 이미지 만들기', gui.YELLOW),
                     '① 미니맵의 지도 부분을 드래그 (지도 테두리까지는 OK, 제목줄·지역명·미니맵 창 바깥은 빼고)',
                     '② 지도 안의 내 캐릭 노란 점을 클릭 (빨갛게 칠해진 게 점으로 인식된 부분)',
                     '③ 노란 원이 내 캐릭에 있으면 Enter   ·   R = 다시 캡처   ·   Q = 취소',
                     ('영역을 다시 잡으려면 초록 사각형 바깥에서 드래그 (또는 Shift+드래그)', gui.GRAY)]
            panel = gui.text_panel(lines, DISP_W)
            body, s = gui.fit(vis, DISP_W, DISP_H)
            if body.shape[1] < DISP_W:
                body = cv2.copyMakeBorder(body, 0, 0, 0, DISP_W - body.shape[1],
                                          cv2.BORDER_CONSTANT, value=(0, 0, 0))
            disp['scale'] = s
            disp['yoff'] = panel.shape[0]
            cv2.imshow(WIN, np.vstack([panel, body]))
            key = cv2.waitKey(30) & 0xFF
            if gui.window_closed(WIN) or key in (27, ord('q'), ord('Q')):
                return None
            if key in (ord('r'), ord('R')):
                recapture()
            if key in (13, 32) and r and det is not None:
                mm = scr[r[1]:r[3], r[0]:r[2]].copy()
                dot = dict(state['dot'] or base_dot)
                # 점 넓이 측정 (맵 단위²) — 넓이 필터를 해상도 무관하게
                p_click = state['click']
                blobs = det.blobs(mm)
                if blobs:
                    if p_click:
                        cx, cy = p_click[0] - r[0], p_click[1] - r[1]
                        blobs.sort(key=lambda b: (b[1] - cx) ** 2 + (b[2] - cy) ** 2)
                    else:
                        blobs.sort(key=lambda b: -b[0])
                    dot['area'] = round(blobs[0][0] / (k * k), 1)
                    # 내 점 모양(채움 비율)에 맞춰 기준 설정 — 스킨마다 점 모양이 다름
                    dot['fill_min'] = round(max(0.35, min(0.65, blobs[0][4] * 0.8)), 2)
                else:
                    print('  [!] 캐릭 점을 못 찾았어요 — 점을 클릭하거나 그대로 진행 (기본 색 사용)')
                near = (p_click[0] - r[0], p_click[1] - r[1]) if p_click else None
                ref = remove_dot(mm, DotDetector(dot, k, prof.tuning['near_radius']), near)
                return ref, r, dot, mm
    finally:
        gui.close_all()


def select_name(win, cap) -> bool:
    """캐릭 이름표(발밑 이름 상자) 드래그 → profiles/char_name.png. 몹 없는 곳에서 이름표가 잘 보일 때."""
    st = {'screen': cap.grab(), 'd0': None, 'd1': None, 'rect': None}
    disp = {'scale': 1.0, 'yoff': 0}

    def on_mouse(ev, mx, my, flags, _):
        s = disp['scale']
        x, y = int(mx / s), int((my - disp['yoff']) / s)
        if ev == cv2.EVENT_LBUTTONDOWN and my >= disp['yoff']:
            st['d0'] = st['d1'] = (x, y)
        elif ev == cv2.EVENT_MOUSEMOVE and st['d0']:
            st['d1'] = (x, y)
        elif ev == cv2.EVENT_LBUTTONUP and st['d0']:
            (x0, y0), (x1, y1) = st['d0'], (x, y)
            st['d0'] = st['d1'] = None
            if abs(x1 - x0) >= 8 and abs(y1 - y0) >= 6:
                st['rect'] = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    gui.open_window(WIN)
    cv2.setMouseCallback(WIN, on_mouse)
    try:
        while True:
            vis = st['screen'].copy()
            th = max(2, vis.shape[0] // 500)
            if st['d0'] and st['d1']:
                cv2.rectangle(vis, st['d0'], st['d1'], (0, 200, 255), th)
            if st['rect']:
                cv2.rectangle(vis, st['rect'][:2], st['rect'][2:], (0, 255, 0), th)
            lines = [('캐릭 이름표 잡기 — 화면에서 내 캐릭 발밑 이름 상자(예: 르에)만 드래그', gui.YELLOW),
                     '몹이 없는 곳에 서서 이름표가 가려지지 않았을 때 (가려졌으면 게임에서 옮긴 뒤 R)',
                     ('Enter = 저장   R = 다시 캡처   Q = 건너뛰기', gui.YELLOW)]
            panel = gui.text_panel(lines, 1000)
            body, s = gui.fit(vis, 1000, 620)
            disp['scale'], disp['yoff'] = s, panel.shape[0]
            if body.shape[1] < 1000:
                body = cv2.copyMakeBorder(body, 0, 0, 0, 1000 - body.shape[1], cv2.BORDER_CONSTANT, value=(0, 0, 0))
            cv2.imshow(WIN, np.vstack([panel, body]))
            key = cv2.waitKey(30) & 0xFF
            if gui.window_closed(WIN) or key in (27, ord('q'), ord('Q')):
                return False
            if key in (ord('r'), ord('R')):
                win.refresh()
                st.update(screen=cap.grab(), rect=None)
            if key in (13, 32) and st['rect']:
                save_name_template(st['screen'], st['rect'], st['screen'].shape[0])
                print(f'  이름표 저장: {NAME_PATH}')
                return True
    finally:
        gui.close_all()


def confirm_existing(sess: Session):
    """기존 기준 이미지를 자동으로 찾아 보여줌. 'keep' / 'new' / None(취소)."""
    r = sess.locate_and_apply()
    shot = sess.cap.grab()
    gui.open_window(WIN)
    try:
        while True:
            ok = sess.mm is not None and r.ok(C.MINIMAP_MATCH_MIN)
            parts = []
            if ok:
                img = sess.mm.grab(sess.cap)
                pos = sess.mm.find_units(img)
                lines = [(f'기존 기준 이미지를 찾았어요 — 일치도 {r.score:.2f} 배율 {r.scale:.3f}', gui.GREEN),
                         f'내 위치 {"안 보임" if pos is None else f"({pos[0]:.0f}, {pos[1]:.0f})"}',
                         ('Enter = 그대로 쓰고 경로 찍기로   N = 기준 이미지 새로 만들기   Q = 취소', gui.YELLOW)]
                parts = [gui.text_panel(lines, 640), gui.minimap_view(img, sess.mm.k, sess.prof.route(), pos)]
            else:
                lines = [(f'기존 기준 이미지를 화면에서 못 찾음 (일치도 {r.score:.2f})', gui.RED),
                         '미니맵 창이 열려 있는지 확인 후 R, 아니면 N 으로 새로 만들기',
                         ('R = 다시 찾기   N = 새로 만들기   Q = 취소', gui.YELLOW)]
                parts = [gui.text_panel(lines, 640)]
            thumb, _ = gui.fit(ref_overlay(shot, r.rect if ok else None), 640, 360)
            cv2.imshow(WIN, gui.stack(parts + [thumb], 640))
            key = cv2.waitKey(80) & 0xFF
            if gui.window_closed(WIN) or key in (27, ord('q'), ord('Q')):
                return None
            if key in (ord('n'), ord('N')):
                return 'new'
            if key in (ord('r'), ord('R')):
                sess.win.refresh()
                shot = sess.cap.grab()
                r = sess.locate_and_apply()
            if ok and key in (13, 32):
                return 'keep'
    finally:
        gui.close_all()


# ============================================================
# 2단계 — 순회 경로 찍기
# ============================================================
KEY_EVENTS = {ord('5'): 'up', ord('6'): 'down', ord('9'): 'portal', ord('8'): 'turn',
              ord('7'): 'undo', ord('0'): 'save', ord('4'): 'noup'}
PORTAL_JUMP = 15.0      # 포탈 찍은 뒤 위치가 이만큼 한 번에 바뀌면 그게 포탈 도착 위치
PORTAL_WAIT_SEC = 20.0


def _zone_warnings(points: list, zones: list) -> list:
    """위 키를 쓰는 지점이 맵 포탈 금지 구역 안에 있으면 경고."""
    out = []
    for i, p in enumerate(points):
        if p['action'] not in ('up', 'portal'):
            continue
        for z in zones:
            if abs(p['x'] - z['x']) < z['r'] and abs(p['y'] - z['y']) < 12:
                what = '로프' if p['action'] == 'up' else '숨은 포탈'
                fix = '실행 때 위 키를 안 누름 — 포탈에서 떨어진 로프로 다시 찍어 주세요'
                out.append(f'#{i + 1} {what} 지점이 맵 포탈(X={z["x"]:.0f}) 근처 — {fix}')
    return out


def record_route(sess: Session, prof: MapProfile, points: list, frames: list) -> bool:
    """도는 순서대로 지점 + 동작 기록. True = 저장, False = 취소.
    frames 에 미니맵 이미지를 계속 모음 (반투명 미니맵용 고정 픽셀 마스크)."""
    listener = HotkeyListener([(0, VK['F5'], 'up', None), (0, VK['F6'], 'down', None),
                               (0, VK['F9'], 'portal', None), (0, VK['F8'], 'turn', None),
                               (0, VK['F7'], 'undo', None), (0, VK['F10'], 'save', None),
                               (0, VK['F4'], 'noup', None)]).start_and_wait()
    if listener.failed:
        print(f'[!] 단축키 등록 실패: {listener.failed} — 셋업 창 클릭 후 숫자키(5/6/9/8/7/0) 사용')
    tol = prof.tuning.get('floor_tol')
    msg = ('먼저 게임 창을 클릭하세요 (키보드가 이 창에 있으면 캐릭이 안 움직임) — 캐릭을 옮기면 아래 "지금 내 위치" 숫자가 바뀌어요', gui.WHITE)
    print('\n=== 2단계: 사냥 구역·로프 찍기 ===')
    print('  F8 = 사냥 구역 끝 (두 번에 한 구역)   F5 = 로프 밑   F6 = (선택) 내려갈 자리   F4 = 위 키 금지')
    print('  F7 = 마지막 지우기   F10 = 저장')
    print('  예) 1층 왼쪽 안전 끝 F8 → 1층 오른쪽 안전 끝 F8 → 2층 큰 발판 왼쪽 끝 F8 → 오른쪽 끝 F8 → 로프 밑 F5 → F10')
    print('  (찍는 동안 맵을 이리저리 움직여 주면 반투명 미니맵도 안정적으로 인식돼요)')
    if points:
        print(f'  기존 경로 {len(points)}개 지점을 불러왔어요 — 다시 찍으려면 F7 로 지우고 시작')
    gui.open_window(WIN)
    next_frame = 0.0
    pending = None          # (포탈 지점 번호, 기다리기 시작한 시각) — 도착 위치 기록 대기
    prev = None
    history = ['point'] * len(points)   # F7 지우기 순서 ('point' / 'noup')
    no_up_marks = prof.data.setdefault('no_up', [])
    try:
        while True:
            img = sess.mm.grab(sess.cap)
            pos = sess.mm.find_units(img)
            # 포탈 도착 위치 자동 기록 — 찍은 뒤 처음으로 크게 순간이동한 곳
            if pending is not None:
                pi, t0 = pending
                if time.time() - t0 > PORTAL_WAIT_SEC:
                    pending = None
                    msg = ('포탈 도착 위치를 못 잡았어요 — F7 로 지우고 포탈 위에서 F9 후 다시 타 주세요', gui.RED)
                    rt.beep(500, 150)
                elif pos is not None and prev is not None and                         (abs(pos[0] - prev[0]) > PORTAL_JUMP or abs(pos[1] - prev[1]) > PORTAL_JUMP):
                    points[pi]['land_x'] = round(pos[0], 1)
                    points[pi]['land_y'] = round(pos[1], 1)
                    pending = None
                    msg = (f'#{pi + 1} 포탈 도착 위치 기록: ({pos[0]:.0f}, {pos[1]:.0f})', gui.GREEN)
                    print(f'    → 포탈 도착 ({pos[0]:.1f}, {pos[1]:.1f})')
                    rt.beep(1800, 80)
            if pos is not None:
                prev = pos
            if time.time() >= next_frame and len(frames) < 200:
                frames.append((img.copy(), sess.mm.det.last if pos is not None else None))
                next_frame = time.time() + 0.4
            route = Route(points, tol)
            zones = sess.no_up_zones()
            view = gui.minimap_view(img, sess.mm.k, route, pos, no_up=zones)
            where = ''
            if pos is not None and len(route):
                where = '  ' + route.floor_name(route.floor_of(pos[1]))
            head = [('2단계: 사냥 구역·로프 찍기 — 캐릭을 그 자리로 옮기고 키', gui.YELLOW),
                    'F8 = 사냥 구역 끝 (두 번에 한 구역)   F5 = 로프 밑 (1층)   F6 = (선택) 내려갈 자리   F4 = 위 키 금지',
                    '예) 1층 왼쪽 안전 끝 F8 → 1층 오른쪽 안전 끝 F8 → 2층 큰 발판 양 끝 F8 F8 → 로프 밑 F5 → F10',
                    f'지금 내 위치: {"안 보임" if pos is None else f"({pos[0]:.0f}, {pos[1]:.0f})"}{where}',
                    '경로: ' + ('   '.join(route.describe()) if points else '(아직 없음)')]
            from core.zones import Zones
            zs = Zones.from_points(points)
            head += ['구역: ' + ('   '.join(zs.describe()) if zs.zones else '(아직 없음)')]
            head += [(f'[확인] {w}', gui.RED) for w in (zs.warnings if len(points) >= 2 else [])]
            head += [(f'[확인] {w}', gui.RED) for w in _zone_warnings(points, zones)]
            if pos is not None and any(abs(pos[0] - z['x']) < z['r'] and abs(pos[1] - z['y']) < 12 for z in zones):
                head.append(('지금 위치는 위 키 금지 구역 (맵 포탈 근처)', gui.RED))
            head += [msg, ('F7 마지막 지우기   F10 저장   ·   셋업 창에서 Q 취소', gui.GRAY)]
            cv2.imshow(WIN, gui.stack([gui.text_panel(head, 760, size=16), view], 760))

            k = cv2.waitKey(50) & 0xFF
            ev = listener.poll() or KEY_EVENTS.get(k)
            if gui.window_closed(WIN) or k in (27, ord('q'), ord('Q')):
                return False
            if ev is None:
                continue
            if ev == 'noup':
                if pos is None:
                    msg = ('캐릭 점을 못 찾았어요', gui.RED)
                    continue
                no_up_marks.append({'x': round(pos[0], 1), 'y': round(pos[1], 1)})
                history.append('noup')
                msg = (f'위 키 금지 자리 표시: ({pos[0]:.0f}, {pos[1]:.0f})', gui.GREEN)
                print(f'  위 키 금지 자리 ({pos[0]:.1f}, {pos[1]:.1f})')
                rt.beep(1000, 80)
                continue
            if ev in ACTIONS:
                if pos is None:
                    msg = ('캐릭 점을 못 찾았어요 — 미니맵에 내 점이 보이는지 확인', gui.RED)
                    rt.beep(500, 150)
                    continue
                if points and abs(points[-1]['x'] - pos[0]) < 2.0 and abs(points[-1]['y'] - pos[1]) < 2.0:
                    # 캐릭이 안 움직였는데 또 찍음 — 키보드가 이 설정 창에 가 있어서 방향키가 게임에 안 들어가는 경우가 많음
                    msg = (f'직전과 같은 자리({pos[0]:.0f}, {pos[1]:.0f}) — 게임 창을 클릭해 캐릭을 옮긴 뒤 찍어 주세요 '
                           f'(아래 "지금 내 위치" 숫자가 바뀌는지 확인)', gui.RED)
                    print(f'  [!] 같은 자리 ({pos[0]:.1f}, {pos[1]:.1f}) — 안 찍음. 게임 창 클릭 후 캐릭을 옮겨 주세요')
                    rt.beep(500, 200)
                    continue
                if pending is not None:
                    print(f'  [!] #{pending[0] + 1} 포탈 도착 위치 없이 다음 지점으로 넘어감')
                    pending = None
                points.append({'x': round(pos[0], 1), 'y': round(pos[1], 1), 'action': ev})
                history.append('point')
                msg = (f'#{len(points)} 기록: ({pos[0]:.0f}, {pos[1]:.0f}) → {ACTIONS[ev]}', gui.GREEN)
                print(f'  #{len(points)} ({pos[0]:.1f}, {pos[1]:.1f}) → {ACTIONS[ev]}')
                rt.beep(1500, 80)
                if ev == 'portal':
                    pending = (len(points) - 1, time.time())
                    msg = (f'#{len(points)} 포탈 지점 기록 — 이제 위 키로 포탈을 타 주세요 (도착 위치 자동 기록)',
                           gui.YELLOW)
            elif ev == 'undo':
                if history and history[-1] == 'noup' and no_up_marks:
                    history.pop()
                    gone = no_up_marks.pop()
                    msg = (f'위 키 금지 표시 지움: ({gone["x"]:.0f}, {gone["y"]:.0f})', gui.WHITE)
                    continue
                if points:
                    if history:
                        history.pop()
                    if pending is not None and pending[0] == len(points) - 1:
                        pending = None
                    gone = points.pop()
                    msg = (f'지움: ({gone["x"]:.0f}, {gone["y"]:.0f}) {ACTIONS.get(gone["action"])}', gui.WHITE)
                    print(f'  마지막 지점 지움 (남은 {len(points)}개)')
            elif ev == 'save':
                if len(points) < 2:
                    msg = ('지점을 2개 이상 찍어야 저장돼요', gui.RED)
                    rt.beep(500, 150)
                    continue
                from core.zones import Zones
                warns = Zones.from_points(points).warnings + _zone_warnings(points, sess.no_up_zones())
                if warns:
                    print('[주의] 경로 확인 필요:')
                    for w in warns:
                        print(f'  - {w}')
                return True
    finally:
        listener.stop()
        gui.close_all()


def update_static(prof: MapProfile, sess: Session, frames: list, new_ref: bool) -> None:
    """모은 미니맵 이미지로 고정 픽셀 마스크 / 중앙값 기준 이미지 / 고정 아이콘 목록 갱신."""
    if len(frames) < 8:
        print(f'[*] 미니맵 표본 {len(frames)}장 — 적어서 마스크 생략 (기존 값 유지)')
        return
    rw, rh = prof.minimap['ref_size']
    k_ref = prof.k_for_scale(1.0)
    area_px = float(prof.dot.get('area') or 40.0) * k_ref * k_ref
    radius = (area_px / np.pi) ** 0.5 * 1.8 + 2.0          # 점 + 테두리 여유 (기준 이미지 픽셀)
    med, mask, changed = build_static(frames, (rw, rh), dot_radius=radius)
    static_ratio = float((mask > 0).mean())
    print(f'[*] 미니맵 표본 {len(frames)}장 — 변하는 픽셀 {changed * 100:.0f}%'
          f'{" (반투명 미니맵으로 보임 → 마스크 적용)" if changed > 0.05 else ""}')
    if new_ref:
        prof.save_ref(med)          # 중앙값 = 움직인 내 캐릭 점이 지워진 깨끗한 기준
        sess.ref = med
    if changed > 0.03:
        old = sess.mask if (not new_ref and sess.mask is not None) else None
        if old is not None and old.shape == mask.shape:
            mask = cv2.bitwise_and(old, mask)
            static_ratio = float((mask > 0).mean())
        if static_ratio < 0.2:
            print(f'[!] 안 변하는 부분이 {static_ratio * 100:.0f}% 뿐이라 마스크를 쓰지 않아요 '
                  f'(미니맵 영역에 게임 화면이 너무 많이 들어갔을 수 있음)')
        else:
            prof.save_mask(mask)
            sess.mask = mask
    det = DotDetector(prof.dot, k_ref, prof.tuning['near_radius'])
    det.ignore = []
    icons = static_icons(sess.ref if sess.ref is not None else med, det)
    # 기록하는 동안 내 캐릭이 서 있던 자리는 아이콘 목록에서 뺌 (내 점을 무시하게 되는 사고 방지)
    stood = [(p[0] * rw / img.shape[1], p[1] * rh / img.shape[0]) for img, p in frames if p is not None]
    keep_out = (radius * 1.5) ** 2
    icons = [(x, y) for x, y in icons if all((x - sx) ** 2 + (y - sy) ** 2 > keep_out for sx, sy in stood)]
    prof.dot['ignore'] = [[round(x / k_ref, 1), round(y / k_ref, 1)] for x, y in icons]
    if icons:
        print(f'[*] 내 점과 비슷한 고정 아이콘 {len(icons)}개 — 처음 찾을 때 제외')


def main():
    ap = argparse.ArgumentParser(description='맵 프로필 셋업')
    ap.add_argument('map', help='맵 이름 (예: 죽은나무의숲4)')
    ap.add_argument('--name', action='store_true', help='캐릭 이름표 그림만 다시 잡기')
    args = ap.parse_args()
    name = args.map.strip()
    if not valid_map_name(name):
        print('맵 이름에 공백이나 \\ / : * ? " < > | 는 쓸 수 없어요')
        return 1

    win = GameWindow()
    if not win.find():
        print(f'게임 창("{C.GAME_WINDOW_TITLE}")을 못 찾았어요 — 게임을 켜고 다시 실행')
        return 1
    cap = Capture(win)
    print(f'게임 창: {win.describe()}  캡처={cap.probe()}')
    if args.name or not os.path.exists(NAME_PATH):
        if not select_name(win, cap):
            print('이름표 잡기 취소' + ('' if os.path.exists(NAME_PATH) else ' — 이름표 없이도 돌지만 캐릭 위치를 화면 가운데로 어림해요'))
        if args.name:
            return 0

    prof = MapProfile.load(name) if MapProfile.exists(name) else MapProfile(name)
    print(f'맵 "{name}" — {"기존 프로필 수정" if MapProfile.exists(name) else "새로 만들기"}')

    points = [dict(p) for p in prof.points]
    old_points = [dict(p) for p in prof.points]     # 정리 공격(clear) 같은 추가 설정 이어받기용
    sess = Session(prof, win, cap)
    choice = 'new'
    if sess.ref is not None and prof.minimap.get('ref_client'):
        choice = confirm_existing(sess)
        if choice is None:
            print('취소')
            return 0
    if choice == 'new':
        if points:
            print('[!] 기준 이미지를 새로 만들면 기존 경로 좌표가 어긋날 수 있어 경로를 비웁니다.')
        got = select_minimap(win, cap, prof)
        if got is None:
            print('취소')
            return 0
        ref, rect, dot, first_frame = got
        dot['ignore'] = []
        prof.data['no_up'] = []       # 기준 이미지가 바뀌면 예전 좌표는 무의미
        prof.save_ref(ref)
        prof.save_mask(None)
        prof.data['dot'] = dot
        prof.minimap.update({'ref_size': [ref.shape[1], ref.shape[0]],
                             'ref_client': [win.width, win.height],
                             'last_rect': list(rect), 'last_client': [win.width, win.height]})
        sess = Session(prof, win, cap)
        k = prof.k_for_scale(1.0)
        sess.mm = Minimap(rect, k, prof.dot, prof.tuning['near_radius'])
        points = []
        sess.mm.det.last = None
        frames = [(first_frame, sess.mm.det.find(first_frame))]
        sess.mm.det.last = None
        print(f'기준 이미지 저장: {prof.ref_path}  ({ref.shape[1]}x{ref.shape[0]}, 점 넓이 {dot.get("area")})')
    else:
        frames = []

    if not record_route(sess, prof, points, frames):
        if choice == 'new':
            prof.data['route']['points'] = []
            prof.save()
            print(f'경로 찍기는 취소 — 기준 이미지만 저장됨. 다시: python setup_map.py {name}')
        else:
            print('취소 (저장 안 함)')
        return 0

    update_static(prof, sess, frames, new_ref=(choice == 'new'))

    for i, p in enumerate(points):
        if i < len(old_points) and old_points[i].get('action') == p['action']:
            for key in ('clear', 'approach_tp', 'every', 'window', 'pass_zone', 'stay'):
                if old_points[i].get(key) and key not in p:
                    p[key] = old_points[i][key]
    prof.data['route']['points'] = points
    prof.save()
    print(f'\n저장: {prof.path}')
    for line in prof.summary_lines():
        print(f'  {line}')
    print('\n몹 색·크기(tuning.mob), 힐 반경 등은 위 JSON 파일 / config.py 에서 고칠 수 있어요.')
    print(f'실행:  python run.py {name}')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\n중단')
    finally:
        gui.close_all()
