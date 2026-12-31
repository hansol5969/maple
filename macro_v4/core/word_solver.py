"""거짓말 탐지기 word(4글자 코드) 캡차 솔버 — word_captcha_solver.py 의 인식 알고리즘 이식본.

바뀐 점 (알고리즘은 그대로):
  - 별도 프로세스가 아니라 매크로 안에서 바로 호출 (시작 지연 없음)
  - 게임 클라이언트 영역만 캡처 → 보조 모니터/음수 좌표에서도 동작
  - lie_title 을 여러 배율로 찾음 → 해상도가 달라도 다이얼로그 위치 계산 가능

다이얼로그 구조: 위 정답박스(4글자) + 3×2 후보 버튼 + 오른쪽 아래 파란 '확인' 버튼.
오프라인 테스트:  python -m core.word_solver <다이얼로그 캡처.png> ...
"""
import os
import random
import time

import cv2
import numpy as np

from .templates import ScaledTemplate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHARS_DIR = os.path.join(ROOT, 'assets', 'word_chars')
LIE_TITLE_PATH = os.path.join(ROOT, 'assets', 'lie_title.png')

# 다이얼로그 내부 ROI 비율
ROIS = {
    'ans': (0.17, 0.18, 0.83, 0.32),
    'c1': (0.06, 0.33, 0.35, 0.45),
    'c2': (0.38, 0.33, 0.69, 0.45),
    'c3': (0.70, 0.33, 0.97, 0.45),
    'c4': (0.06, 0.46, 0.35, 0.57),
    'c5': (0.38, 0.46, 0.69, 0.57),
    'c6': (0.70, 0.46, 0.97, 0.57),
}
CELLS = ('c1', 'c2', 'c3', 'c4', 'c5', 'c6')
CONFIRM_REL = (0.7115, 0.5766, 0.9244, 0.6490)
LIE_TITLE_REL = (0.06, 0.065, 0.275, 0.115)
DIALOG_HW_RATIO = 1.045
DIALOG_MIN, DIALOG_MAX = 150, 1600

H_NORM = 20
MATCH_THRESHOLD = 0.45


# ---------- 다이얼로그 위치 ----------
def detect_selected_cell(scene, DL, DT, DW, DH):
    """파란 테두리(이미 선택된 셀) 검출 → (셀 이름, 파랑 비율) 또는 (None, 0)."""
    PAD = 0.025
    ratios = {}
    for cn in CELLS:
        rx0, ry0, rx1, ry1 = ROIS[cn]
        x0, y0, x1, y1 = roi_bbox(DL, DT, DW, DH, (rx0 - PAD, ry0 - PAD, rx1 + PAD, ry1 + PAD))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(scene.shape[1], x1), min(scene.shape[0], y1)
        if x1 <= x0 or y1 <= y0:
            continue
        cell = scene[y0:y1, x0:x1].astype(int)
        blueness = cell[:, :, 0] - cell[:, :, 2]
        ratios[cn] = float((blueness >= 25).sum()) / blueness.size
    if not ratios:
        return None, 0.0
    best = max(ratios, key=ratios.get)
    others = sorted([r for c, r in ratios.items() if c != best], reverse=True)
    second = others[0] if others else 0
    if ratios[best] > 0.015 and ratios[best] > second * 1.5:
        return best, ratios[best]
    return None, 0.0


def find_confirm_button(scene, scale: float = 1.0):
    """파란 둥근 '확인' 버튼 → (x0, y0, x1, y1, w, h) 또는 None."""
    b, g, r = scene[:, :, 0], scene[:, :, 1], scene[:, :, 2]
    mask = ((r < 150) & (g < 180) & (b > 180)).astype(np.uint8) * 255
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    s = max(0.3, scale)
    best = None
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if a < 300 * s * s or w < 40 * s or h < 18 * s:
            continue
        if not (1.5 <= w / h <= 5.0):
            continue
        if best is None or a > best[6]:
            best = (int(x), int(y), int(x + w - 1), int(y + h - 1), int(w), int(h), int(a))
    return best[:6] if best else None


def derive_dialog(confirm_box):
    cx0, cy0, _cx1, _cy1, cw, ch = confirm_box
    rx0, ry0, rx1, ry1 = CONFIRM_REL
    DW = cw / (rx1 - rx0)
    DH = ch / (ry1 - ry0)
    return int(round(cx0 - DW * rx0)), int(round(cy0 - DH * ry0)), int(round(DW)), int(round(DH))


def derive_dialog_from_lie(lie_box):
    lx, ly, lw, _lh = lie_box[:4]
    rx0, ry0, rx1, _ry1 = LIE_TITLE_REL
    DW = lw / (rx1 - rx0)
    DH = DW * DIALOG_HW_RATIO
    return int(round(lx - DW * rx0)), int(round(ly - DH * ry0)), int(round(DW)), int(round(DH))


def dialog_is_sane(DW, DH) -> bool:
    return DIALOG_MIN <= DW <= DIALOG_MAX and DIALOG_MIN <= DH <= DIALOG_MAX


def roi_bbox(DL, DT, DW, DH, rel):
    rx0, ry0, rx1, ry1 = rel
    return (int(DL + DW * rx0), int(DT + DH * ry0), int(DL + DW * rx1), int(DT + DH * ry1))


# ---------- 글자 추출/매칭 (원본 그대로) ----------
def extract_text_norm(roi_gray):
    dark = roi_gray < 200
    ys = np.where(dark.any(axis=1))[0]
    xs = np.where(dark.any(axis=0))[0]
    if len(ys) == 0 or len(xs) == 0:
        return None
    text = roi_gray[int(ys.min()):int(ys.max()) + 1, int(xs.min()):int(xs.max()) + 1]
    h = text.shape[0]
    if h < 4:
        return None
    new_w = max(8, int(round(text.shape[1] * H_NORM / h)))
    return cv2.resize(text, (new_w, H_NORM), interpolation=cv2.INTER_AREA)


def split_text_to_glyphs(text, n=4):
    dark = text < 200
    col_count = dark.sum(axis=0).astype(float)
    xs = np.where(col_count >= 1)[0]
    if len(xs) == 0:
        return [None] * n
    tx0, tx1 = int(xs.min()), int(xs.max())
    sub = col_count[tx0:tx1 + 1]
    L = len(sub)
    if L < n * 3:
        return [None] * n
    valley_thr = max(1.0, float(sub.max()) * 0.20)
    is_valley = sub < valley_thr
    groups, in_v, vs = [], False, 0
    for i in range(L):
        if is_valley[i] and not in_v:
            in_v, vs = True, i
        elif not is_valley[i] and in_v:
            in_v = False
            groups.append((vs, i - 1))
    if in_v:
        groups.append((vs, L - 1))
    while groups and groups[0][0] == 0:
        groups.pop(0)
    while groups and groups[-1][1] == L - 1:
        groups.pop()
    if len(groups) >= n - 1:
        groups.sort(key=lambda g: -(g[1] - g[0]))
        chosen = sorted(groups[:n - 1], key=lambda g: g[0])
        splits = [tx0 + (g[0] + g[1]) // 2 for g in chosen]
    else:
        splits = []
        for k in range(1, n):
            center = int(L * k / n)
            win = max(2, int(L / (n * 2)))
            lo, hi = max(0, center - win), min(L - 1, center + win)
            splits.append(tx0 + lo + int(np.argmin(sub[lo:hi + 1])))
    bounds = [tx0] + splits + [tx1 + 1]
    glyphs = []
    for i in range(n):
        seg = text[:, bounds[i]:bounds[i + 1]]
        cxs = np.where((seg < 200).any(axis=0))[0]
        if len(cxs) == 0:
            glyphs.append(None)
            continue
        glyph = seg[:, int(cxs.min()):int(cxs.max()) + 1]
        rys = np.where((glyph < 200).any(axis=1))[0]
        if len(rys) > 0:
            glyph = glyph[int(rys.min()):int(rys.max()) + 1]
        gh = glyph.shape[0]
        if gh != H_NORM:
            new_w = max(3, int(round(glyph.shape[1] * H_NORM / gh)))
            glyph = cv2.resize(glyph, (new_w, H_NORM), interpolation=cv2.INTER_AREA)
        glyphs.append(glyph)
    return glyphs


def to_binary(text):
    _, binary = cv2.threshold(text, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary


def match_cells_to_ans(ans_text, cell_texts: dict) -> dict:
    """정답 글자 4개 ↔ 각 셀 글자 4개를 같은 자리끼리 비교한 평균 점수."""
    ans_bin = [to_binary(g) if g is not None else None for g in split_text_to_glyphs(ans_text, 4)]
    scores = {}
    for cn, ct in cell_texts.items():
        if ct is None:
            scores[cn] = -1.0
            continue
        per = []
        for ag, cg in zip(ans_bin, split_text_to_glyphs(ct, 4)):
            if ag is None or cg is None:
                continue
            cb = to_binary(cg)
            if ag.shape[0] != cb.shape[0]:
                continue
            small, large = (ag, cb) if ag.shape[1] <= cb.shape[1] else (cb, ag)
            res = cv2.matchTemplate(large, small, cv2.TM_CCOEFF_NORMED)
            per.append(float(res.max()))
        scores[cn] = sum(per) / len(per) if per else -1.0
    return scores


def recognize_code_36(roi_gray, templates: dict):
    """36 글자 템플릿으로 코드 읽기 (로그용)."""
    text = extract_text_norm(roi_gray)
    if text is None:
        return '????'
    W = text.shape[1]
    maps = {}
    for ch, tpl in templates.items():
        if W >= tpl.shape[1]:
            maps[ch] = cv2.matchTemplate(text, tpl, cv2.TM_CCOEFF_NORMED)[0]
    code = ''
    gw = W / 4.0
    for k in range(4):
        cx = int(gw * k)
        slop = max(3, int(gw * 0.35))
        best_ch, best_sc = '?', -1.0
        for ch, sc in maps.items():
            lo, hi = max(0, cx - slop), min(len(sc) - 1, cx + slop)
            if lo > hi:
                continue
            v = float(np.max(sc[lo:hi + 1]))
            if v > best_sc:
                best_sc, best_ch = v, ch
        code += best_ch if best_sc >= MATCH_THRESHOLD else '?'
    return code


class WordSolver:
    def __init__(self, log=print):
        self.log = log
        self.templates = {}
        self.lie = ScaledTemplate(LIE_TITLE_PATH, 1100, 'lie')
        if os.path.isdir(CHARS_DIR):
            for fname in sorted(os.listdir(CHARS_DIR)):
                ch = fname[:-4]
                if not fname.endswith('.png') or len(ch) != 1:
                    continue
                img = cv2.imread(os.path.join(CHARS_DIR, fname), cv2.IMREAD_GRAYSCALE)
                if img is not None and img.shape[0] == H_NORM:
                    self.templates[ch] = img

    @property
    def ok(self) -> bool:
        return bool(self.templates)

    def analyze(self, scene, lie_box=None, ui_scale: float = 1.0):
        """scene(클라이언트 BGR) → {'target', 'click', 'confirm', 'ans', 'scores'} 또는 None.
        lie_box: 이미 찾은 lie_title 위치 (x, y, w, h) — 없으면 여러 배율로 직접 찾음."""
        log = self.log
        DL = DT = DW = DH = None
        if lie_box is None:
            v, box, s = self.lie.match(scene, wide=True)
            if box is not None and v >= 0.5:
                lie_box = box
                log(f'[word] lie_title 찾음 score={v:.2f} 배율={s:.2f}')
        if lie_box is not None:
            DL, DT, DW, DH = derive_dialog_from_lie(lie_box)
            if not dialog_is_sane(DW, DH):
                log(f'[word] lie_title 기준 다이얼로그 크기 비정상 {DW}x{DH} → 무시')
                DL = None
        cb = None
        if DL is None:
            cb = find_confirm_button(scene, ui_scale)
            if cb is None:
                log('[word] lie_title / 확인 버튼 둘 다 못 찾음 — word 캡차가 아닐 수 있음')
                return None
            DL, DT, DW, DH = derive_dialog(cb)
            if not dialog_is_sane(DW, DH):
                log(f'[word] 확인 버튼 기준 다이얼로그 크기 비정상 {DW}x{DH}')
                return None
        log(f'[word] 다이얼로그 ({DL},{DT}) {DW}x{DH}')

        if cb is None:
            sx0, sy0 = max(0, DL), max(0, DT)
            sx1, sy1 = min(scene.shape[1], DL + DW), min(scene.shape[0], DT + DH)
            sub_cb = find_confirm_button(scene[sy0:sy1, sx0:sx1], DW / 503.0)
            if sub_cb is None:
                log('[word] 다이얼로그 안에서 확인 버튼 못 찾음')
                return None
            cb = (sub_cb[0] + sx0, sub_cb[1] + sy0, sub_cb[2] + sx0, sub_cb[3] + sy0,
                  sub_cb[4], sub_cb[5])
        cx0, cy0, cx1, cy1 = cb[:4]

        gray = cv2.cvtColor(scene, cv2.COLOR_BGR2GRAY)
        grays, texts = {}, {}
        for name, rel in ROIS.items():
            x0, y0, x1, y1 = roi_bbox(DL, DT, DW, DH, rel)
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(gray.shape[1], x1), min(gray.shape[0], y1)
            roi = gray[y0:y1, x0:x1]
            grays[name] = roi
            texts[name] = extract_text_norm(roi) if roi.size else None
        ans_code = recognize_code_36(grays['ans'], self.templates)
        if texts['ans'] is None:
            log('[word] 정답 글자 추출 실패')
            return None
        scores = match_cells_to_ans(texts['ans'], {c: texts[c] for c in CELLS})
        log(f'[word] 정답≈{ans_code}  ' + ' '.join(f'{c}={scores[c]:.2f}' for c in CELLS))

        target = max(scores, key=scores.get)
        best = scores[target]
        second = max([s for c, s in scores.items() if c != target] or [-1.0])
        gap = best - second
        if not (gap >= 0.2 and best >= 0.3):
            sel, blue = detect_selected_cell(scene, DL, DT, DW, DH)
            if sel and sel != target:
                log(f'[word] 매칭 약함(gap={gap:.2f}) → 이미 선택된 셀 {sel} 사용 (blue={blue:.3f})')
                target = sel
            elif not sel and best < 0.3:
                log(f'[word] 점수 낮음 {best:.2f} — 정답 식별 실패')
                return None
        x0, y0, x1, y1 = roi_bbox(DL, DT, DW, DH, ROIS[target])
        return {
            'target': target, 'ans': ans_code, 'scores': scores,
            'click': ((x0 + x1) // 2, (y0 + y1) // 2),
            'confirm': ((cx0 + cx1) // 2, (cy0 + cy1) // 2),
            'dialog': (DL, DT, DW, DH),
        }

    def solve(self, scene, click_fn, lie_box=None, ui_scale: float = 1.0) -> bool:
        """찾아서 클릭까지. click_fn(x, y) 는 scene 좌표를 받음."""
        r = self.analyze(scene, lie_box, ui_scale)
        if r is None:
            return False
        self.log(f"[word] 클릭 {r['target']} ({r['ans']}) → 확인")
        click_fn(*r['click'])
        time.sleep(random.uniform(0.4, 0.7))
        click_fn(*r['confirm'])
        time.sleep(0.8)
        return True


if __name__ == '__main__':
    import sys
    solver = WordSolver()
    print(f'글자 템플릿 {len(solver.templates)}개')
    for path in sys.argv[1:]:
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        print(f'\n== {path} {img.shape if img is not None else None}')
        if img is not None:
            res = solver.analyze(img)
            print('→', None if res is None else (res['target'], res['ans'], res['click']))
