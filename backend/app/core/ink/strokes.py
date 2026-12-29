"""手绘矢量标注与弯曲引导箭头笔迹生成器（V1.5 钢笔可变宽笔锋加密平滑版）。

架构说明：
- 本模块对齐 MIT 协议 PenMentor 项目 `draw.py` 的初版手绘笔迹架构，
  通过确定性随机种子生成带轻微手腕微弧、起收笔微交叉的归一化矢量点列。
- V1.5 升级：所有笔迹默认启用 `taper=True`，并适当加密平滑采样点密度与折角圆滑过渡，
  配合前端与导出端的钢笔可变宽笔锋多边形算法，呈现起笔入锋、中段压感、收笔轻提的真实手写笔触。
- 待后续正式放入 PenMentor `draw.py` 参考实现后，可进一步精准对齐手绘抖动公式、
  压感线宽变化与箭头曲率参数。
"""

from __future__ import annotations

import hashlib
import math
import random

from app.core.models import AnnotationItem, Rect, Stroke

# 原图内标记坐标安全裁剪范围（紧贴原图字迹）
COORD_MIN = 0.005
COORD_MAX = 0.995
# 图外画布引导线允许的扩展坐标范围（V1.9.0 支持左右双侧图外栏与底部自然延伸）
CANVAS_X_MIN = -0.72
CANVAS_X_MAX = 1.82
CANVAS_Y_MIN = -0.28
CANVAS_Y_MAX = 2.48
# 当 box 与 anchor 边界距离超过该阈值时，自动补画弯曲手绘引导箭头
ARROW_MIN_DISTANCE = 0.020


def build_strokes_for_annotation(ann: AnnotationItem) -> list[Stroke]:
    """根据批注的 mark_type、anchor 与 box 生成完整手绘矢量笔迹列表。

    包含两部分：
    1. 贴合字迹锚点的手绘标记（circle / underline / wavy / check / bracket）；
    2. 当批注框与锚点存在一定距离时，生成从批注框最近边出发、自然弯曲指向锚点的
       手绘引导主线与末端两笔独立箭头翼。
    """
    mark = (ann.mark_type or "underline").strip().lower()
    seed_base = ann.id or f"{ann.category}:{ann.anchor.x:.3f}:{ann.anchor.y:.3f}"
    strokes: list[Stroke] = []

    if mark == "circle":
        strokes.append(_build_circle_stroke(ann.anchor, f"{seed_base}:circle"))
    elif mark == "underline":
        strokes.append(_build_underline_stroke(ann.anchor, f"{seed_base}:underline"))
    elif mark == "wavy":
        strokes.append(_build_wavy_stroke(ann.anchor, f"{seed_base}:wavy"))
    elif mark == "check":
        strokes.append(_build_check_stroke(ann.anchor, f"{seed_base}:check"))
    elif mark == "bracket":
        strokes.append(_build_bracket_stroke(ann.anchor, ann.box, f"{seed_base}:bracket"))
    else:
        strokes.append(_build_underline_stroke(ann.anchor, f"{seed_base}:fallback"))

    # 若批注框与字迹锚点有一定间距，绘制自然紧凑的弯曲引导线及末端两笔箭头翼
    if _rect_edge_distance(ann.box, ann.anchor) > ARROW_MIN_DISTANCE:
        arrow_main = build_arrow_stroke(ann.box, ann.anchor, f"{seed_base}:arrow")
        strokes.append(arrow_main)
        strokes.extend(_build_arrow_head_strokes(arrow_main, f"{seed_base}:arrow_head"))

    return strokes


def build_arrow_stroke(box: Rect, anchor: Rect, seed: str) -> Stroke:
    """生成从 box 最近边出发、经二次贝塞尔自然弯曲指向 anchor 边缘的手绘引导线（支持图外画布延伸）。"""
    rng = _make_rng(seed)
    start, end = _choose_connection_points(box, anchor, rng)

    sx, sy = start
    ex, ey = end
    vx, vy = ex - sx, ey - sy
    dist = math.hypot(vx, vy)
    if dist < 1e-4:
        return Stroke(
            kind="arrow",
            points=[[_clamp_x(sx), _clamp_y(sy)], [_clamp_x(ex + 0.005), _clamp_y(ey)]],
            width=2.4,
            opacity=0.92,
            taper=True,
        )

    # 垂直法向量，构造克制优雅的二次贝塞尔弧度（图外长连线弧度更轻柔，避免甩大弯）
    nx, ny = -vy / dist, vx / dist
    is_outside_box = box.x >= 0.98 or box.x2 <= 0.02 or box.y2 <= 0.02 or box.y >= 0.98
    if is_outside_box:
        # 图外引导线柔和朝上/下微弯，保持流畅清爽
        curve_sign = -1.0 if (ey >= sy) else 1.0
        bend = max(0.010, min(0.036, dist * rng.uniform(0.07, 0.12))) * curve_sign
    else:
        curve_sign = -1.0 if rng.random() < 0.5 else 1.0
        bend = max(0.008, min(0.036, dist * rng.uniform(0.10, 0.18))) * curve_sign
    mid_t = rng.uniform(0.45, 0.55)
    ctrl_x = sx + vx * mid_t + nx * bend
    ctrl_y = sy + vy * mid_t + ny * bend

    # 加密采样点密度（20~36 段），使图内外可变宽笔锋轮廓顺滑无折痕
    steps = max(20, min(36, int(round(dist * 96))))
    phase = rng.uniform(0.0, math.tau)
    freq = rng.uniform(1.4, 2.3)
    jitter_amp = min(0.0015, max(0.0005, dist * 0.0045))

    points: list[list[float]] = []
    for i in range(steps + 1):
        t = i / steps
        inv = 1.0 - t
        bx = inv * inv * sx + 2.0 * inv * t * ctrl_x + t * t * ex
        by = inv * inv * sy + 2.0 * inv * t * ctrl_y + t * t * ey

        envelope = math.sin(math.pi * t)
        wobble = math.sin(phase + t * math.tau * freq) * jitter_amp * envelope
        micro = rng.uniform(-0.00025, 0.00025) * envelope
        px = _clamp_x(bx + nx * (wobble + micro))
        py = _clamp_y(by + ny * (wobble + micro))
        points.append([px, py])

    return Stroke(kind="arrow", points=points, width=2.4, opacity=0.92, taper=True)


def _make_rng(seed: str) -> random.Random:
    """基于 SHA-256 生成稳定可复现的伪随机数发生器，防止重排时笔迹抖动跳变。"""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    seed_int = int.from_bytes(digest[:8], "big")
    return random.Random(seed_int)


def _clamp(val: float) -> float:
    """将原图内标记的单轴归一化坐标限制在 [0.005, 0.995]。"""
    return round(max(COORD_MIN, min(COORD_MAX, val)), 4)


def _clamp_x(val: float) -> float:
    """将支持图外画布延伸的引导线 X 坐标限制在 [-0.65, 1.75]。"""
    return round(max(CANVAS_X_MIN, min(CANVAS_X_MAX, val)), 4)


def _clamp_y(val: float) -> float:
    """将支持图外画布延伸的引导线 Y 坐标限制在 [-0.15, 1.15]。"""
    return round(max(CANVAS_Y_MIN, min(CANVAS_Y_MAX, val)), 4)


def _rect_edge_distance(a: Rect, b: Rect) -> float:
    """计算两个矩形边界之间的最短欧氏距离。"""
    dx = max(0.0, a.x - b.x2, b.x - a.x2)
    dy = max(0.0, a.y - b.y2, b.y - a.y2)
    return math.hypot(dx, dy)


def _choose_connection_points(
    box: Rect,
    anchor: Rect,
    rng: random.Random,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """计算 box 最近边出发点与 anchor 边缘指向点，确保箭头不穿透批注框与字迹。"""
    dx = anchor.cx - box.cx
    dy = anchor.cy - box.cy
    h_gap = max(0.0, box.x - anchor.x2, anchor.x - box.x2)
    v_gap = max(0.0, box.y - anchor.y2, anchor.y - box.y2)

    jitter_ratio = rng.uniform(-0.06, 0.06)
    anchor_pad = 0.006
    # 图外批注留略微呼吸缝，让引导线从文字左缘自然起笔不贴死首字
    box_pad = 0.008 if (box.x >= 0.98 or box.x2 <= 0.02) else 0.003

    if box.x >= 0.98:
        # 明确位于右侧图外画布：从图外文字左缘平滑指向原图锚点右缘
        sx = box.x - box_pad
        ex = anchor.x2 + anchor_pad
        sy = _clamp_between(
            box.cy + (anchor.cy - box.cy) * 0.25,
            box.y + box.h * 0.22,
            box.y2 - box.h * 0.22,
        )
        ey = _clamp_between(
            anchor.cy + (box.cy - anchor.cy) * 0.15,
            anchor.y + anchor.h * 0.20,
            anchor.y2 - anchor.h * 0.20,
        )
        return ((_clamp_x(sx), _clamp_y(sy)), (_clamp_x(ex), _clamp_y(ey)))

    if box.x2 <= 0.02:
        # V1.9.0 明确位于左侧图外画布：从图外文字右缘平滑微弯指向原图锚点左缘
        sx = box.x2 + box_pad
        ex = anchor.x - 0.004
        sy = _clamp_between(
            box.cy + (anchor.cy - box.cy) * 0.25,
            box.y + box.h * 0.22,
            box.y2 - box.h * 0.22,
        )
        ey = _clamp_between(
            anchor.cy + (box.cy - anchor.cy) * 0.15,
            anchor.y + anchor.h * 0.20,
            anchor.y2 - anchor.h * 0.20,
        )
        return ((_clamp_x(sx), _clamp_y(sy)), (_clamp_x(ex), _clamp_y(ey)))

    if h_gap >= v_gap and (h_gap > 0.0 or abs(dx) >= abs(dy)):
        if dx < 0:
            sx = box.x - box_pad
            ex = anchor.x2 + anchor_pad
        else:
            sx = box.x2 + box_pad
            ex = anchor.x - anchor_pad

        sy = _clamp_between(
            anchor.cy + box.h * jitter_ratio,
            box.y + box.h * 0.24,
            box.y2 - box.h * 0.24,
        )
        ey = _clamp_between(
            box.cy + anchor.h * jitter_ratio,
            anchor.y + anchor.h * 0.22,
            anchor.y2 - anchor.h * 0.22,
        )
    else:
        if dy < 0:
            sy = box.y - box_pad
            ey = anchor.y2 + anchor_pad
        else:
            sy = box.y2 + box_pad
            ey = anchor.y - anchor_pad

        sx = _clamp_between(
            anchor.cx + box.w * jitter_ratio,
            box.x + box.w * 0.24,
            box.x2 - box.w * 0.24,
        )
        ex = _clamp_between(
            box.cx + anchor.w * jitter_ratio,
            anchor.x + anchor.w * 0.22,
            anchor.x2 - anchor.w * 0.22,
        )

    return ((_clamp_x(sx), _clamp_y(sy)), (_clamp_x(ex), _clamp_y(ey)))


def _clamp_between(value: float, low: float, high: float) -> float:
    """将值限制在 [low, high] 区间，自动兼容区间退化情况。"""
    if low > high:
        return (low + high) / 2.0
    return max(low, min(high, value))


def _build_arrow_head_strokes(arrow_main: Stroke, seed: str) -> list[Stroke]:
    """根据引导主线末端切线方向生成两笔加密平滑的手绘箭头翼。"""
    pts = arrow_main.points
    if len(pts) < 2:
        return []

    rng = _make_rng(seed)
    tip_x, tip_y = pts[-1]
    ref_idx = max(0, len(pts) - 4)
    ref_x, ref_y = pts[ref_idx]
    vx, vy = tip_x - ref_x, tip_y - ref_y
    if math.hypot(vx, vy) < 1e-5:
        ref_x, ref_y = pts[0]
        vx, vy = tip_x - ref_x, tip_y - ref_y
    if math.hypot(vx, vy) < 1e-5:
        return []

    base_angle = math.atan2(vy, vx)
    total_len = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
    wing_len = max(0.010, min(0.016, total_len * 0.13))

    wings: list[Stroke] = []
    for side in (-1.0, 1.0):
        spread = rng.uniform(0.46, 0.56)
        wing_angle = base_angle + math.pi + side * spread
        end_x = tip_x + math.cos(wing_angle) * wing_len
        end_y = tip_y + math.sin(wing_angle) * wing_len
        perp_x = -math.sin(wing_angle) * side * wing_len * rng.uniform(0.05, 0.12)
        perp_y = math.cos(wing_angle) * side * wing_len * rng.uniform(0.05, 0.12)

        wing_pts: list[list[float]] = []
        wing_steps = 6
        for i in range(wing_steps + 1):
            t = i / float(wing_steps)
            arc = math.sin(math.pi * t)
            wx = _clamp_x(tip_x + (end_x - tip_x) * t + perp_x * arc)
            wy = _clamp_y(tip_y + (end_y - tip_y) * t + perp_y * arc)
            wing_pts.append([wx, wy])
        wings.append(Stroke(kind="arrow", points=wing_pts, width=2.4, opacity=0.92, taper=True))

    return wings


def _build_circle_stroke(anchor: Rect, seed: str) -> Stroke:
    """手绘椭圆圈选：加密平滑点列，精致紧贴字迹外缘，起收笔自然微交叉。"""
    rng = _make_rng(seed)
    rx = max(0.022, anchor.w * rng.uniform(0.53, 0.59))
    ry = max(0.016, anchor.h * rng.uniform(0.56, 0.66))
    cx = anchor.cx + rng.uniform(-0.0015, 0.0015)
    cy = anchor.cy + rng.uniform(-0.0015, 0.0015)

    start_angle = rng.uniform(-2.55, -1.95)
    sweep = math.tau + rng.uniform(0.28, 0.48)
    tilt = rng.uniform(-0.06, 0.06)
    cos_t, sin_t = math.cos(tilt), math.sin(tilt)

    p1 = rng.uniform(0.0, math.tau)
    p2 = rng.uniform(0.0, math.tau)
    steps = 56

    points: list[list[float]] = []
    for i in range(steps + 1):
        u = i / steps
        ang = start_angle + sweep * u
        radial_var = (
            1.0
            + 0.036 * math.sin(ang * 2.0 + p1)
            + 0.022 * math.cos(ang * 3.0 + p2)
            + (0.045 * max(0.0, u - 0.86) / 0.14)
        )
        lx = math.cos(ang) * rx * radial_var
        ly = math.sin(ang) * ry * radial_var

        gx = cx + lx * cos_t - ly * sin_t + rng.uniform(-0.00035, 0.00035)
        gy = cy + lx * sin_t + ly * cos_t + rng.uniform(-0.00035, 0.00035)
        points.append([_clamp(gx), _clamp(gy)])

    return Stroke(kind="circle", points=points, width=2.8, opacity=0.94, taper=True)


def _build_underline_stroke(anchor: Rect, seed: str) -> Stroke:
    """手绘下划线：加密平滑点列，紧贴字脚带柔和手腕微弧与收笔轻挑。"""
    rng = _make_rng(seed)
    x0 = anchor.x - rng.uniform(0.003, 0.008)
    x1 = anchor.x2 + rng.uniform(0.004, 0.009)
    base_y = anchor.y2 + rng.uniform(0.003, 0.006)
    slope = rng.uniform(-0.0028, 0.0028)
    arch = rng.uniform(-0.0028, 0.0032)
    phase = rng.uniform(0.0, math.tau)

    steps = 32
    points: list[list[float]] = []
    for i in range(steps + 1):
        t = i / steps
        x = x0 + (x1 - x0) * t
        y = (
            base_y
            + slope * (t - 0.5)
            + arch * math.sin(math.pi * t)
            + 0.00065 * math.sin(phase + t * math.tau * 2.3)
            - 0.0014 * (max(0.0, t - 0.86) / 0.14)
        )
        points.append([_clamp(x), _clamp(y)])

    return Stroke(kind="underline", points=points, width=2.9, opacity=0.94, taper=True)


def _build_wavy_stroke(anchor: Rect, seed: str) -> Stroke:
    """手绘波浪线：在字脚下方绘制加密平滑的细腻波浪强调线。"""
    rng = _make_rng(seed)
    x0 = anchor.x - rng.uniform(0.002, 0.006)
    x1 = anchor.x2 + rng.uniform(0.003, 0.008)
    span = max(0.04, x1 - x0)
    base_y = anchor.y2 + rng.uniform(0.004, 0.007)

    waves = max(3.0, min(7.5, span / rng.uniform(0.025, 0.032)))
    amp = rng.uniform(0.0024, 0.0038)
    phase = rng.uniform(0.0, math.pi)
    slope = rng.uniform(-0.0020, 0.0020)

    steps = max(36, int(waves * 10))
    points: list[list[float]] = []
    for i in range(steps + 1):
        t = i / steps
        x = x0 + span * t
        taper_env = min(1.0, t / 0.08) * min(1.0, (1.0 - t) / 0.08)
        local_amp = amp * (0.90 + 0.20 * math.sin(t * math.pi + phase)) * (0.45 + 0.55 * taper_env)
        y = (
            base_y
            + slope * (t - 0.5)
            + local_amp * math.sin(t * waves * math.tau + phase)
            + rng.uniform(-0.0002, 0.0002)
        )
        points.append([_clamp(x), _clamp(y)])

    return Stroke(kind="wavy", points=points, width=2.6, opacity=0.92, taper=True)


def _build_check_stroke(anchor: Rect, seed: str) -> Stroke:
    """手绘对勾（√）：落于锚点外缘，折笔处柔和过渡以便钢笔笔锋渲染更自然。"""
    rng = _make_rng(seed)
    size = max(0.022, min(0.036, anchor.h * 0.68))

    # 优先画在锚点左侧外缘；若左侧贴边则改画在锚点右上角外缘，保持正文清晰可读
    if anchor.x > 0.085:
        cx = anchor.x - size * 0.72
        cy = anchor.cy
    else:
        cx = min(0.96, anchor.x2 + size * 0.65)
        cy = max(0.04, anchor.y + size * 0.15)

    p0 = (cx - size * 0.42, cy - size * 0.04 + rng.uniform(-0.0015, 0.0015))
    p1 = (cx - size * 0.08 + rng.uniform(-0.0015, 0.0015), cy + size * 0.40)
    p2 = (cx + size * 0.56, cy - size * 0.50 + rng.uniform(-0.002, 0.002))

    # 折角两侧留出微小圆角切点，避免笔锋多边形在锐角处外翻
    corner_in = (p0[0] + (p1[0] - p0[0]) * 0.86, p0[1] + (p1[1] - p0[1]) * 0.86)
    corner_out = (p1[0] + (p2[0] - p1[0]) * 0.12, p1[1] + (p2[1] - p1[1]) * 0.12)

    points: list[list[float]] = []
    seg1_steps = 9
    for i in range(seg1_steps):
        t = i / seg1_steps
        bend = math.sin(math.pi * t) * 0.0010
        x = p0[0] + (corner_in[0] - p0[0]) * t - bend
        y = p0[1] + (corner_in[1] - p0[1]) * t + bend * 0.45
        points.append([_clamp(x), _clamp(y)])

    # 折笔顿锋圆滑弧
    turn_steps = 5
    for i in range(turn_steps):
        t = i / turn_steps
        inv = 1.0 - t
        x = inv * inv * corner_in[0] + 2.0 * inv * t * p1[0] + t * t * corner_out[0]
        y = inv * inv * corner_in[1] + 2.0 * inv * t * p1[1] + t * t * corner_out[1]
        points.append([_clamp(x), _clamp(y)])

    seg2_steps = 15
    for i in range(seg2_steps + 1):
        t = i / seg2_steps
        arc = math.sin(math.pi * t) * size * 0.08
        x = corner_out[0] + (p2[0] - corner_out[0]) * t + arc * 0.32
        y = corner_out[1] + (p2[1] - corner_out[1]) * t + arc
        points.append([_clamp(x), _clamp(y)])

    return Stroke(kind="check", points=points, width=3.1, opacity=0.95, taper=True)


def _build_bracket_stroke(anchor: Rect, box: Rect, seed: str) -> Stroke:
    """手绘侧边括号：加密平滑采样，自动朝向批注框外侧紧贴包住字迹段落。"""
    rng = _make_rng(seed)
    on_right = box.cx >= anchor.cx
    side = 1.0 if on_right else -1.0

    edge_x = (anchor.x2 + 0.007) if on_right else (anchor.x - 0.007)
    hook_w = rng.uniform(0.010, 0.014)
    y0 = anchor.y - 0.003
    y1 = anchor.y2 + 0.003
    h = max(0.024, y1 - y0)

    top_in = (edge_x - side * hook_w, y0 + rng.uniform(-0.001, 0.001))
    top_corner = (edge_x + side * rng.uniform(-0.001, 0.0015), y0 + h * 0.06)
    bot_corner = (edge_x + side * rng.uniform(-0.001, 0.0015), y1 - h * 0.06)
    bot_in = (edge_x - side * hook_w, y1 + rng.uniform(-0.001, 0.001))

    points: list[list[float]] = []
    hook_steps = 6
    for i in range(hook_steps):
        t = i / float(hook_steps)
        x = top_in[0] + (top_corner[0] - top_in[0]) * t
        y = top_in[1] + (top_corner[1] - top_in[1]) * t - math.sin(math.pi * t) * 0.0010
        points.append([_clamp(x), _clamp(y)])

    bow = side * rng.uniform(0.0018, 0.0042)
    stem_steps = 18
    for i in range(stem_steps):
        t = i / float(stem_steps)
        x = top_corner[0] + (bot_corner[0] - top_corner[0]) * t + bow * math.sin(math.pi * t)
        y = top_corner[1] + (bot_corner[1] - top_corner[1]) * t
        points.append([_clamp(x), _clamp(y)])

    for i in range(hook_steps + 1):
        t = i / float(hook_steps)
        x = bot_corner[0] + (bot_in[0] - bot_corner[0]) * t
        y = bot_corner[1] + (bot_in[1] - bot_corner[1]) * t + math.sin(math.pi * t) * 0.0010
        points.append([_clamp(x), _clamp(y)])

    return Stroke(kind="bracket", points=points, width=2.7, opacity=0.92, taper=True)
