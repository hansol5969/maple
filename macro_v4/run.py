"""메이플 월드 자동사냥 v4 (군집 사냥) — 실행.

  python run.py              저장된 맵 목록에서 골라 시작
  python run.py 죽은나무의숲4          그 맵 프로필로 시작
  python run.py 죽은나무의숲4 --yes    미니맵 확인 창 없이 바로 시작
  python run.py 죽은나무의숲4 --watch  사냥 없이 미니맵 인식만 실시간 확인 (해상도 바꾼 뒤 점검용)
  python run.py 죽은나무의숲4 --dry    키 입력 없이 판단 로그만 (관찰 모드 — 몹·캐릭 인식 확인용)

정지: Ctrl+F12 (어느 창에서든)   새 포탈 알림 끄기: Ctrl+F11
"""
import argparse
import atexit
import signal
import sys
import time

import cv2

import config as C
from core import alert
from core import gui
from core import inputs as io
from core import runtime as rt
from core.captcha import Captcha
from core.hotkeys import MOD_CONTROL, VK, HotkeyListener
from core.hunter import Hunter
from core.profiles import MapProfile
from core.screen import Capture, GameWindow
from core.session import Session, ref_overlay

WIN_NAME = 'macro_v4'


def pick_map(name):
    names = MapProfile.list_names()
    if name:
        if not MapProfile.exists(name):
            rt.log(f'[!] 맵 프로필 "{name}" 없음 → 먼저  python setup_map.py {name}')
            if names:
                rt.log(f'    있는 맵: {", ".join(names)}')
            return None
        return name
    if not names:
        rt.log('[!] 저장된 맵이 없습니다 → 먼저  python setup_map.py <맵이름>')
        return None
    print('\n저장된 맵:')
    for i, n in enumerate(names, 1):
        print(f'  {i}. {n}')
    try:
        s = input('번호 또는 이름 입력 > ').strip()
    except EOFError:
        return None
    if s.isdigit() and 1 <= int(s) <= len(names):
        return names[int(s) - 1]
    return s if s in names else None


def wait_for_window(win: GameWindow, sec: float = 15.0) -> bool:
    end = time.time() + sec
    told = False
    while time.time() < end:
        if win.find():
            return True
        if not told:
            rt.log(f'[*] "{C.GAME_WINDOW_TITLE}" 창을 찾는 중… (최소화돼 있으면 열어 주세요)')
            told = True
        time.sleep(0.5)
    return False


def preview_loop(sess: Session, watch: bool) -> bool:
    """미니맵 자동 찾기 결과 확인 창. True = 시작."""
    r = sess.locate_and_apply()
    route = sess.prof.route()
    no_up = sess.no_up_zones()
    full_shot = sess.cap.grab()
    gui.open_window(WIN_NAME)
    try:
        while True:
            ok = sess.mm is not None and r.ok(C.MINIMAP_MATCH_MIN)
            if ok:
                img = sess.mm.grab(sess.cap)
                pos = sess.mm.find_units(img)
                mm_vis = gui.minimap_view(img, sess.mm.k, route, pos, no_up=no_up)
                zone = route.floor_name(route.floor_of(pos[1])) if pos else None
                lines = [(f'[{sess.prof.name}] 미니맵 찾음 — 일치도 {r.score:.2f}, 배율 {r.scale:.3f}', gui.GREEN),
                         f'내 위치: {"안 보임" if pos is None else f"({pos[0]:.0f}, {pos[1]:.0f})  {zone}"}',
                         '찍은 구역 끝·로프 표시가 실제 위치와 맞는지 확인하세요.']
                lines += gui.LEGEND
                lines.append(('R=다시 찾기   Q/ESC=종료' if watch else
                              'Enter/Space=사냥 시작   R=다시 찾기   Q/ESC=종료', gui.YELLOW))
            else:
                mm_vis = None
                lines = [(f'[{sess.prof.name}] 미니맵을 못 찾았어요 (최고 일치도 {r.score:.2f})', gui.RED),
                         '게임에서 미니맵 창이 열려 있는지 확인하고 R 을 누르세요.',
                         f'계속 안 되면:  python setup_map.py {sess.prof.name}  로 기준 이미지를 다시 캡처',
                         ('R=다시 찾기   Q/ESC=종료', gui.YELLOW)]
            thumb, _ = gui.fit(ref_overlay(full_shot, r.rect if ok else None), 640, 360)
            canvas = gui.stack([gui.text_panel(lines, 640), mm_vis, thumb], 640)
            cv2.imshow(WIN_NAME, canvas)
            k = cv2.waitKey(80) & 0xFF
            if gui.window_closed(WIN_NAME) or k in (27, ord('q'), ord('Q')):
                return False
            if k in (ord('r'), ord('R')):
                sess.win.refresh()
                full_shot = sess.cap.grab()
                r = sess.locate_and_apply()
            if not watch and ok and k in (13, 32):
                return True
    finally:
        gui.close_all()


def main():
    ap = argparse.ArgumentParser(description='메이플 월드 자동사냥 v4 (군집 사냥)')
    ap.add_argument('map', nargs='?')
    ap.add_argument('--yes', action='store_true', help='미니맵 확인 창 생략')
    ap.add_argument('--watch', action='store_true', help='사냥 없이 미니맵 인식만 확인')
    ap.add_argument('--dry', action='store_true', help='키/마우스 입력 없이 판단만')
    args = ap.parse_args()

    log_path = rt.open_log('run')
    rt.log(f'[*] 로그: {log_path}')
    io.DRY_RUN = args.dry
    rt.WAIT_JITTER = C.TIMING_JITTER if C.RANDOMIZE_TIMING else 0.0
    atexit.register(io.release_everything)

    bad = io.unknown_keys([C.KEY_ATTACK, C.KEY_TELEPORT, C.KEY_JUMP, C.KEY_PET_FEED]
                          + [b[0] for b in (C.BUFFS if C.BUFF_ENABLED else [])]
                          + [sk[0] for sk in C.SKILLS])
    if bad:
        rt.log(f'[!] config.py 키 설정에 지원하지 않는 키: {bad}')
        return 1

    name = pick_map(args.map)
    if not name:
        return 1
    prof = MapProfile.load(name)
    probs = prof.problems()
    if args.dry:      # 관찰 모드는 사냥 구역 없이도 (몹·캐릭 인식 확인용)
        probs = [p for p in probs if not p.startswith('사냥 구역')]
    if probs:
        rt.log(f'[!] 맵 "{name}" 설정이 덜 됐어요: {", ".join(probs)}')
        rt.log(f'    →  python setup_map.py {name}')
        return 1

    win = GameWindow()
    if not wait_for_window(win):
        rt.log(f'[!] 게임 창을 못 찾음 (제목에 "{C.GAME_WINDOW_TITLE}" 포함된 창)')
        return 1
    cap = Capture(win)
    rt.log(f'[*] 게임 창 {win.describe()}  캡처={cap.probe()}')

    sess = Session(prof, win, cap)
    if args.yes and not args.watch:
        r = sess.locate_and_apply()
        if not r.ok(C.MINIMAP_MATCH_MIN):
            rt.log(f'[!] 미니맵 자동 찾기 실패 (일치도 {r.score:.2f}) — --yes 없이 실행해서 확인해 보세요')
            return 1
    else:
        if not preview_loop(sess, args.watch) or args.watch:
            rt.log('종료')
            return 0
    r = sess.result
    rt.log(f'[*] 미니맵 rect={r.rect} 배율={r.scale:.3f} 일치도={r.score:.2f} k={sess.k:.3f}')
    for line in prof.summary_lines():
        rt.log(f'    {line}')
    prof.save()  # 마지막으로 찾은 위치 기록 (참고용)

    captcha = Captcha(win, cap, pos_fn=sess.read)
    if not captcha.enabled:
        rt.log('[!] assets/lie_title.png 없음 — 거짓말 탐지기 감지 불가!')
    hunter = Hunter(sess, captcha)
    stopper = HotkeyListener([(MOD_CONTROL, VK['F12'], 'stop', lambda: rt.request_stop('Ctrl+F12')),
                              (MOD_CONTROL, VK['F11'], 'mute', hunter.portal_watch.mute)])
    stopper.start_and_wait()
    if stopper.failed:
        rt.log(f'[!] 단축키 등록 실패 {stopper.failed} — 정지가 안 되면 콘솔에서 Ctrl+C')
    else:
        # 사냥 중 엉뚱한 SIGINT 로 멈추는 일 방지 (정지는 Ctrl+F12)
        signal.signal(signal.SIGINT, lambda *_: rt.log('[*] Ctrl+C 무시 — 정지는 Ctrl+F12'))

    rt.log(f'[*] {C.START_DELAY_SEC:.0f}초 후 시작 — 정지: Ctrl+F12{"  (DRY 모드: 입력 안 보냄)" if args.dry else ""}')
    win.activate()
    if not rt.wait(C.START_DELAY_SEC):
        return 0
    try:
        hunter.run()
    except KeyboardInterrupt:
        rt.log('[*] 중단')
    finally:
        io.release_everything()
        stopper.stop()
        if rt.STOP_REASON and 'Ctrl+F12' not in rt.STOP_REASON:
            alert.say(C.ALERT_TEXT_STOP)      # 스스로 멈춘 경우만 음성으로 알림
        rt.log(f'정지됨{" — " + rt.STOP_REASON if rt.STOP_REASON else ""}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
