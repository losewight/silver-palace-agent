"""非 1920×1080 客户区的模板缩放补偿。

游戏在其他分辨率下并非按比例整体缩放界面：3840×2160 缩回 1920×1080 后，各控件与模板
相差约 ±1–3%，方向不一（实测「开始制作」在 0.98 倍模板处 0.920、原尺寸 0.886；
「咖啡工坊」标题在 1.01 倍处 0.947、原尺寸 0.866）。错误模板缩放后最高约 0.69，
与 0.92 门槛差距不变。

install() 让 OK 的 FeatureSet 在帧来自其他尺寸时，取原尺寸及附近比例中最高分的一组结果，
再并入其他比例在别处的命中：位置重叠的算同一个，不同位置的都保留，调用方才能据此拒绝多个目标。
1920×1080 客户区只比一次，行为不变。阈值、唯一性和搜索区域都沿用调用方的参数。
"""
from collections import OrderedDict
from contextlib import contextmanager
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

TEMPLATE_SCALES = (.99, 1.01, .98, 1.02, .97, 1.03)
GOOD_ENOUGH = .97  # 原尺寸已达此分时不再补试
HOPELESS = .20      # 小图标原尺寸比门槛低这么多时不补试：补偿只多 0.03～0.09 分，补试却让每帧慢 7 倍
SMALL_ICON = 60     # 长边不超过此值的是小图标，1% 一档已不到一个像素；更大的模板要再细找比例
RECHECK = 1.        # 已知比例没匹配上时，最多每隔这么久再把各比例重找一遍
COARSE_SCALES = (.98, 1.0, 1.02)
COARSE_MARGIN = .40  # 半分辨率 3 档粗扫容差：236 张大模板实测最低 0.566（wanted=0.92 仍有余量）
MIN_PYRAMID_SIDE = 16
MAX_CACHE = 1024
MAX_LEARNED = 512
_cache = OrderedDict()
_learned = OrderedDict()  # (模板名, 模板尺寸, 灰度, 客户区) -> [已确认的比例, 上次全面查找的时间]
_lock = threading.Lock()
_draw_local = threading.local()
_installed = []
_compare_scales = ContextVar('compare_scales', default=False)


@contextmanager
def compare_scales():
    """比较不同模板的得分时，各自取当前帧的最佳比例，不沿用或更新历史比例。"""
    token = _compare_scales.set(True)
    try:
        yield
    finally:
        _compare_scales.reset(token)


@contextmanager
def suppress_draw():
    """在当前线程内抑制非 debug、非 overlay 时的探测框信号发射。"""
    prev = getattr(_draw_local, 'suppress', False)
    _draw_local.suppress = True
    try:
        yield
    finally:
        _draw_local.suppress = prev


def _put_lru(cache, key, value, limit):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)


def scaled_template(template, s, name=None, below=0):
    import cv2
    key = (name, template.shape, s, below) if name is not None else (id(template), template.shape, s, below)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] is template:
            _cache.move_to_end(key)
            return hit[1]
    size = (max(1, round(template.shape[1]*s)), max(1, round(template.shape[0]*s)))
    out = cv2.resize(template, size, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    with _lock:
        _put_lru(_cache, key, (template, out), MAX_CACHE)
    return out


def _get_learned(key):
    with _lock:
        known = _learned.get(key)
        if known is not None:
            _learned.move_to_end(key)
        return known


def _set_learned(key, scale, stamp):
    with _lock:
        _put_lru(_learned, key, [scale, stamp], MAX_LEARNED)


def _touch_learned(key, stamp):
    with _lock:
        known = _learned.get(key)
        if known is not None:
            known[1] = stamp
            _learned.move_to_end(key)


def active(mat):
    """帧为 1920×1080 且由其他尺寸客户区缩放而来时才补偿。"""
    from src.resolution import BASE, scaled_from_other_size
    return (getattr(mat, 'shape', None) is not None and tuple(mat.shape[1::-1]) == BASE
            and scaled_from_other_size())


def _overlap(a, b):
    """与 OK 的 filter_and_sort_matches 同一标准：两框相交即为同一处。"""
    return (a.x < b.x+b.width and b.x < a.x+a.width
            and a.y < b.y+b.height and b.y < a.y+a.height)


def _iou(a, b):
    ix1, iy1 = max(a.x, b.x), max(a.y, b.y)
    ix2, iy2 = min(a.x + a.width, b.x + b.width), min(a.y + a.height, b.y + b.height)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.


def install():
    """包装 OK 的 FeatureSet.find_one_feature 与内部探测画框开关；重复调用无副作用。"""
    import cv2
    import numpy as np
    from ok.feature.Box import Box
    from ok.feature.FeatureSet import FeatureSet, filter_and_sort_matches
    if _installed:
        return
    original = FeatureSet.find_one_feature
    original_draw_boxes = FeatureSet._draw_boxes_enabled

    def _draw_boxes_enabled(self):
        if getattr(_draw_local, 'suppress', False):
            if self.debug:
                return True
            try:
                from ok import og
                app = getattr(og, 'app', None)
                ok_config = getattr(app, 'ok_config', None)
                if ok_config is not None and ok_config.get('use_overlay', False):
                    return True
            except Exception:
                pass
            return False
        return original_draw_boxes(self)

    def _roi_bounds(self, mat, category_name, kw):
        if kw.get('box') is not None:
            box = kw['box']
            return (max(box.x, 0), max(box.y, 0),
                    min(box.x + box.width, mat.shape[1]), min(box.y + box.height, mat.shape[0]))
        if kw.get('x', -1) != -1 and kw.get('y', -1) != -1:
            fh, fw = mat.shape[:2]
            w = kw['to_x'] - kw['x'] if kw.get('width', -1) == -1 else kw['width']
            h = kw['to_y'] - kw['y'] if kw.get('height', -1) == -1 else kw['height']
            return (max(0, round(kw['x'] * fw)), max(0, round(kw['y'] * fh)),
                    min(fw, round((kw['x'] + w) * fw)), min(fh, round((kw['y'] + h) * fh)))
        return 0, 0, mat.shape[1], mat.shape[0]

    def _coarse_candidates(self, mat, category_name, template, kw, wanted, results):
        """半分辨率 3 档粗扫隔离候选区域；无法使用半分辨率时返回 None 以回退全分辨率扫描。"""
        th, tw = template.shape[:2]
        sx1, sy1, sx2, sy2 = _roi_bounds(self, mat, category_name, kw)
        roi_w, roi_h = sx2 - sx1, sy2 - sy1
        if roi_w < tw or roi_h < th or min(th, tw) < MIN_PYRAMID_SIDE:
            return None
        roi = mat[sy1:sy2, sx1:sx2, :3]
        use_gray = bool(kw.get('use_gray_scale'))
        if use_gray:
            roi = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            if template.ndim == 3:
                template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
        hw, hh = max(1, roi_w // 2), max(1, roi_h // 2)
        half_roi = cv2.resize(roi, (hw, hh), interpolation=cv2.INTER_AREA)
        probe_thr = max(0.25, wanted - COARSE_MARGIN)
        pad = 12 + round(max(th, tw) * 0.04)
        cands = []
        for s in COARSE_SCALES:
            half_tpl = scaled_template(template, s * 0.5, name=category_name, below=-1)
            if half_tpl.shape[0] > half_roi.shape[0] or half_tpl.shape[1] > half_roi.shape[1]:
                continue
            res = cv2.matchTemplate(half_roi, half_tpl, cv2.TM_CCOEFF_NORMED)
            np.nan_to_num(res, copy=False, nan=0, posinf=0, neginf=0)
            for (lx, ly), conf in filter_and_sort_matches(res, probe_thr, half_tpl.shape[1], half_tpl.shape[0]):
                cand = Box(sx1 + lx * 2, sy1 + ly * 2, tw, th, float(conf), category_name)
                if any(_iou(cand, kept) > 0.9 for kept in results):
                    continue
                if any(_overlap(cand, prev) for prev in cands):
                    continue
                cands.append(cand)
        return [Box(max(sx1, c.x - pad), max(sy1, c.y - pad),
                    min(sx2, c.x + c.width + pad) - max(sx1, c.x - pad),
                    min(sy2, c.y + c.height + pad) - max(sy1, c.y - pad),
                    c.confidence, category_name) for c in cands]

    def find_one_feature(self, mat, category_name, *args, **kw):
        if args or kw.get('target_height') or kw.get('canny_lower') or not active(mat):
            return original(self, mat, category_name, *args, **kw)
        from src.resolution import source_size
        shape = kw['template'].shape[:2] if kw.get('template') is not None else None
        key = (category_name, shape, bool(kw.get('use_gray_scale')), source_size())
        known = _get_learned(key)
        plain = (not _compare_scales.get() and kw.get('mask_function') is None
                 and kw.get('box') is None and kw.get('x', -1) != -1
                 and getattr(self.feature_dict.get(category_name), 'mask', None) is None)
        if known is not None and plain:
            # 同一控件在同一分辨率下比例固定：先只按记住的比例比一次。
            if known[0] == 1.:
                results = original(self, mat, category_name, **kw)
            else:
                base = kw.get('template')
                base = self.feature_dict[category_name].mat if base is None else base
                results = original(self, mat, category_name,
                                   **dict(kw, template=scaled_template(base, known[0], name=category_name)))
                for b in results:
                    b.name = category_name
            if results:
                return with_others(self, mat, category_name, results, known[0], **kw)
            if known[0] != 1.:
                # 中央提示放大着出现，记住的可能是放大途中的比例；停稳后要按原尺寸也认得出，不能等到下次重找。
                results = original(self, mat, category_name, **kw)
                if results:
                    return with_others(self, mat, category_name, results, 1., **kw)
            if monotonic() - known[1] < RECHECK:
                return results
            _touch_learned(key, monotonic())
        found = [1.]
        results = search(self, mat, category_name, found, **kw)
        if len(results) == 1 and plain:
            _set_learned(key, found[0], monotonic())
        return with_others(self, mat, category_name, results, found[0], **kw)

    def explicit_region(self, category_name, kw):
        """原调用按模板自身位置和容差搜索时，换成显式区域，并按最大比例放宽。"""
        if kw.get('template') is not None or kw.get('box') is not None or kw.get('x', -1) != -1:
            return kw
        feature = self.feature_dict[category_name]
        hv = kw.get('horizontal_variance') or self.default_horizontal_variance
        vv = kw.get('vertical_variance') or self.default_vertical_variance
        dx = round(self.width*hv + feature.width*.03) + 1
        dy = round(self.height*vv + feature.height*.03) + 1
        x0, y0 = max(0, feature.x-dx), max(0, feature.y-dy)
        x1 = min(self.width, feature.x+feature.width+dx)
        y1 = min(self.height, feature.y+feature.height+dy)
        return dict(kw, box=Box(x0, y0, x1-x0, y1-y0, name=category_name))

    def with_others(self, mat, category_name, results, used, **kw):
        """已有命中时，把其他比例在别处的命中也并进来。limit=1 的调用方只要最高分，不需要。"""
        limit = kw.get('limit', 0)
        feature = self.feature_dict.get(category_name)
        if (not results or limit == 1 or limit and len(results) >= limit
                or kw.get('mask_function') is not None or getattr(feature, 'mask', None) is not None):
            return results
        template = kw.get('template')
        if template is None:
            template = feature.mat
        kw = explicit_region(self, category_name, kw)
        th, tw = template.shape[:2]
        if kw.get('box') is not None:
            wide, high = kw['box'].width, kw['box'].height
        elif kw.get('x', -1) != -1:
            wide = (kw['width'] if kw.get('width', -1) != -1 else kw['to_x']-kw['x'])*mat.shape[1]
            high = (kw['height'] if kw.get('height', -1) != -1 else kw['to_y']-kw['y'])*mat.shape[0]
        else:
            high, wide = mat.shape[:2]
        small = min(TEMPLATE_SCALES)
        if wide + 2 < 2*int(tw*small) and high + 2 < 2*int(th*small):
            return results  # 区域放不下两个不重叠的目标
        wanted = kw.get('threshold') or self.default_threshold
        fine = max(th, tw) > SMALL_ICON and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED)
        others = []
        merged = list(results)
        seen_spots = []

        def look(scale, threshold, **more):
            try:
                return original(self, mat, category_name, **dict(
                    kw, template=scaled_template(template, scale, name=category_name),
                    threshold=threshold, limit=0, **more))
            except ValueError:
                return []

        def absorb(box):
            if any(_overlap(box, kept) for kept in merged):
                return False
            box.name = category_name
            merged.append(box)
            return bool(limit and len(merged) >= limit)

        with suppress_draw():
            can_pyramid = (fine and kw.get('frame_processor') is None and not kw.get('canny_lower'))
            cands = (_coarse_candidates(self, mat, category_name, template, kw, wanted, results)
                     if can_pyramid else None)
            if cands is not None:
                for area in cands:
                    for scale in (1., *TEMPLATE_SCALES):
                        if scale == used:
                            continue
                        for spot in look(scale, wanted - HOPELESS, box=area):
                            if any(_overlap(spot, b) for b in results):
                                continue
                            if spot.confidence >= wanted:
                                if absorb(spot):
                                    return merged[:limit]
                                continue
                            if any(_overlap(spot, s) and abs(ps - scale) < 0.008 for s, ps in seen_spots):
                                continue
                            seen_spots.append((spot, scale))
                            pad = 4 + round(max(th, tw)*.01)
                            local = Box(spot.x-pad, spot.y-pad, spot.width+2*pad, spot.height+2*pad, name=category_name)
                            for step in (-.005, -.0025, .0025, .005):
                                others.extend(look(round(scale+step, 4), wanted, box=local))
            else:
                for scale in (1., *TEMPLATE_SCALES):
                    if scale == used:
                        continue
                    # 长条文字的比例差半档就掉分：差一点到门槛的位置，在它周围细找比例，仍按原门槛判断。
                    for spot in look(scale, wanted-HOPELESS if fine else wanted):
                        if any(_overlap(spot, b) for b in results):
                            continue
                        if spot.confidence >= wanted:
                            if absorb(spot):
                                return merged[:limit]
                            continue
                        if any(_overlap(spot, s) and abs(ps - scale) < 0.008 for s, ps in seen_spots):
                            continue
                        seen_spots.append((spot, scale))
                        pad = 4 + round(max(th, tw)*.01)
                        area = Box(spot.x-pad, spot.y-pad, spot.width+2*pad, spot.height+2*pad, name=category_name)
                        for step in (-.005, -.0025, .0025, .005):
                            others.extend(look(round(scale+step, 4), wanted, box=area))
        for b in sorted(others, key=lambda b: -b.confidence):
            if absorb(b):
                return merged[:limit]
        return merged[:limit] if limit else merged

    def search(self, mat, category_name, found, **kw):
        results = original(self, mat, category_name, **kw)
        top = max((b.confidence for b in results), default=0)
        if top >= GOOD_ENOUGH:
            return results
        template = kw.get('template')
        if template is None:
            feature = self.feature_dict.get(category_name)
            if feature is None:
                return results
            template = feature.mat
            kw = explicit_region(self, category_name, kw)
        if kw.get('mask_function') is None and getattr(self.feature_dict.get(category_name), 'mask', None) is not None:
            return results  # 带掩码的模板不换图，避免掩码与模板尺寸不符
        wanted = kw.get('threshold') or self.default_threshold
        with suppress_draw():
            if max(template.shape[:2]) <= SMALL_ICON and not results and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED) and wanted > HOPELESS + .1:
                probe = dict(kw, threshold=wanted-HOPELESS, limit=1)
                if not original(self, mat, category_name, **probe):
                    return results
            if max(template.shape[:2]) > SMALL_ICON and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED):
                # 长条文字差 0.3% 就错开一个像素：先粗后细找准比例，再按调用方原来的门槛匹配一次。
                def score(s):
                    try:
                        hits = original(self, mat, category_name,
                                        **dict(kw, template=scaled_template(template, s, name=category_name),
                                               threshold=.01, limit=1))
                    except ValueError:
                        return 0.
                    return max((b.confidence for b in hits), default=0.)
                wanted = kw.get('threshold') or self.default_threshold
                tried = {1.: top or score(1.)}
                for step in (.01, .005, .0025):
                    if step < .01 and max(tried.values()) < wanted - HOPELESS:
                        return results
                    middle = max(tried, key=tried.get)
                    near = TEMPLATE_SCALES if step == .01 else (middle-step, middle+step)
                    for s in near:
                        s = round(s, 4)
                        if s not in tried:
                            tried[s] = score(s)
                exact = max(tried, key=tried.get)
                if tried[exact] <= top:
                    return results
                alt = original(self, mat, category_name,
                               **dict(kw, template=scaled_template(template, exact, name=category_name)))
                for b in alt:
                    b.name = category_name
                if alt:
                    found[0] = exact
                return alt or results
            for s in TEMPLATE_SCALES:
                try:
                    alt = original(self, mat, category_name,
                                   **dict(kw, template=scaled_template(template, s, name=category_name)))
                except ValueError:
                    continue
                best = max((b.confidence for b in alt), default=0)
                if best > top:
                    for b in alt:
                        b.name = category_name
                    results, top, found[0] = alt, best, s
        return results

    FeatureSet.find_one_feature = find_one_feature
    FeatureSet._draw_boxes_enabled = _draw_boxes_enabled
    _installed.append((original, original_draw_boxes))


def uninstall():
    """恢复 OK 原有的 find_one_feature 与画框开关（供测试隔离）。"""
    from ok.feature.FeatureSet import FeatureSet
    if _installed:
        original, original_draw_boxes = _installed.pop()
        FeatureSet.find_one_feature = original
        FeatureSet._draw_boxes_enabled = original_draw_boxes
        with _lock:
            _learned.clear()
            _cache.clear()
