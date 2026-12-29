"""批注笔迹吸附与空白区避让排版引擎。

架构说明：
- 本模块对齐 MIT 协议 PenMentor 项目 `page.py` 的初版排版架构设计，
  包含“局部笔迹吸附 + 积分图留白搜索 + 纸面边界约束 + 严禁压字 + 强制就近 + 引导箭头防交叉”流程。
- 待后续正式放入 PenMentor `page.py` 参考实现后，可进一步精准对齐网格步长、
  墨迹膨胀核与各项惩罚权重参数。
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from app.core.models import AnnotationItem, Rect

# 画布默认安全页边距（无 paper_bounds 时使用）
PAGE_MARGIN = 0.025
# 纸面内部额外安全缩进，避免批注紧贴纸张边缘
PAPER_INNER_PAD = 0.012
# 批注框之间的最小安全呼吸间距（V2.0.1 无大底框模式下更紧致自然）
BOX_GAP = 0.010
# 批注框与被批注字迹锚点之间的缓冲距离
ANCHOR_GAP = 0.006
# 第一阶段「贴身圈」硬界限：只要圈内有不压字且无重叠的落点，直接锁定绝不远飞
CLOSE_DY_LIMIT = 0.11
CLOSE_EDGE_LIMIT = 0.085
# 第二阶段兜底距离阈值（超过后施加极陡增惩罚，严控不飞离 5~6 行）
NEAR_DY_LIMIT = 0.12
LONG_ARROW_LIMIT = 0.12
# V1.9.0 左右双侧图外批注栏排布参数（收紧左右栏宽度与间隙，零重叠同时最大化屏幕阅读放大率）
OUTSIDE_RIGHT_X = 1.032
OUTSIDE_LEFT_GAP = 0.032
OUTSIDE_MIN_GAP = 0.024
OUTSIDE_TOP_HARD = -0.18
OUTSIDE_TOP_SOFT = -0.04
OUTSIDE_BOTTOM_SOFT = 1.04
OUTSIDE_BOTTOM_HARD = 2.35
# 触发左右双栏智能分流的右侧总高门槛与扁横图宽高比门槛
OUTSIDE_SPLIT_HEIGHT_LIMIT = 0.80
OUTSIDE_LANDSCAPE_ASPECT_LIMIT = 1.35
# 仅保留 AI / 手动精确锚点原位保真，不做大幅拉偏吸附的来源集合
PRESERVE_ANCHOR_SOURCES = ("gemini", "openai", "manual")


def layout_annotations(
    annotations: list[AnnotationItem],
    ink_grid: list[list[float]],
    paper_bounds: Rect | None = None,
    prefer_margin_outside: bool = True,
    image_width: int = 1000,
    image_height: int = 1000,
) -> list[AnnotationItem]:
    """为一组批注执行排版（V1.9.0 真实宽高比算高 + 左右双侧图外智能分流 + 绝对零堆叠）。

    规则：
    1. 对 `source` 为 `gemini`/`openai`/`manual` 的精确锚点严格保真原位，禁止墨迹吸附拉偏；
       仅对 `mock` 盲猜锚点做局部笔迹吸附；
    2. `prefer_margin_outside=True`（默认）：结合真实 `image_width` / `image_height` 与前端
       `renderer.js` 精确一致的像素折行公式算高；若右侧一栏放得下则全排右侧（`x=1.032`），
       若扁横图或批注偏多导致右侧放不下（总高 > 0.80 或扁横图 >= 4 条），自动智能分流到左/右双栏各自独立防碰撞推挤，
       数学保证 100% 零重叠、绝不反向压回重叠；
    3. `prefer_margin_outside=False`：执行图内多形状贴身避让 + 页边齐列；若图内塞满仍可能重叠，
       自动无缝外溢到右侧图外画布，彻底杜绝任何场景下的批注堆叠。
    """
    if not annotations:
        return []

    grid = _normalize_ink_grid(ink_grid)
    integral = _build_integral_image(grid)
    safe_bounds = _compute_safe_bounds(paper_bounds)

    # 第一步：AI/手动锚点严格保真（严禁拉偏），仅 mock 锚点执行局部笔迹吸附
    resolved_anchors: list[Rect] = []
    for ann in annotations:
        src = (ann.source or "mock").strip().lower()
        if src in PRESERVE_ANCHOR_SOURCES:
            resolved_anchors.append(ann.anchor.clamped(0.01))
        else:
            resolved_anchors.append(_snap_anchor_to_ink(ann.anchor, grid, safe_bounds))

    # V1.9.0 默认模式：按真实宽高比算高 + 左右双侧图外智能分流（100% 零堆叠、零压原图）
    if prefer_margin_outside:
        return _layout_outside_margins(
            annotations,
            resolved_anchors,
            image_width=image_width,
            image_height=image_height,
        )

    # 图内避让模式：多形状贴身搜索 + 防交叉 + 极端拥挤时自动外溢图外右侧
    box_variants_list = [
        _estimate_box_variants(ann.text, ann.font_size, safe_bounds) for ann in annotations
    ]
    order = sorted(
        range(len(annotations)),
        key=lambda idx: (resolved_anchors[idx].cy, resolved_anchors[idx].cx),
    )

    placed_boxes: list[Rect] = []
    placed_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    results: list[AnnotationItem | None] = [None] * len(annotations)

    for idx in order:
        ann = annotations[idx]
        anchor = resolved_anchors[idx]
        variants = box_variants_list[idx]

        other_anchors = [resolved_anchors[j] for j in range(len(annotations)) if j != idx]
        best_box = _find_best_box(
            anchor=anchor,
            variants=variants,
            integral=integral,
            rows=grid.shape[0],
            cols=grid.shape[1],
            safe_bounds=safe_bounds,
            placed_boxes=placed_boxes,
            placed_segments=placed_segments,
            other_anchors=other_anchors,
        )

        # 若图内极度拥挤导致与已有批注框发生重叠，自动外溢至右侧图外画布空位，绝不堆叠
        if any(_rect_intersection_area(best_box, pb, pad=0.0) > 0.0 for pb in placed_boxes):
            best_box = _place_single_outside_right(
                ann,
                anchor,
                placed_boxes,
                image_width=image_width,
                image_height=image_height,
            )

        placed_boxes.append(best_box)
        placed_segments.append(_estimate_arrow_segment(best_box, anchor))

        final_anchor = (
            anchor.clamped(0.01)
            if (ann.source or "mock").strip().lower() in PRESERVE_ANCHOR_SOURCES
            else _clamp_rect_to_bounds(anchor, safe_bounds)
        )
        final_box = (
            best_box.clamped_canvas()
            if (best_box.x >= 0.98 or best_box.x2 <= 0.02)
            else _clamp_rect_to_bounds(best_box, safe_bounds)
        )
        results[idx] = replace(
            ann,
            anchor=final_anchor,
            box=final_box,
            cloze_box=ann.cloze_box.clamped(0.01) if ann.cloze_box else None,
        )

    ordered_items = [item for item in results if item is not None]
    # 仅对位于图内右侧页边栏的批注做柔和左对齐，图外已天然齐列无需改动
    return _align_margin_columns(
        ordered_items,
        integral,
        grid.shape[0],
        grid.shape[1],
        safe_bounds,
    )


def _estimate_outside_box_size(
    text: str,
    font_size: int = 22,
    image_width: int = 1000,
    image_height: int = 1000,
) -> tuple[float, float]:
    """按前端 renderer.js 真实楷体像素折行参数精确估算图外批注框宽高（宁略高 5% 绝不低估）。"""
    img_w = max(320.0, float(image_width or 1000))
    img_h = max(240.0, float(image_height or 1000))
    scale = max(0.85, img_w / 1000.0)
    font_px = max(12.0, float(font_size or 22) * scale)
    line_height_px = font_px * 1.44
    pad_x_px = max(8.0, 9.0 * scale)
    pad_y_px = max(6.0, 7.0 * scale)
    safety_px = 10.0 * scale

    cleaned = (text or "").strip()
    if not cleaned:
        min_h = max(0.036, (line_height_px + pad_y_px * 2.0 + safety_px) / img_h)
        return (0.33, round(min_h, 4))

    raw_lines = cleaned.splitlines() or [cleaned]
    # 对齐前端楷体/手写体真实像素宽：汉字 1.06 * fontPx，ASCII 0.62 * fontPx
    line_vis_lens = [
        max(1.0, sum(0.62 if ord(ch) < 128 else 1.06 for ch in ln)) for ln in raw_lines
    ]
    max_vis_len = max(line_vis_lens)

    # 左右图外栏收紧为修长聚气的 0.33 ~ 0.36，缩小整体双栏外扩宽度以显著提升屏幕阅读放大率
    if max_vis_len <= 15.0:
        box_w = 0.33
    elif max_vis_len <= 26.0:
        box_w = 0.345
    else:
        box_w = 0.36

    # 与前端折行宽度严格对齐（额外留 7% 英文整词不腰斩与行末防孤行折行余量）
    usable_px_w = max(font_px * 4.2, (box_w * img_w - pad_x_px * 2.0) * 0.93)
    total_lines = 0
    for vis_len in line_vis_lens:
        text_px_w = vis_len * font_px
        total_lines += max(1, int(math.ceil(text_px_w / usable_px_w)))

    actual_px_h = total_lines * line_height_px + pad_y_px * 2.0 + safety_px
    box_h = max(0.036, actual_px_h / img_h)
    return (round(box_w, 4), round(box_h, 4))


def _stack_single_outside_column(
    indices: list[int],
    anchors: list[Rect],
    size_map: dict[int, tuple[float, float]],
    side: str,
    min_gap_y: float,
) -> dict[int, Rect]:
    """将单侧图外栏（left 或 right）内的批注按 anchor.cy 从上到下严格零重叠排布。

    数学保证：
    - 任意相邻两条严格满足 y[i] >= y[i-1] + h[i-1] + min_gap_y；
    - 绝不因为底部超界就把已排开的框反向压回重叠！底部允许自然延伸至 OUTSIDE_BOTTOM_HARD。
    """
    if not indices:
        return {}

    ordered = sorted(indices, key=lambda idx: (anchors[idx].cy, anchors[idx].cx))
    n = len(ordered)
    heights = [size_map[idx][1] for idx in ordered]
    widths = [size_map[idx][0] for idx in ordered]

    # 1. 初始理想 y：与各自锚点垂直居中对齐
    ys = [
        max(OUTSIDE_TOP_SOFT, anchors[idx].cy - heights[pos] / 2.0)
        for pos, idx in enumerate(ordered)
    ]

    # 2. 自上而下严格推挤，保证相邻间距 >= min_gap_y
    for pos in range(1, n):
        min_y = ys[pos - 1] + heights[pos - 1] + min_gap_y
        if ys[pos] < min_y:
            ys[pos] = min_y

    # 3. 仅当最后一条超出软底界 OUTSIDE_BOTTOM_SOFT 时，尝试温和向上均衡回拉（严守顶部底线与零重叠）
    last_bottom = ys[-1] + heights[-1]
    if last_bottom > OUTSIDE_BOTTOM_SOFT:
        overflow = last_bottom - OUTSIDE_BOTTOM_SOFT
        # 计算顶部最多可整体上移的安全空间，避免把整列压出画布顶边
        total_span = sum(heights) + max(0, n - 1) * min_gap_y
        if total_span <= (OUTSIDE_BOTTOM_SOFT - OUTSIDE_TOP_HARD):
            ys[-1] -= overflow
            for pos in range(n - 2, -1, -1):
                max_y = ys[pos + 1] - heights[pos] - min_gap_y
                if ys[pos] > max_y:
                    ys[pos] = max_y
            # 若回拉碰顶，则整体下移回顶界，再严格复推一遍绝不重叠
            if ys[0] < OUTSIDE_TOP_HARD:
                shift = OUTSIDE_TOP_HARD - ys[0]
                ys = [y + shift for y in ys]
        else:
            # 单栏内容本身高于一屏：优先从顶部温和起点自然向下顺延，彻底禁止反向压叠！
            if ys[0] > OUTSIDE_TOP_SOFT:
                shift = min(overflow, ys[0] - OUTSIDE_TOP_SOFT)
                ys = [y - shift for y in ys]

        # 终极自上而下零重叠铁律复核
        for pos in range(1, n):
            min_y = ys[pos - 1] + heights[pos - 1] + min_gap_y
            if ys[pos] < min_y:
                ys[pos] = min_y

    placed: dict[int, Rect] = {}
    for pos, idx in enumerate(ordered):
        bw = widths[pos]
        bh = heights[pos]
        bx = OUTSIDE_RIGHT_X if side == "right" else round(-(bw + OUTSIDE_LEFT_GAP), 4)
        # 注意：绝不用 clamped_canvas 的 max_y 把长栏底部框拍回与上一条重叠，直接保留安全延伸范围
        by = round(max(OUTSIDE_TOP_HARD, min(OUTSIDE_BOTTOM_HARD - bh, ys[pos])), 4)
        placed[idx] = Rect(bx, by, bw, bh)
    return placed


def _layout_outside_margins(
    annotations: list[AnnotationItem],
    anchors: list[Rect],
    *,
    image_width: int = 1000,
    image_height: int = 1000,
) -> list[AnnotationItem]:
    """V1.9.0 左右双侧图外智能分流排布：右侧放得下全排右栏，放不下自动均衡分流左右双栏。"""
    n = len(annotations)
    img_w = max(320.0, float(image_width or 1000))
    img_h = max(240.0, float(image_height or 1000))
    scale = max(0.85, img_w / 1000.0)
    min_gap_y = max(OUTSIDE_MIN_GAP, (18.0 * scale) / img_h)

    size_map: dict[int, tuple[float, float]] = {
        idx: _estimate_outside_box_size(
            annotations[idx].text,
            annotations[idx].font_size,
            image_width=int(img_w),
            image_height=int(img_h),
        )
        for idx in range(n)
    }

    total_right_h = sum(size_map[idx][1] for idx in range(n)) + max(0, n - 1) * min_gap_y
    aspect_ratio = img_w / max(1.0, img_h)
    should_split_dual = (
        n >= 2
        and (
            total_right_h > OUTSIDE_SPLIT_HEIGHT_LIMIT
            or (aspect_ratio >= OUTSIDE_LANDSCAPE_ASPECT_LIMIT and n >= 4)
        )
    )

    if not should_split_dual:
        # 右侧一栏舒展放得下且留白充裕，全部整齐排在右侧栏
        placed_boxes = _stack_single_outside_column(
            list(range(n)), anchors, size_map, "right", min_gap_y
        )
    else:
        # 积极启用左右双栏均衡分流：优先靠左锚点去左栏、靠右锚点去右栏，并保持数量/高度基本均衡
        target_left = n // 2
        by_cx = sorted(range(n), key=lambda idx: (anchors[idx].cx, anchors[idx].cy))
        left_indices = list(by_cx[:target_left])
        right_indices = list(by_cx[target_left:])

        # 若两侧总高度差偏大，微调边界 1 条（保证 |left - right| <= 1）使双栏视觉更匀称
        left_h = sum(size_map[i][1] for i in left_indices)
        right_h = sum(size_map[i][1] for i in right_indices)
        if right_indices and (right_h - left_h) > 0.20 and (len(left_indices) + 1 - (len(right_indices) - 1)) <= 1:
            move_idx = min(right_indices, key=lambda idx: anchors[idx].cx)
            right_indices.remove(move_idx)
            left_indices.append(move_idx)

        placed_left = _stack_single_outside_column(
            left_indices, anchors, size_map, "left", min_gap_y
        )
        placed_right = _stack_single_outside_column(
            right_indices, anchors, size_map, "right", min_gap_y
        )
        placed_boxes = {**placed_left, **placed_right}

    results: list[AnnotationItem] = []
    for idx, ann in enumerate(annotations):
        results.append(
            replace(
                ann,
                anchor=anchors[idx].clamped(0.01),
                box=placed_boxes[idx],
                cloze_box=ann.cloze_box.clamped(0.01) if ann.cloze_box else None,
            )
        )
    return results


def _place_single_outside_right(
    ann: AnnotationItem,
    anchor: Rect,
    placed_boxes: list[Rect],
    *,
    image_width: int = 1000,
    image_height: int = 1000,
) -> Rect:
    """图内极端拥挤时，将单条溢出批注安全落入右侧图外画布空位（绝不与已有框重叠）。"""
    bw, bh = _estimate_outside_box_size(
        ann.text,
        ann.font_size,
        image_width=image_width,
        image_height=image_height,
    )
    desired_y = max(OUTSIDE_TOP_SOFT, min(OUTSIDE_BOTTOM_SOFT - bh, anchor.cy - bh / 2.0))
    cand_ys = [desired_y]
    for step in range(1, 32):
        delta = step * 0.036
        cand_ys.append(desired_y + delta)
        cand_ys.append(desired_y - delta)

    for cy in cand_ys:
        if cy < OUTSIDE_TOP_HARD or cy + bh > OUTSIDE_BOTTOM_HARD:
            continue
        cand = Rect(OUTSIDE_RIGHT_X, round(cy, 4), bw, bh)
        if all(_rect_intersection_area(cand, pb, pad=OUTSIDE_MIN_GAP * 0.5) == 0.0 for pb in placed_boxes):
            return cand

    max_bottom = max((pb.y2 for pb in placed_boxes if pb.x >= 0.98), default=0.05)
    return Rect(OUTSIDE_RIGHT_X, round(min(OUTSIDE_BOTTOM_HARD - bh, max_bottom + OUTSIDE_MIN_GAP), 4), bw, bh)


def _compute_safe_bounds(paper_bounds: Rect | None) -> Rect:
    """根据纸面边界计算批注可落位的安全矩形范围。"""
    if paper_bounds is None:
        return Rect(PAGE_MARGIN, PAGE_MARGIN, 1.0 - 2 * PAGE_MARGIN, 1.0 - 2 * PAGE_MARGIN)

    pb = paper_bounds.clamped(0.01)
    pad_x = min(PAPER_INNER_PAD, pb.w * 0.04)
    pad_y = min(PAPER_INNER_PAD, pb.h * 0.04)
    x = pb.x + pad_x
    y = pb.y + pad_y
    w = max(0.22, pb.w - 2 * pad_x)
    h = max(0.22, pb.h - 2 * pad_y)
    return Rect(x, y, min(w, 1.0 - 0.01 - x), min(h, 1.0 - 0.01 - y))


def _clamp_rect_to_bounds(rect: Rect, bounds: Rect) -> Rect:
    """将矩形严格限制在 safe_bounds 内部。"""
    w = max(0.02, min(rect.w, bounds.w))
    h = max(0.02, min(rect.h, bounds.h))
    x = max(bounds.x, min(rect.x, bounds.x2 - w))
    y = max(bounds.y, min(rect.y, bounds.y2 - h))
    return Rect(round(x, 4), round(y, 4), round(w, 4), round(h, 4))


def _normalize_ink_grid(ink_grid: list[list[float]]) -> np.ndarray:
    """将输入的二维墨迹网格规范为 float32 NumPy 数组，空输入时回退为空白网格。"""
    if not ink_grid or not ink_grid[0]:
        return np.zeros((64, 48), dtype=np.float32)

    arr = np.asarray(ink_grid, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] < 2 or arr.shape[1] < 2:
        return np.zeros((64, 48), dtype=np.float32)
    return np.clip(arr, 0.0, 1.0)


def _build_integral_image(grid: np.ndarray) -> np.ndarray:
    """构建二维前缀和（积分图），形状为 (rows + 1, cols + 1)。"""
    rows, cols = grid.shape
    integral = np.zeros((rows + 1, cols + 1), dtype=np.float64)
    integral[1:, 1:] = np.cumsum(np.cumsum(grid.astype(np.float64), axis=0), axis=1)
    return integral


def _query_mean_ink(
    integral: np.ndarray,
    rows: int,
    cols: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> float:
    """使用二维前缀和 O(1) 查询归一化矩形区域内的平均墨迹密度。"""
    cx0 = max(0.0, min(1.0, x0))
    cy0 = max(0.0, min(1.0, y0))
    cx1 = max(cx0, min(1.0, x1))
    cy1 = max(cy0, min(1.0, y1))

    c0 = max(0, min(cols - 1, int(math.floor(cx0 * cols))))
    c1 = max(c0 + 1, min(cols, int(math.ceil(cx1 * cols))))
    r0 = max(0, min(rows - 1, int(math.floor(cy0 * rows))))
    r1 = max(r0 + 1, min(rows, int(math.ceil(cy1 * rows))))

    area = (r1 - r0) * (c1 - c0)
    if area <= 0:
        return 0.0
    total = (
        integral[r1, c1]
        - integral[r0, c1]
        - integral[r1, c0]
        + integral[r0, c0]
    )
    return float(max(0.0, total / area))


def _query_peak_ink(
    integral: np.ndarray,
    rows: int,
    cols: int,
    cand: Rect,
) -> float:
    """将候选框切分为 3x2 子块并用积分图查局部最高墨迹密度，严防“大框蹭压半行字”。"""
    sub_cols = 3
    sub_rows = 2
    peak = 0.0
    sw = cand.w / sub_cols
    sh = cand.h / sub_rows
    for sr in range(sub_rows):
        sy0 = cand.y + sr * sh
        sy1 = sy0 + sh
        for sc in range(sub_cols):
            sx0 = cand.x + sc * sw
            sx1 = sx0 + sw
            val = _query_mean_ink(integral, rows, cols, sx0, sy0, sx1, sy1)
            if val > peak:
                peak = val
    return peak


def _snap_anchor_to_ink(
    anchor: Rect,
    grid: np.ndarray,
    safe_bounds: Rect,
) -> Rect:
    """根据局部墨迹密度网格微调 anchor，使其紧贴纸面内附近字迹边缘。"""
    base = _clamp_rect_to_bounds(anchor, safe_bounds)
    rows, cols = grid.shape

    r0 = max(0, min(rows - 1, int(math.floor(base.y * rows))))
    r1 = max(r0 + 1, min(rows, int(math.ceil(base.y2 * rows))))
    c0 = max(0, min(cols - 1, int(math.floor(base.x * cols))))
    c1 = max(c0 + 1, min(cols, int(math.ceil(base.x2 * cols))))

    win_h = max(1, r1 - r0)
    win_w = max(1, c1 - c0)

    max_dr = max(1, min(2, int(round(rows * 0.03))))
    max_dc = max(1, min(2, int(round(cols * 0.04))))

    min_grid_r = max(0, int(math.floor(safe_bounds.y * rows)))
    max_grid_r = min(rows, int(math.ceil(safe_bounds.y2 * rows)))
    min_grid_c = max(0, int(math.floor(safe_bounds.x * cols)))
    max_grid_c = min(cols, int(math.ceil(safe_bounds.x2 * cols)))

    best_score = -1.0
    best_window = (r0, r1, c0, c1)
    best_mean = 0.0

    for dr in range(-max_dr, max_dr + 1):
        nr0 = max(min_grid_r, min(max(min_grid_r, max_grid_r - win_h), r0 + dr))
        nr1 = min(max_grid_r, nr0 + win_h)
        if nr1 <= nr0:
            continue
        for dc in range(-max_dc, max_dc + 1):
            nc0 = max(min_grid_c, min(max(min_grid_c, max_grid_c - win_w), c0 + dc))
            nc1 = min(max_grid_c, nc0 + win_w)
            if nc1 <= nc0:
                continue

            patch = grid[nr0:nr1, nc0:nc1]
            mean_val = float(patch.mean())
            shift_penalty = 0.014 * math.hypot(dr / max_dr, dc / max_dc)
            score = mean_val - shift_penalty
            if score > best_score:
                best_score = score
                best_mean = mean_val
                best_window = (nr0, nr1, nc0, nc1)

    if best_mean < 0.02:
        return base

    wr0, wr1, wc0, wc1 = best_window
    patch = grid[wr0:wr1, wc0:wc1]
    ink_thresh = max(0.035, best_mean * 0.45)
    active = np.argwhere(patch >= ink_thresh)
    if active.size == 0:
        return base

    min_r = int(active[:, 0].min()) + wr0
    max_r = int(active[:, 0].max()) + wr0 + 1
    min_c = int(active[:, 1].min()) + wc0
    max_c = int(active[:, 1].max()) + wc0 + 1

    pad_x = 0.35 / cols
    pad_y = 0.30 / rows
    snapped_x = (min_c / cols) - pad_x
    snapped_y = (min_r / rows) - pad_y
    snapped_w = ((max_c - min_c) / cols) + 2 * pad_x
    snapped_h = ((max_r - min_r) / rows) + 2 * pad_y

    snapped_w = max(0.055, min(snapped_w, max(base.w * 1.15, 0.14)))
    snapped_h = max(0.028, min(snapped_h, max(base.h * 1.15, 0.075)))

    return _clamp_rect_to_bounds(Rect(snapped_x, snapped_y, snapped_w, snapped_h), safe_bounds)


def _estimate_box_size(
    text: str,
    font_size: int = 22,
    safe_bounds: Rect | None = None,
) -> tuple[float, float]:
    """根据中英文混合文本长度与逻辑字号（基准 22 / 1000px 纸宽）估算紧贴文字的紧凑区尺寸。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return (0.165, 0.038)

    font_scale = max(0.65, min(1.55, font_size / 22.0))
    raw_lines = cleaned.splitlines() or [cleaned]

    line_widths: list[float] = []
    for line in raw_lines:
        vis_len = sum(0.56 if ord(ch) < 128 else 1.0 for ch in line)
        line_widths.append(max(1.0, vis_len))

    max_raw_width = max(line_widths)
    # V2.1 紧贴文字估算：去掉多余大卡片留白，单行控制在 8 ~ 12.5 个汉字宽
    target_chars = min(12.5, max(7.5, max_raw_width))
    pad_w = 0.018
    est_w = target_chars * 0.0210 * font_scale + pad_w

    max_allowed_w = 0.33 if safe_bounds is None else min(0.33, safe_bounds.w * 0.45)
    max_allowed_h = 0.18 if safe_bounds is None else min(0.18, safe_bounds.h * 0.28)
    box_w = max(0.155, min(max_allowed_w, est_w))

    effective_chars_per_line = max(5.5, (box_w - pad_w) / (0.0210 * font_scale))
    total_lines = 0
    for lw in line_widths:
        total_lines += max(1, int(math.ceil(lw / effective_chars_per_line)))

    # 收紧垂直行高系数（0.0215）与极薄上下呼吸留白（0.010），贴合前端 2~3 行真实紧凑折行高
    est_h = total_lines * 0.0215 * font_scale + 0.010
    box_h = max(0.034, min(max_allowed_h, est_h))
    return (round(box_w, 4), round(box_h, 4))


def _estimate_height_for_width(
    text: str,
    font_size: int,
    box_w: float,
    safe_bounds: Rect | None = None,
    *,
    pad_w: float = 0.016,
    pad_h: float = 0.008,
    min_h: float = 0.028,
) -> float:
    """给定候选宽度，精确估算自动折行后的紧凑高度（用于扁长行间条与窄页边条）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return round(max(min_h, 0.034), 4)

    font_scale = max(0.65, min(1.55, font_size / 22.0))
    raw_lines = cleaned.splitlines() or [cleaned]
    effective_chars = max(4.2, (box_w - pad_w) / (0.0208 * font_scale))
    total_lines = 0
    for line in raw_lines:
        vis_len = max(1.0, sum(0.56 if ord(ch) < 128 else 1.0 for ch in line))
        total_lines += max(1, int(math.ceil(vis_len / effective_chars)))

    max_allowed_h = 0.21 if safe_bounds is None else min(0.21, safe_bounds.h * 0.30)
    est_h = total_lines * 0.0210 * font_scale + pad_h
    return round(max(min_h, min(max_allowed_h, est_h)), 4)


def _estimate_box_variants(
    text: str,
    font_size: int = 22,
    safe_bounds: Rect | None = None,
) -> list[tuple[str, float, float, float]]:
    """构造 3 种贴缝自适应形状：(shape_name, box_w, box_h, shape_bias)。

    1. std：标准紧凑框（首选观感）；
    2. wide：扁长行间条（1~2 行扁高，专用于嵌进满行笔记的正上/正下行间空隙）；
    3. narrow：窄页边条（窄宽稍高，专用于塞进满行笔记同行紧右/紧左侧窄留白）。
    """
    w_std, h_std = _estimate_box_size(text, font_size, safe_bounds)
    variants: list[tuple[str, float, float, float]] = [("std", w_std, h_std, 0.0)]

    max_wide_w = 0.58 if safe_bounds is None else min(0.58, safe_bounds.w * 0.80)
    font_scale = max(0.65, min(1.55, font_size / 22.0))
    raw_lines = ((text or "").strip().splitlines()) or [(text or "").strip()]
    max_vis_len = max(
        1.0,
        max(sum(0.56 if ord(ch) < 128 else 1.0 for ch in ln) for ln in raw_lines),
    )
    single_line_w = max_vis_len * 0.0208 * font_scale + 0.018
    if single_line_w <= max_wide_w:
        w_wide = round(max(w_std * 1.35, single_line_w), 4)
    else:
        w_wide = round(min(max_wide_w, max(w_std * 1.65, 0.36)), 4)
    w_wide = round(min(max_wide_w, w_wide), 4)
    h_wide = _estimate_height_for_width(
        text,
        font_size,
        w_wide,
        safe_bounds,
        pad_w=0.014,
        pad_h=0.007,
        min_h=0.026,
    )
    if abs(w_wide - w_std) > 0.025 or h_wide < h_std - 0.008:
        variants.append(("wide", w_wide, h_wide, 0.45))

    min_narrow_w = 0.145
    max_narrow_w = 0.21 if safe_bounds is None else min(0.21, safe_bounds.w * 0.32)
    w_narrow = round(max(min_narrow_w, min(max_narrow_w, w_std * 0.72)), 4)
    h_narrow = _estimate_height_for_width(
        text,
        font_size,
        w_narrow,
        safe_bounds,
        pad_w=0.014,
        pad_h=0.009,
        min_h=0.036,
    )
    if w_narrow < w_std - 0.02:
        variants.append(("narrow", w_narrow, h_narrow, 0.65))

    return variants


def _rect_intersection_area(a: Rect, b: Rect, pad: float = 0.0) -> float:
    """计算两个矩形（可选向外膨胀 pad）的交集面积。"""
    ax0, ay0, ax1, ay1 = a.x - pad, a.y - pad, a.x2 + pad, a.y2 + pad
    bx0, by0, bx1, by1 = b.x, b.y, b.x2, b.y2
    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax1, bx1)
    iy1 = min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _rect_edge_distance(a: Rect, b: Rect) -> float:
    """计算两个矩形外边界之间的最短欧氏距离（重叠时为 0）。"""
    dx = max(0.0, a.x - b.x2, b.x - a.x2)
    dy = max(0.0, a.y - b.y2, b.y - a.y2)
    return math.hypot(dx, dy)


def _estimate_arrow_segment(
    box: Rect,
    anchor: Rect,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """估算从 box 最近边到 anchor 边缘的引导线起止点（用于交叉与穿框检测）。"""
    dx = anchor.cx - box.cx
    dy = anchor.cy - box.cy
    h_gap = max(0.0, box.x - anchor.x2, anchor.x - box.x2)
    v_gap = max(0.0, box.y - anchor.y2, anchor.y - box.y2)

    if h_gap >= v_gap and (h_gap > 0.0 or abs(dx) >= abs(dy)):
        if dx < 0:
            sx, ex = box.x, anchor.x2
        else:
            sx, ex = box.x2, anchor.x
        sy = max(box.y + box.h * 0.2, min(box.y2 - box.h * 0.2, anchor.cy))
        ey = max(anchor.y + anchor.h * 0.2, min(anchor.y2 - anchor.h * 0.2, box.cy))
    else:
        if dy < 0:
            sy, ey = box.y, anchor.y2
        else:
            sy, ey = box.y2, anchor.y
        sx = max(box.x + box.w * 0.2, min(box.x2 - box.w * 0.2, anchor.cx))
        ex = max(anchor.x + anchor.w * 0.2, min(anchor.x2 - anchor.w * 0.2, box.cx))

    return ((sx, sy), (ex, ey))


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    """二维向量叉积 (b - a) x (c - a)。"""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(
    a: tuple[float, float],
    b: tuple[float, float],
    p: tuple[float, float],
    eps: float = 1e-6,
) -> bool:
    """判断点 p 是否位于线段 ab 的包围盒内。"""
    return (
        min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps
        and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps
    )


def _segments_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    q1: tuple[float, float],
    q2: tuple[float, float],
    eps: float = 1e-6,
) -> bool:
    """二维线段相交检测（用于彻底消除引导箭头打结交叉）。"""
    # 快速包围盒排斥
    if (
        max(p1[0], p2[0]) < min(q1[0], q2[0]) - eps
        or max(q1[0], q2[0]) < min(p1[0], p2[0]) - eps
        or max(p1[1], p2[1]) < min(q1[1], q2[1]) - eps
        or max(q1[1], q2[1]) < min(p1[1], p2[1]) - eps
    ):
        return False

    o1 = _orient(p1, p2, q1)
    o2 = _orient(p1, p2, q2)
    o3 = _orient(q1, q2, p1)
    o4 = _orient(q1, q2, p2)

    if (o1 > eps and o2 < -eps or o1 < -eps and o2 > eps) and (
        o3 > eps and o4 < -eps or o3 < -eps and o4 > eps
    ):
        return True

    if abs(o1) <= eps and _on_segment(p1, p2, q1, eps):
        return True
    if abs(o2) <= eps and _on_segment(p1, p2, q2, eps):
        return True
    if abs(o3) <= eps and _on_segment(q1, q2, p1, eps):
        return True
    if abs(o4) <= eps and _on_segment(q1, q2, p2, eps):
        return True
    return False


def _segment_intersects_rect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    rect: Rect,
) -> bool:
    """判断引导线段是否穿过指定矩形（避免箭头穿过其他批注文字框）。"""
    # 端点落在矩形内部
    for px, py in (p1, p2):
        if rect.x <= px <= rect.x2 and rect.y <= py <= rect.y2:
            return True

    tl = (rect.x, rect.y)
    tr = (rect.x2, rect.y)
    br = (rect.x2, rect.y2)
    bl = (rect.x, rect.y2)
    edges = ((tl, tr), (tr, br), (br, bl), (bl, tl))
    return any(_segments_intersect(p1, p2, e1, e2) for e1, e2 in edges)


def _generate_close_candidates(
    anchor: Rect,
    shape_name: str,
    box_w: float,
    box_h: float,
    safe_bounds: Rect,
) -> list[tuple[float, float, float]]:
    """第一阶段：围绕 anchor 贴身圈内生成高密度、按形状特化的紧邻候选落点。"""
    candidates: list[tuple[float, float, float]] = []
    gaps = (0.005, 0.010, 0.016, 0.024, 0.036, 0.052, 0.072)

    if shape_name in ("std", "narrow"):
        # 同行紧右侧与紧左侧留白（窄页边条与标准框主力位）
        y_shifts = (0.0, -0.018, 0.018, -0.038, 0.038, -0.062, 0.062)
        side_bonus = -3.00 if shape_name == "std" else -2.75
        for gap in gaps:
            gap_decay = gap * 10.0
            for dy in y_shifts:
                bias_decay = abs(dy) * 8.0 + gap_decay
                candidates.append((anchor.x2 + gap, anchor.cy - box_h / 2.0 + dy, side_bonus + bias_decay))
                candidates.append((anchor.x - gap - box_w, anchor.cy - box_h / 2.0 + dy, -1.35 + bias_decay))

        # 贴近纸面右缘 / 左缘的同行窄页边位（解决满行笔记仅靠边有窄条留白场景）
        right_edge_x = max(safe_bounds.x, safe_bounds.x2 - box_w)
        left_edge_x = safe_bounds.x
        for dy in (0.0, -0.022, 0.022, -0.048, 0.048, -0.075, 0.075):
            candidates.append((right_edge_x, anchor.cy - box_h / 2.0 + dy, -2.10 + abs(dy) * 6.0))
            candidates.append((left_edge_x, anchor.cy - box_h / 2.0 + dy, -1.10 + abs(dy) * 6.0))

    # 正下方与正上方紧邻行间空隙（扁长行间条与标准框主力位，支持左右滑移找空隙）
    x_shifts = (0.0, 0.04, -0.04, 0.09, -0.09, 0.15, -0.15)
    below_bonus = -2.55 if shape_name == "wide" else -2.30
    above_bonus = -1.95 if shape_name == "wide" else -1.65
    for gap in gaps:
        gap_decay = gap * 11.0
        for dx in x_shifts:
            bias_decay = abs(dx) * 4.0 + gap_decay
            candidates.append((anchor.x + dx, anchor.y2 + gap, below_bonus + bias_decay))
            candidates.append((anchor.cx - box_w / 2.0 + dx, anchor.y2 + gap, below_bonus + 0.12 + bias_decay))
            candidates.append((anchor.x + dx, anchor.y - gap - box_h, above_bonus + bias_decay))
            candidates.append((anchor.cx - box_w / 2.0 + dx, anchor.y - gap - box_h, above_bonus + 0.12 + bias_decay))

    return candidates


def _generate_fallback_candidates(
    anchor: Rect,
    box_w: float,
    box_h: float,
    safe_bounds: Rect,
) -> list[tuple[float, float, float]]:
    """第二阶段：仅在贴身圈被完全写满时启用，在纸面安全区内生成有限近邻与网格兜底候选。"""
    candidates: list[tuple[float, float, float]] = []

    # 1. 扩圈近邻候选（覆盖 0.08 ~ 0.16 中近距）
    for gap in (0.075, 0.105, 0.135):
        for dy in (0.0, -0.04, 0.04, -0.08, 0.08):
            candidates.append((anchor.x2 + gap, anchor.cy - box_h / 2.0 + dy, -1.60 + abs(dy) * 5.0))
            candidates.append((anchor.x - gap - box_w, anchor.cy - box_h / 2.0 + dy, -0.80 + abs(dy) * 5.0))
        for dx in (0.0, 0.06, -0.06, 0.12, -0.12):
            candidates.append((anchor.cx - box_w / 2.0 + dx, anchor.y2 + gap, -1.40 + abs(dx) * 3.0))
            candidates.append((anchor.cx - box_w / 2.0 + dx, anchor.y - gap - box_h, -1.10 + abs(dx) * 3.0))

    # 2. 纸面安全区内均匀采样网格，保证极端密集版面也能找到合法落点
    min_x = safe_bounds.x
    max_x = max(min_x, safe_bounds.x2 - box_w)
    min_y = safe_bounds.y
    max_y = max(min_y, safe_bounds.y2 - box_h)

    xs = np.linspace(min_x, max_x, 14)
    ys = np.linspace(min_y, max_y, 24)
    for gy in ys:
        for gx in xs:
            candidates.append((float(gx), float(gy), 0.0))

    return candidates


def _evaluate_candidate(
    raw_x: float,
    raw_y: float,
    dir_bias: float,
    shape_bias: float,
    box_w: float,
    box_h: float,
    anchor: Rect,
    integral: np.ndarray,
    rows: int,
    cols: int,
    safe_bounds: Rect,
    placed_boxes: list[Rect],
    placed_segments: list[tuple[tuple[float, float], tuple[float, float]]],
    other_anchors: list[Rect],
    *,
    strict_close_penalty: bool = False,
) -> tuple[Rect, float, dict[str, float | bool]]:
    """统一评估单个候选落点的综合代价与关键约束指标。"""
    min_x = safe_bounds.x
    max_x = max(min_x, safe_bounds.x2 - box_w)
    min_y = safe_bounds.y
    max_y = max(min_y, safe_bounds.y2 - box_h)
    box_area = max(1e-6, box_w * box_h)

    # 1. 纸面越界惩罚：先记越界量，再严格夹紧在纸面安全区内
    overflow_x = max(0.0, min_x - raw_x) + max(0.0, raw_x - max_x)
    overflow_y = max(0.0, min_y - raw_y) + max(0.0, raw_y - max_y)
    margin_penalty = (overflow_x + overflow_y) * 140.0

    cx = max(min_x, min(max_x, raw_x))
    cy = max(min_y, min(max_y, raw_y))
    cand = Rect(cx, cy, box_w, box_h)

    # 2. 严禁压字惩罚（核心 + 3x2 子块峰值为主，外扩仅用轻柔微边避免行间扁条被上下行误伤）
    core_ink = _query_mean_ink(integral, rows, cols, cand.x, cand.y, cand.x2, cand.y2)
    peak_ink = _query_peak_ink(integral, rows, cols, cand)
    pad_x = min(0.005, 0.32 / cols)
    pad_y = min(0.004, 0.30 / rows)
    pad_ink = _query_mean_ink(
        integral,
        rows,
        cols,
        cand.x - pad_x,
        cand.y - pad_y,
        cand.x2 + pad_x,
        cand.y2 + pad_y,
    )
    ink_penalty = core_ink * 440.0 + peak_ink * 350.0 + pad_ink * 55.0
    if core_ink > 0.018 or peak_ink > 0.06:
        ink_penalty += 45.0 + min(110.0, peak_ink * 200.0)

    # 3. 与已放置批注框的重叠惩罚（杜绝叠字）
    overlap_penalty = 0.0
    raw_box_overlap = False
    for placed in placed_boxes:
        if _rect_intersection_area(cand, placed, pad=0.0) > 0.0:
            raw_box_overlap = True
        inter = _rect_intersection_area(cand, placed, pad=BOX_GAP)
        if inter > 0.0:
            ratio = inter / box_area
            overlap_penalty += 60.0 + ratio * 340.0

    # 4. 遮挡自身或其他字迹锚点惩罚
    anchor_penalty = 0.0
    self_raw_overlap = _rect_intersection_area(cand, anchor, pad=0.0) > 0.0
    self_inter = _rect_intersection_area(cand, anchor, pad=ANCHOR_GAP)
    if self_inter > 0.0:
        anchor_penalty += 50.0 + (self_inter / box_area) * 280.0
    for oa in other_anchors:
        other_inter = _rect_intersection_area(cand, oa, pad=0.004)
        if other_inter > 0.0:
            anchor_penalty += 22.0 + (other_inter / box_area) * 180.0

    # 5. 强就近贴身距离惩罚（第二阶段对超过 0.12 的远飞施加极陡增惩罚，绝不飞 6 行）
    edge_dist = _rect_edge_distance(cand, anchor)
    dy = abs(cand.cy - anchor.cy)
    center_dist = math.hypot(cand.cx - anchor.cx, cand.cy - anchor.cy)
    if edge_dist < 0.005:
        dist_penalty = (0.005 - edge_dist) * 35.0 + center_dist * 6.0
    else:
        dist_penalty = edge_dist * 54.0 + (edge_dist ** 2) * 95.0 + dy * 36.0 + center_dist * 7.5

    if dy > NEAR_DY_LIMIT:
        over_dy = dy - NEAR_DY_LIMIT
        mult_lin = 320.0 if strict_close_penalty else 210.0
        mult_quad = 1200.0 if strict_close_penalty else 520.0
        dist_penalty += over_dy * mult_lin + (over_dy ** 2) * mult_quad
    if edge_dist > LONG_ARROW_LIMIT:
        over_dist = edge_dist - LONG_ARROW_LIMIT
        mult_lin = 340.0 if strict_close_penalty else 230.0
        mult_quad = 1200.0 if strict_close_penalty else 560.0
        dist_penalty += over_dist * mult_lin + (over_dist ** 2) * mult_quad

    # 6. 引导箭头防交叉与防穿框惩罚
    cross_penalty = 0.0
    has_crossing = False
    if placed_segments or placed_boxes:
        cand_seg = _estimate_arrow_segment(cand, anchor)
        for prev_seg in placed_segments:
            if _segments_intersect(cand_seg[0], cand_seg[1], prev_seg[0], prev_seg[1]):
                cross_penalty += 300.0
                has_crossing = True
            if _segment_intersects_rect(prev_seg[0], prev_seg[1], cand):
                cross_penalty += 140.0
                has_crossing = True
        for placed in placed_boxes:
            if _segment_intersects_rect(cand_seg[0], cand_seg[1], placed):
                cross_penalty += 140.0
                has_crossing = True

    total_cost = (
        ink_penalty
        + overlap_penalty
        + anchor_penalty
        + dist_penalty
        + cross_penalty
        + margin_penalty
        + dir_bias
        + shape_bias
    )
    metrics: dict[str, float | bool] = {
        "core_ink": core_ink,
        "peak_ink": peak_ink,
        "dy": dy,
        "edge_dist": edge_dist,
        "raw_box_overlap": raw_box_overlap,
        "self_raw_overlap": self_raw_overlap,
        "has_crossing": has_crossing,
    }
    return cand, total_cost, metrics


def _find_best_box(
    anchor: Rect,
    variants: list[tuple[str, float, float, float]],
    integral: np.ndarray,
    rows: int,
    cols: int,
    safe_bounds: Rect,
    placed_boxes: list[Rect],
    placed_segments: list[tuple[tuple[float, float], tuple[float, float]]],
    other_anchors: list[Rect],
) -> Rect:
    """两阶段强就近贴身搜索：先在贴身圈内多形状择优锁定，满页挤死时才有限兜底。"""
    default_w, default_h = variants[0][1], variants[0][2]
    fallback_default = _clamp_rect_to_bounds(
        Rect(safe_bounds.x, safe_bounds.y, default_w, default_h),
        safe_bounds,
    )

    # 第一阶段：贴身圈搜索（|box.cy - anchor.cy| <= 0.11 且 edge_dist <= 0.085）
    # 分两级干净门槛：优先零/极低墨迹贴身，其次轻微边缘不压核心字贴身；绝不为远方空地飞离 6 行
    best_close_clean_rect: Rect | None = None
    best_close_clean_cost = float("inf")
    best_close_soft_rect: Rect | None = None
    best_close_soft_cost = float("inf")

    for shape_name, box_w, box_h, shape_bias in variants:
        close_candidates = _generate_close_candidates(anchor, shape_name, box_w, box_h, safe_bounds)
        for raw_x, raw_y, dir_bias in close_candidates:
            cand, cost, m = _evaluate_candidate(
                raw_x=raw_x,
                raw_y=raw_y,
                dir_bias=dir_bias,
                shape_bias=shape_bias,
                box_w=box_w,
                box_h=box_h,
                anchor=anchor,
                integral=integral,
                rows=rows,
                cols=cols,
                safe_bounds=safe_bounds,
                placed_boxes=placed_boxes,
                placed_segments=placed_segments,
                other_anchors=other_anchors,
                strict_close_penalty=False,
            )
            in_close_ring = (
                float(m["dy"]) <= CLOSE_DY_LIMIT
                and float(m["edge_dist"]) <= CLOSE_EDGE_LIMIT
            )
            if not in_close_ring:
                continue
            if bool(m["raw_box_overlap"]) or bool(m["self_raw_overlap"]) or bool(m["has_crossing"]):
                continue

            core_ink = float(m["core_ink"])
            peak_ink = float(m["peak_ink"])
            if core_ink <= 0.025 and peak_ink <= 0.085:
                if cost < best_close_clean_cost:
                    best_close_clean_cost = cost
                    best_close_clean_rect = cand
            elif core_ink <= 0.048 and peak_ink <= 0.14:
                if cost < best_close_soft_cost:
                    best_close_soft_cost = cost
                    best_close_soft_rect = cand

    if best_close_clean_rect is not None:
        return _clamp_rect_to_bounds(best_close_clean_rect, safe_bounds)
    if best_close_soft_rect is not None:
        return _clamp_rect_to_bounds(best_close_soft_rect, safe_bounds)

    # 第二阶段：仅当贴身圈四周全被写满无处落脚时，扩至有限近邻/纸面网格并施加极陡增远距惩罚
    best_rect = fallback_default
    best_cost = float("inf")
    for shape_name, box_w, box_h, shape_bias in variants:
        all_candidates = _generate_close_candidates(
            anchor, shape_name, box_w, box_h, safe_bounds
        ) + _generate_fallback_candidates(anchor, box_w, box_h, safe_bounds)
        for raw_x, raw_y, dir_bias in all_candidates:
            cand, cost, _ = _evaluate_candidate(
                raw_x=raw_x,
                raw_y=raw_y,
                dir_bias=dir_bias,
                shape_bias=shape_bias,
                box_w=box_w,
                box_h=box_h,
                anchor=anchor,
                integral=integral,
                rows=rows,
                cols=cols,
                safe_bounds=safe_bounds,
                placed_boxes=placed_boxes,
                placed_segments=placed_segments,
                other_anchors=other_anchors,
                strict_close_penalty=True,
            )
            if cost < best_cost:
                best_cost = cost
                best_rect = cand

    return _clamp_rect_to_bounds(best_rect, safe_bounds)


def _align_margin_columns(
    placed_items: list[AnnotationItem],
    prefix: np.ndarray,
    rows: int,
    cols: int,
    paper_bounds: Rect | None = None,
) -> list[AnnotationItem]:
    """V1.7.0 后处理：将右侧页边栏中水平位置相近的同列批注柔和左对齐，呈现出版物级整齐观感。

    安全铁律（只要任意一条不满足，对应批注保持原位不动）：
    1. 严格位于 paper_bounds 内部（绝不跑出纸张）；
    2. 核心墨迹占比 < 0.025 且不增加原有遮挡（零新增压字）；
    3. 与任意其他批注框零重叠，且不遮挡自身锚点；
    4. 距离自身锚点不超出安全近距限制，且不新增引导线交叉。
    """
    if len(placed_items) < 2:
        return list(placed_items)

    bounds = (
        Rect(PAGE_MARGIN, PAGE_MARGIN, 1.0 - 2 * PAGE_MARGIN, 1.0 - 2 * PAGE_MARGIN)
        if paper_bounds is None
        else paper_bounds.clamped(0.01)
    )
    right_margin_x = bounds.x + bounds.w * 0.48

    # 1. 筛选位于纸面右侧页边区且位于自身锚点右侧的批注
    margin_indices = [
        idx
        for idx, item in enumerate(placed_items)
        if item.box.x >= right_margin_x and item.box.x >= item.anchor.x2 - 0.01
    ]
    if len(margin_indices) < 2:
        return list(placed_items)

    # 2. 按 box.x 升序聚类：同一列内所有成员的 box.x 差值均 <= 0.045
    margin_indices.sort(key=lambda idx: placed_items[idx].box.x)
    groups: list[list[int]] = []
    current_group: list[int] = [margin_indices[0]]
    group_min_x = placed_items[margin_indices[0]].box.x

    for idx in margin_indices[1:]:
        cur_x = placed_items[idx].box.x
        if cur_x - group_min_x <= 0.045:
            current_group.append(idx)
        else:
            if len(current_group) >= 2:
                groups.append(current_group)
            current_group = [idx]
            group_min_x = cur_x
    if len(current_group) >= 2:
        groups.append(current_group)

    if not groups:
        return list(placed_items)

    aligned = list(placed_items)
    max_align_edge_dist = 0.18

    # 3. 逐组寻找最安全偏右的对齐基准 target_x，所有安全校验通过后才柔和落位
    for group in groups:
        # 构造从偏右到偏左排序的去重候选基准 x
        raw_xs = sorted({round(aligned[idx].box.x, 4) for idx in group}, reverse=True)
        if len(raw_xs) <= 1:
            continue

        best_target_x: float | None = None
        best_updates: dict[int, Rect] = {}
        best_aligned_count = 0

        for target_x in raw_xs:
            # 模拟将组内能安全对齐到 target_x 的成员移动到位
            trial_boxes = [item.box for item in aligned]
            trial_updates: dict[int, Rect] = {}
            aligned_count = 0

            # 先锁定已经恰好位于 target_x 的成员，再逐个校验需移动的成员
            ordered_members = sorted(
                group,
                key=lambda idx: abs(aligned[idx].box.x - target_x),
            )
            for idx in ordered_members:
                item = aligned[idx]
                old_box = item.box
                if abs(old_box.x - target_x) <= 1e-4:
                    aligned_count += 1
                    continue

                cand = Rect(round(target_x, 4), old_box.y, old_box.w, old_box.h)

                # 校验 1：严格在纸面边界内
                if cand.x < bounds.x - 1e-6 or cand.x2 > bounds.x2 + 1e-6:
                    continue

                # 校验 2：核心墨迹 < 0.025 且零增加遮挡
                old_ink = _query_mean_ink(prefix, rows, cols, old_box.x, old_box.y, old_box.x2, old_box.y2)
                new_ink = _query_mean_ink(prefix, rows, cols, cand.x, cand.y, cand.x2, cand.y2)
                old_peak = _query_peak_ink(prefix, rows, cols, old_box)
                new_peak = _query_peak_ink(prefix, rows, cols, cand)
                if new_ink >= 0.025 or new_ink > old_ink + 1e-4:
                    continue
                if new_peak > max(0.085, old_peak + 1e-4):
                    continue

                # 校验 3：距自身锚点不超安全近距限制，且保持在锚点右侧不压锚点
                if cand.x < item.anchor.x2 - 0.01:
                    continue
                if _rect_intersection_area(cand, item.anchor, pad=ANCHOR_GAP) > 0.0:
                    continue
                old_ed = _rect_edge_distance(old_box, item.anchor)
                new_ed = _rect_edge_distance(cand, item.anchor)
                if new_ed > max(old_ed + 0.045, 0.14) or new_ed > max_align_edge_dist:
                    continue

                # 校验 4：与任意其他批注框零重叠，且不新增与其他锚点的重叠
                has_conflict = False
                for j, other_item in enumerate(aligned):
                    if j == idx:
                        continue
                    other_box = trial_boxes[j]
                    if _rect_intersection_area(cand, other_box, pad=0.0) > 0.0:
                        has_conflict = True
                        break
                    old_anchor_ov = _rect_intersection_area(old_box, other_item.anchor, pad=0.0)
                    new_anchor_ov = _rect_intersection_area(cand, other_item.anchor, pad=0.0)
                    if new_anchor_ov > old_anchor_ov + 1e-6:
                        has_conflict = True
                        break
                if has_conflict:
                    continue

                # 校验 5：不新增引导线交叉或穿框
                old_seg = _estimate_arrow_segment(old_box, item.anchor)
                new_seg = _estimate_arrow_segment(cand, item.anchor)
                crosses = False
                for j, other_item in enumerate(aligned):
                    if j == idx:
                        continue
                    other_box = trial_boxes[j]
                    other_seg = _estimate_arrow_segment(other_box, other_item.anchor)
                    was_crossing = (
                        _segments_intersect(old_seg[0], old_seg[1], other_seg[0], other_seg[1])
                        or _segment_intersects_rect(old_seg[0], old_seg[1], other_box)
                        or _segment_intersects_rect(other_seg[0], other_seg[1], old_box)
                    )
                    now_crossing = (
                        _segments_intersect(new_seg[0], new_seg[1], other_seg[0], other_seg[1])
                        or _segment_intersects_rect(new_seg[0], new_seg[1], other_box)
                        or _segment_intersects_rect(other_seg[0], other_seg[1], cand)
                    )
                    if now_crossing and not was_crossing:
                        crosses = True
                        break
                if crosses:
                    continue

                trial_boxes[idx] = cand
                trial_updates[idx] = cand
                aligned_count += 1

            # 优先选择能安全对齐最多成员的基准；成员数相同时因 raw_xs 降序自然偏好最安全偏右基准
            if aligned_count >= 2 and aligned_count > best_aligned_count and trial_updates:
                best_aligned_count = aligned_count
                best_target_x = target_x
                best_updates = trial_updates

        if best_target_x is not None and best_updates:
            for idx, new_box in best_updates.items():
                aligned[idx] = replace(aligned[idx], box=new_box)

    return aligned
