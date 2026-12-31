"""假想实验 / 长期课题的纯视觉识别与决策辅助。只读 1920x1080 画面，不发任何输入。"""
from dataclasses import dataclass, field
from math import isfinite
from numbers import Real
import re
from unicodedata import normalize

import cv2
import numpy as np

from src.daily_flow import battle_mode
from src.daily_flow.key_vision import f_prompt, hud_key
from src.daily_flow.loading import loading_percent
from src.daily_flow.modules import hotel_free
from src.daily_flow.ocr import read_region_words as _read_words

TITLE = '假想实验'
LONGTERM = '长期课题'
BRAINSTORM = '头脑风暴'
TODO_TITLE = '待办事项'
DEEP_REWARD = '深层奖励'
START_CHALLENGE = '开始挑战'
FAST_TRAVEL = '快速移动'

PAGE_WORLD = 'world'
PAGE_MENU = 'menu'
PAGE_TODO = 'todo'
PAGE_MAP_CARD = 'map_card'
PAGE_DESK_PROMPT = 'desk_prompt'
PAGE_LOBBY = 'lobby'
PAGE_PREP = 'prep'
PAGE_ARENA = 'arena'
PAGE_HOURGLASS = 'hourglass_prompt'
PAGE_SETTLE_WIN = 'settlement_win'
PAGE_SETTLE_FAIL = 'settlement_fail'
PAGE_DEEP_REWARD = 'deep_reward'
PAGE_REWARD_GOT = 'reward_got'
PAGE_LOADING = 'loading'
PAGE_UNKNOWN = 'unknown'

TWO_TEAM_KEYWORDS = ('黑箱', '队伍一', '队伍二', '队伍1', '队伍2', '一队', '二队', '第一队', '第二队', '上半', '下半',
                     '搭档2', '搭档二')
DESK_TOP_ROW_Y = (492, 554)
DESK_BOT_ROW_Y = (569, 631)
LOBBY_REWARD_POS = (210, 955)
LOBBY_DOT_BOX = (265, 925, 315, 965)  # 实机红点 x=282..294, y=937..949, count=139
DEEP_REWARD_BACK = (1845, 61)
MENU_TODO_BOX = (501, 445, 835, 635)
TODO_TAB_BAR = (240, 190, 1680, 280)
TODO_SIBLINGS = ('城中漫游', '历练', '希尔伯特旅馆', '作战范式')
LOBBY_CARD_X_STEP = 238
LOBBY_CARD_DEFAULT_CENTERS = (255, 495, 735, 960, 1200, 1435, 1675)

_STAGE_LONGTERM = re.compile(r'长期课题[·・.\s-]*(?<!\d)(10|[1-9])(?!\d)')
_STAGE_HYPOTHESIS = re.compile(r'第(?<!\d)(10|[1-9])(?!\d)假说')


@dataclass(frozen=True)
class View:
    page: str
    detail: str = ''
    stage: int | None = None
    point: tuple[int, int] | None = None
    buttons: dict[str, tuple[int, int]] = field(default_factory=dict)
    selected_target: bool = False
    dot: bool = False
    two_team: bool = False


def _frame_ok(frame, *, require_1080p=False):
    shape = getattr(frame, 'shape', ())
    if len(shape) != 3 or shape[2] < 3:
        return False
    if require_1080p and tuple(shape[:2]) != (1080, 1920):
        return False
    return True


def _finite(*values):
    return all(isinstance(v, Real) and not isinstance(v, bool) and isfinite(v) for v in values)


def norm_text(text: str) -> str:
    """NFKC 归一化并去掉所有空白。"""
    if not isinstance(text, str):
        return ''
    return ''.join(normalize('NFKC', text).split())


def ocr_boxes(frame, task, left=0, top=0, right=1920, bottom=1080, *, threshold=0.80):
    """区域 OCR，返回整帧坐标下的 [(规范文本, (cx, cy), (x1, y1, x2, y2))]。"""
    if not _frame_ok(frame) or task is None:
        return []
    ocr = getattr(task, 'ocr', None)
    if not callable(ocr):
        return []
    try:
        boxes = ocr(
            frame=frame[:, :, :3],
            x=left / 1920,
            y=top / 1080,
            to_x=right / 1920,
            to_y=bottom / 1080,
            threshold=threshold,
        )
    except Exception:
        return []
    out = []
    for word in boxes or ():
        raw_name = getattr(word, 'name', None)
        if not isinstance(raw_name, str):
            continue
        name = norm_text(raw_name)
        if not name:
            continue
        values = tuple(getattr(word, key, None) for key in ('x', 'y', 'width', 'height'))
        if _finite(*values):
            x, y, w, h = (float(v) for v in values)
            cx, cy = round(x + w / 2), round(y + h / 2)
            bbox = (round(x), round(y), round(x + w), round(y + h))
        else:
            center = getattr(word, 'center', None)
            if not callable(center):
                continue
            try:
                cx, cy = center()
            except (TypeError, ValueError):
                continue
            if not _finite(cx, cy):
                continue
            cx, cy = round(cx), round(cy)
            bbox = (cx, cy, cx, cy)
        out.append((name, (int(cx), int(cy)), tuple(int(v) for v in bbox)))
    return out


def parse_stage_number(text: str) -> int | None:
    """从「长期课题·3」或「第3假说」读取 1..10，不误匹配 11 或 100。"""
    if not isinstance(text, str):
        return None
    normalized = norm_text(text)
    for pattern in (_STAGE_LONGTERM, _STAGE_HYPOTHESIS):
        match = pattern.search(normalized)
        if match:
            value = int(match.group(1))
            if 1 <= value <= 10:
                return value
    return None


def is_two_team_prep(texts) -> bool:
    """准备页是否出现双队伍/黑箱/搭档2 或两行调整反应釜等两队阵容提示。"""
    if texts is None:
        return False
    if isinstance(texts, str):
        texts = (texts,)
    reactor_rows = 0
    for text in texts:
        if not isinstance(text, str):
            continue
        normalized = norm_text(text)
        if any(keyword in normalized for keyword in TWO_TEAM_KEYWORDS):
            return True
        if '调整反应釜' in normalized:
            reactor_rows += 1
            if reactor_rows >= 2:
                return True
    return False


def _wings(x1, y1, x2, y2):
    width = x2 - x1
    if width <= 0 or y2 <= y1:
        return None
    if width >= 100:
        left = (x1 + 10, x1 + 50)
        right = (x2 - 50, x2 - 10)
    else:
        pad = max(1, int(round(width * 0.07)))
        strip = max(1, int(round(width * 0.28)))
        left = (x1 + pad, x1 + pad + strip)
        right = (x2 - pad - strip, x2 - pad)
    return left, right


def is_gold_button(frame, x1, y1, x2, y2, *, min_channel=135.0, min_rg_diff=12.0) -> bool:
    """按钮左右两翼是否同时亮金。深底/灰底按钮的通道值只有 2..33，亮金在 142..242。"""
    if not _frame_ok(frame) or not _finite(x1, y1, x2, y2):
        return False
    height, width = frame.shape[:2]
    xa, xb = max(0, int(round(x1))), min(width, int(round(x2)))
    ya, yb = max(0, int(round(y1))), min(height, int(round(y2)))
    wings = _wings(xa, ya, xb, yb)
    if wings is None:
        return False
    rg_diffs = []
    for wx1, wx2 in wings:
        wx1, wx2 = max(0, wx1), min(width, wx2)
        if wx2 <= wx1 or yb <= ya:
            return False
        patch = frame[ya:yb, wx1:wx2, :3]
        if patch.size == 0:
            return False
        if float(patch.min(axis=2).mean()) < min_channel:
            return False
        blue = float(patch[:, :, 0].mean())
        red = float(patch[:, :, 2].mean())
        rg_diffs.append(red - blue)
    # 金色按钮带白金高光扫光，单侧可能暂时偏白（R-B≈4.9），但不能偏冷蓝，且双翼平均仍须呈暖金。
    return min(rg_diffs) >= -2.0 and (sum(rg_diffs) / len(rg_diffs)) >= min_rg_diff


def is_desk_option_selected(frame, y1, y2, *, x1=1010, x2=1320) -> bool:
    """书桌双选项里文字在 y1..y2 的那一行是否被选中：选中行上下各有一条金边。"""
    if not _frame_ok(frame) or not _finite(x1, y1, x2, y2):
        return False
    height, width = frame.shape[:2]
    xa, xb = max(0, int(round(x1))), min(width, int(round(x2)))
    bands = []
    for a, b in ((int(round(y1)) - 4, int(round(y1)) + 8),
                 (int(round(y2)) - 8, int(round(y2)) + 4)):
        a, b = max(0, a), min(height, b)
        if b > a and xb > xa:
            bands.append(frame[a:b, xa:xb, :3])
    if not bands:
        return False
    pixels = np.concatenate([band.reshape(-1, 3) for band in bands], axis=0).astype(np.int16)
    blue, green, red = pixels[:, 0], pixels[:, 1], pixels[:, 2]
    gold_frac = float(((red > 130) & (green > 110) & (red - blue > 30)).mean())
    bright_frac = float((pixels.min(axis=1) > 100).mean())
    return gold_frac >= 0.08 and bright_frac >= 0.06


def find_desk_options(boxes):
    """书桌选项区：返回 (假想实验行 bbox, 是否还有调查等另一行选项)。"""
    if not boxes:
        return None, False
    parsed = []
    for item in boxes:
        try:
            text, (cx, cy), bbox = item
        except (TypeError, ValueError):
            continue
        if not isinstance(text, str):
            continue
        try:
            coords = tuple(float(v) for v in (cx, cy, *bbox))
        except (TypeError, ValueError):
            continue
        if len(coords) != 6 or not all(isfinite(v) for v in coords):
            continue
        parsed.append((text, coords[0], coords[1], tuple(int(round(v)) for v in coords[2:])))
    targets = [p for p in parsed
               if p[0] == TITLE and 460 <= p[2] <= 660 and 980 <= p[1] <= 1380]
    if len(targets) != 1:
        return None, False
    _, _, tcy, tbbox = targets[0]
    has_other = False
    for ptext, pcx, pcy, _ in parsed:
        if not ptext or ptext == TITLE:
            continue
        if '调查' in ptext and 440 <= pcy <= 680 and 960 <= pcx <= 1400:
            has_other = True
            break
        if 440 <= pcy <= 680 and 960 <= pcx <= 1400 and abs(pcy - tcy) >= 20:
            has_other = True
            break
    return tbbox, has_other


def find_todo_tab(boxes):
    """在待办事项页签栏定位唯一的「假想实验」页签，并要求至少一个同行页签交叉核验。"""
    if not boxes:
        return None
    x1, y1, x2, y2 = TODO_TAB_BAR
    tabs = []
    siblings = set()
    for item in boxes:
        try:
            text, (cx, cy), _ = item
        except (TypeError, ValueError):
            continue
        if not isinstance(text, str) or not _finite(cx, cy):
            continue
        cx_f, cy_f = float(cx), float(cy)
        if not (x1 + 40 <= cx_f <= x2 - 40 and y1 + 10 <= cy_f <= y2 - 12):
            continue
        if text == TITLE or (text.endswith(TITLE) and len(text) <= 6):
            tabs.append((int(round(cx_f)), int(round(cy_f))))
        elif any(text == sibling or (text.endswith(sibling) and len(text) <= len(sibling) + 2)
                 for sibling in TODO_SIBLINGS):
            siblings.add(text)
    if len(tabs) == 1 and siblings:
        return tabs[0]
    return None


def tab_is_selected(frame, center) -> bool:
    """页签亮白底选中态，与 hotel_entry._tab_is_selected 同源。"""
    if not _frame_ok(frame) or center is None:
        return False
    try:
        cx, cy = center
    except (TypeError, ValueError):
        return False
    if not _finite(cx, cy):
        return False
    cx, cy = int(round(cx)), int(round(cy))
    height, width = frame.shape[:2]
    xa, xb = max(0, cx - 85), min(width, cx + 85)
    ya, yb = max(0, cy - 20), min(height, cy + 20)
    patch = frame[ya:yb, xa:xb, :3]
    if patch.size == 0:
        return False
    return float((patch.min(axis=2) > 155).mean()) >= 0.35


def find_todo_card_go(boxes):
    """严格定位「长期课题」卡片右侧的「前往」按钮，避开上方的「头脑风暴」。"""
    if not boxes:
        return None
    longterms, storms, gos = [], [], []
    for item in boxes:
        try:
            text, (cx, cy), _ = item
        except (TypeError, ValueError):
            continue
        if not isinstance(text, str) or not _finite(cx, cy):
            continue
        cx_f, cy_f = float(cx), float(cy)
        if text == LONGTERM and 520 <= cx_f <= 1150 and 520 <= cy_f <= 680:
            longterms.append((int(round(cx_f)), int(round(cy_f))))
        elif text == BRAINSTORM and 520 <= cx_f <= 1150:
            storms.append((int(round(cx_f)), int(round(cy_f))))
        elif text == '前往' and 1400 <= cx_f <= 1740:
            gos.append((int(round(cx_f)), int(round(cy_f))))
    if len(longterms) != 1:
        return None
    _, ly = longterms[0]
    if any(ly - 20 <= sy <= ly + 160 for _, sy in storms):
        return None
    matching = [go for go in gos if ly - 20 <= go[1] <= ly + 160]
    if len(matching) != 1:
        return None
    return matching[0]


def has_deep_reward_dot(frame) -> bool:
    """大厅深层奖励入口的红点徽章。"""
    if not _frame_ok(frame):
        return False
    height, width = frame.shape[:2]
    x1, y1, x2, y2 = LOBBY_DOT_BOX
    xa, xb = max(0, x1), min(width, x2)
    ya, yb = max(0, y1), min(height, y2)
    if xb <= xa or yb <= ya:
        return False
    red = cv2.inRange(frame[ya:yb, xa:xb, :3], (0, 0, 175), (120, 135, 255))
    if cv2.countNonZero(red) < 10:
        return False
    blobs = cv2.connectedComponentsWithStats(red)[2][1:]
    return sum(8 <= bw <= 22 and 8 <= bh <= 22 and area >= 0.50 * bw * bh
               for _, _, bw, bh, area in blobs) == 1


def find_lobby_card_centers(frame):
    """动态检测大厅可见卡片的水平中心，免疫滚动停靠位置偏移（实测宽 147px）。"""
    if not _frame_ok(frame):
        return []
    height, _ = frame.shape[:2]
    if height < 600:
        return []
    band = frame[565:600, :, :3].mean(axis=(0, 2))
    cols = np.where(band > 80)[0]
    if cols.size == 0:
        return []
    centers = []
    splits = np.where(np.diff(cols) > 8)[0] + 1
    for group in np.split(cols, splits):
        width_px = int(group[-1] - group[0])
        if 100 <= width_px <= 210:
            centers.append(int((group[0] + group[-1]) // 2))
    return centers


def find_lobby_unlocked_cards(frame):
    """大厅可见卡片里，锁图标较平、星位较暗的未满星/0 星已解锁卡片。

    动态扫描卡片水平中心，自动跳过带亮金 3 星的已通关卡片与带锁卡片。
    调用方仍应点击候选卡片进入准备页核对 stage。"""
    if not _frame_ok(frame):
        return []
    height, width = frame.shape[:2]
    found = []
    for cx in find_lobby_card_centers(frame):
        xa, xb = max(0, cx - 20), min(width, cx + 20)
        ya, yb = max(0, 600), min(height, 628)
        lock = frame[ya:yb, xa:xb, :3]
        sxa, sxb = max(0, cx - 55), min(width, cx + 55)
        sya, syb = max(0, 640), min(height, 685)
        stars = frame[sya:syb, sxa:sxb, :3]
        if lock.size == 0 or stars.size == 0:
            continue
        lock_std = float(lock.std())
        dark_star_frac = float((stars.max(axis=2) < 60).mean())
        if lock_std < 26.0 and dark_star_frac >= 0.12:
            found.append((cx, 530))
    return found


def find_deep_reward_claim(frame, boxes):
    """深层奖励面板里最上方可领取的「领取」按钮；未启用行只有 25..33 的暗色。"""
    if not _frame_ok(frame) or not boxes:
        return None
    candidates = []
    for item in boxes:
        try:
            text, (cx, cy), _ = item
        except (TypeError, ValueError):
            continue
        if not isinstance(text, str) or text != '领取' or not _finite(cx, cy):
            continue
        cx_f, cy_f = float(cx), float(cy)
        if 350 <= cx_f <= 590:
            candidates.append((cy_f, int(round(cx_f)), int(round(cy_f))))
    for _, cx, cy in sorted(candidates):
        if is_gold_button(frame, 400, cy - 16, 540, cy + 16, min_channel=105.0, min_rg_diff=12.0):
            return (470, cy)
    return None


def is_reward_got(frame, task) -> bool:
    """「已获得」弹窗，复用 hotel_free.received 的标题金色与底部提示核对。"""
    if task is None or not _frame_ok(frame, require_1080p=True):
        return False
    try:
        return bool(hotel_free.received(frame, task))
    except Exception:
        return False


def _text(frame, task, box):
    if task is None or not _frame_ok(frame):
        return ''
    try:
        return ''.join(_read_words(frame, task, *box))
    except Exception:
        return ''


def _loading_percent(frame, task):
    try:
        return loading_percent(frame, task)
    except Exception:
        return None


def _features(task):
    return getattr(getattr(task, 'executor', None), 'feature_set', None)


def classify_page(frame, task, hit=None) -> View:
    """识别当前 1920x1080 画面属于假想实验的哪一页，并给出可点击位置。"""
    shape = getattr(frame, 'shape', ())
    if frame is None or len(shape) != 3 or tuple(shape[:2]) != (1080, 1920) or shape[2] < 3:
        return View(PAGE_UNKNOWN, '画面尺寸无效')

    if is_reward_got(frame, task):
        return View(PAGE_REWARD_GOT, '已获得')

    top_left = _text(frame, task, (90, 22, 290, 98))

    if '累计获得' in top_left and (LONGTERM in top_left or hotel_free._button(frame) == 'back'):
        boxes = ocr_boxes(frame, task, 340, 100, 600, 1040)
        return View(PAGE_DEEP_REWARD, point=find_deep_reward_claim(frame, boxes))

    if TITLE in top_left and LONGTERM in top_left:
        if START_CHALLENGE in _text(frame, task, (1550, 940, 1870, 1040)):
            stage = parse_stage_number(top_left)
            point = (1735, 990) if is_gold_button(frame, 1610, 970, 1860, 1010, min_channel=105.0) else None
            words = [text for text, _, _ in ocr_boxes(frame, task, 550, 100, 1860, 940)]
            return View(PAGE_PREP, stage=stage, point=point, two_team=is_two_team_prep(words))
        return View(PAGE_LOBBY, dot=has_deep_reward_dot(frame))

    if TODO_TITLE in top_left:
        tab = find_todo_tab(ocr_boxes(frame, task, *TODO_TAB_BAR))
        if TITLE in top_left and tab is not None and tab_is_selected(frame, tab):
            point = find_todo_card_go(ocr_boxes(frame, task, 240, 280, 1740, 860))
            return View(PAGE_TODO, point=point, selected_target=True)
        return View(PAGE_TODO, point=tab, selected_target=False)

    banner = _text(frame, task, (760, 190, 1160, 380))
    if '挑战成功' in banner or '挑战失败' in banner:
        button_boxes = ocr_boxes(frame, task, 450, 930, 1480, 1060)
        buttons = {}
        for label in ('暂时离开', '重新挑战', '继续挑战'):
            matches = [(cx, cy) for text, (cx, cy), _ in button_boxes if text == label]
            if len(matches) == 1:
                buttons[label] = matches[0]
        if '挑战成功' in banner:
            cont = buttons.get('继续挑战')
            gold = bool(cont and is_gold_button(frame, 1170, 965, 1430, 1010, min_channel=105.0))
            return View(PAGE_SETTLE_WIN, buttons=buttons, point=cont, selected_target=gold)
        return View(PAGE_SETTLE_FAIL, buttons=buttons)

    if TITLE in _text(frame, task, (1360, 20, 1750, 100)):
        moves = [(cx, cy) for text, (cx, cy), _ in ocr_boxes(frame, task, 1480, 940, 1760, 1030)
                 if FAST_TRAVEL in text]
        if len(moves) == 1:
            return View(PAGE_MAP_CARD, point=moves[0])

    left_panel = _text(frame, task, (40, 230, 340, 360))
    if '开启历练' in left_panel and LONGTERM in left_panel:
        stage = parse_stage_number(left_panel)
        interaction = _text(frame, task, (1050, 537, 1300, 590))
        if interaction == '开启战斗' and (f_prompt(frame) or _text(frame, task, (913, 533, 983, 599)) == 'F'):
            return View(PAGE_HOURGLASS, stage=stage)
        return View(PAGE_ARENA, stage=stage)

    key_f = f_prompt(frame)
    desk_boxes = None
    if key_f:
        desk_boxes = ocr_boxes(frame, task, 960, 440, 1400, 680)
    elif _text(frame, task, (1000, 140, 1340, 270)):
        desk_boxes = ocr_boxes(frame, task, 960, 440, 1400, 680)
    if desk_boxes is not None:
        target_bbox, has_other = find_desk_options(desk_boxes)
        if target_bbox is not None and (key_f or _text(frame, task, (900, 490, 990, 620)) == 'F'):
            bx1, by1, bx2, by2 = target_bbox
            tcy = (by1 + by2) / 2
            selected = is_desk_option_selected(frame, round(tcy - 31), round(tcy + 31))
            return View(PAGE_DESK_PROMPT,
                        detail='dual' if has_other else 'single',
                        point=((bx1 + bx2) // 2, round(tcy)),
                        selected_target=selected)

    if TITLE in _text(frame, task, (20, 910, 400, 990)):
        if _loading_percent(frame, task) or '思维空间' in _text(frame, task, (20, 940, 900, 1040)):
            return View(PAGE_LOADING)

    if callable(hit):
        menu_context = bool(
            hit('menu_anchor', 250, 255, 475, 355, threshold=.84)
            or hit('menu_label', 490, 568, 632, 644, threshold=.82)
            or _text(frame, task, (402, 582, 502, 622)) == '城中动向')
        if menu_context:
            matches = [center for text, center, _ in ocr_boxes(frame, task, *MENU_TODO_BOX)
                       if text == TODO_TITLE]
            return View(PAGE_MENU, point=matches[0] if len(matches) == 1 else None)
        features = _features(task)
        mode = battle_mode.classify(hit, lambda: hud_key(frame, features),
                                    tab_key=lambda: hud_key(frame, features, 'hud_tab'))
        if mode and mode[0] == 'world':
            return View(PAGE_WORLD)

    return View(PAGE_UNKNOWN)
