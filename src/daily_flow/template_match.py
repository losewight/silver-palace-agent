"""可独立调用的 OK FeatureSet 单目标匹配。"""
from collections import OrderedDict
from dataclasses import dataclass
import threading

_PREPARED_MAX = 256
_prepared = OrderedDict()
_prepared_lock = threading.Lock()


@dataclass(frozen=True)
class Feature:
    name: str
    region: tuple[float, float, float, float]  # x0,y0,x1,y1


def valid_point(point):
    return (isinstance(point, tuple) and len(point) == 2
            and all(type(v) is int for v in point)
            and 0 <= point[0] < 1920 and 0 <= point[1] < 1080)


def _prepare_template(name, raw, scale, below):
    if scale == 1.0 and not below:
        return raw, 0
    cut = round(below * scale) if below else 0
    key = (name, scale, cut)
    with _prepared_lock:
        hit = _prepared.get(key)
        if hit is not None and hit[0] is raw:
            _prepared.move_to_end(key)
            return hit[1], cut
    import cv2
    template = raw
    if scale != 1.0:
        template = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if cut:
        template = template[cut:]
    with _prepared_lock:
        _prepared[key] = (raw, template)
        _prepared.move_to_end(key)
        while len(_prepared) > _PREPARED_MAX:
            _prepared.popitem(last=False)
    return template, cut


def unique_hit(frame, features, spec, threshold=.92, *, gray=False, scale=1.0, below=0, trim_right=0):
    """Only existing OK FeatureSet; no OCR, image saves, or diagnostic output.

    below、trim_right：跳过被遮住的上面几行或右边几列，返回的仍是整个图标的中心。"""
    if not features or not features.check_size(frame) or not features.feature_exists(spec.name):
        return None
    x, y, r, b = spec.region
    h, w = frame.shape[:2]
    import cv2
    from src.template_scale import suppress_draw
    raw = features.feature_dict[spec.name].mat
    options = {'use_gray_scale': True} if gray else {}
    template, below = _prepare_template(spec.name, raw, scale, below)
    if trim_right:
        trim_right = round(trim_right * scale)
        template = template[:, :-trim_right]
    if scale != 1.0 or below or trim_right:
        options['template'] = template
    if (template.shape[0] > (b-y)*h or template.shape[1] > (r-x)*w
            or max(v[0] for v in cv2.meanStdDev(template)[1]) < 5):
        raise RuntimeError('无效视觉模板')
    # Existing matcher receives normalized region; reject clipped/ambiguous results.
    with suppress_draw():
        hits = features.find_feature(frame, spec.name, threshold=threshold,
                                     x=x, y=y, to_x=r, to_y=b, limit=2, **options) or ()
    if len(hits) > 1:
        raise RuntimeError('视觉目标存在多个匹配')
    if not hits:
        return None
    hit = hits[0]
    if (hit.width <= 0 or hit.height <= 0 or
            not (x*w <= hit.x and hit.x+hit.width <= r*w and
                 y*h <= hit.y and hit.y+hit.height <= b*h)):
        return None
    cx, cy = hit.center()
    cx += trim_right/2
    cy -= below/2
    p = round(cx*1920/w), round(cy*1080/h)
    return p if valid_point(p) else None
