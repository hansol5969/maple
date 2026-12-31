"""이동/공격 동작 — 키 타이밍은 macro_red 에서 검증된 값 그대로."""
import time

import config as C
from . import inputs as io
from . import runtime as rt

LEFT, RIGHT = 'left', 'right'


def opposite(d: str) -> str:
    return RIGHT if d == LEFT else LEFT


def toward(dx: float) -> str:
    return LEFT if dx < 0 else RIGHT


def attack_tap() -> None:
    io.tap(C.KEY_ATTACK, C.ATTACK_DOWN_SEC)


def walk(d: str, sec: float) -> None:
    io.tap(d, sec)


def teleport(d: str) -> None:
    """방향 + 텔포. 끝에 공격 2번 — 텔포 직후 멈칫 줄이기."""
    io.held.release_all()
    io.key_down(d)
    rt.rsleep(0.12, 0.2)          # 게임이 방향을 인식할 시간
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.05, 0.2)
    io.key_up(C.KEY_TELEPORT)
    rt.rsleep(0.03, 0.2)
    io.key_up(d)
    attack_tap()
    attack_tap()


def jump_teleport(d: str) -> None:
    """끝 박힘 탈출 — 점프 + 공중 텔포."""
    io.held.release_all()
    io.key_down(d)
    rt.rsleep(0.06, 0.3)
    io.key_down(C.KEY_JUMP)
    rt.rsleep(0.06, 0.3)
    io.key_up(C.KEY_JUMP)
    rt.rsleep(0.12, 0.2)
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.05, 0.3)
    io.key_up(C.KEY_TELEPORT)
    io.key_up(d)
    attack_tap()
    attack_tap()


def drop_down() -> None:
    """아래 점프 (↓ + 점프). 공격 중이면 모션 끝날 때까지 잠깐 기다려야 안 씹힘."""
    io.held.release_all()
    rt.rsleep(0.15, 0.1)
    io.key_down('down')
    rt.rsleep(0.35, 0.05)
    io.key_down(C.KEY_JUMP)
    rt.rsleep(0.20, 0.05)
    io.key_up(C.KEY_JUMP)
    rt.rsleep(0.15, 0.1)
    io.key_up('down')               # 착지 후 공격은 사냥 루프가 착지 확인 뒤 한 번만 함


def down_teleport() -> None:
    """↓ + 텔포 — 아래 점프가 안 되는 발판용."""
    io.held.release_all()
    io.key_down('down')
    rt.rsleep(0.10, 0.2)
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.05, 0.2)
    io.key_up(C.KEY_TELEPORT)
    rt.rsleep(0.03, 0.2)
    io.key_up('down')               # 착지 후 공격은 사냥 루프가 착지 확인 뒤 한 번만 함


def up_teleport_safe() -> None:
    """맵 포탈 근처용 단발 위+텔포 — 위 키 총 ~0.1초 (포탈 진입은 ~0.3초 이상 눌러야 됨, macro_red 검증)."""
    io.held.release_all()
    io.key_down('up')
    rt.rsleep(0.070, 0.2)
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.030, 0.2)
    io.key_up('up')               # 텔포 키보다 위 키를 먼저 뗌 (위 키 총 ~0.1초 — 흔들어도 0.3초 안 넘음)
    rt.rsleep(0.020, 0.2)
    io.key_up(C.KEY_TELEPORT)


def up_teleport() -> None:
    """위 + 텔포 한 번 — 바로 윗층으로 (위 키 ~0.2초)."""
    io.held.release_all()
    io.key_down('up')
    rt.rsleep(0.10, 0.2)
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.05, 0.2)
    io.key_up(C.KEY_TELEPORT)
    rt.rsleep(0.03, 0.2)
    io.key_up('up')


def jump_up_teleport() -> None:
    """점프 + 공중에서 위+텔포 — 위+텔포만으로는 안 닿는 높은 윗층용 (위 키 ~0.15초)."""
    io.held.release_all()
    io.tap(C.KEY_JUMP, 0.06)
    rt.rsleep(0.10, 0.2)
    io.key_down('up')
    rt.rsleep(0.07, 0.2)
    io.key_down(C.KEY_TELEPORT)
    rt.rsleep(0.05, 0.2)
    io.key_up(C.KEY_TELEPORT)
    rt.rsleep(0.03, 0.2)
    io.key_up('up')


def enter_portal(sec: float = 0.45) -> None:
    """숨은 포탈 — 멈춘 상태에서 위 키를 잠깐 누르고 있기 (짧게 톡 치면 안 들어가짐)."""
    io.held.release_all()
    io.key_down('up')
    try:
        rt.wait(sec)
    finally:
        io.key_up('up')


def feed_pet(count: int = 3) -> None:
    io.held.release_all()
    rt.rsleep(0.25, 0.2)
    for i in range(count):
        io.tap(C.KEY_PET_FEED, 0.10)
        if i < count - 1:
            rt.rsleep(0.40, 0.2)
    rt.rsleep(0.20, 0.2)
