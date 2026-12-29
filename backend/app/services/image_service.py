"""笔记图像预处理与墨迹留白分析服务（基于 Pillow + NumPy）。

支持手机实拍活页笔记去噪：
1. 自动按 EXIF 校正方向；
2. 估计主体有效纸面区域 paper_bounds，过滤四周深色桌面背景；
3. 基于积分图盒式均值滤波做纸面内局部自适应去阴影，消除光照渐变干扰；
4. 过滤纸张边缘活页打孔黑洞与孤立大黑块，避免在桌面或打孔处误标。
"""

from __future__ import annotations

import io
import math
import uuid
from collections import deque

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from app.core.models import ImageAnalysis, Rect


def analyze_note_image(
    image_bytes: bytes,
    grid_cols: int = 48,
    grid_rows: int = 64,
) -> ImageAnalysis:
    """解析上传的笔记图片并输出去阴影墨迹网格、纸面边界及文字内容区。"""
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        width, height = img.size

        # 降采样做快速纸面分割与墨迹分析（最大边约 480px，兼顾速度与细笔画保留）
        max_side = 480
        scale = min(1.0, max_side / max(width, height))
        small_w = max(grid_cols, int(round(width * scale)))
        small_h = max(grid_rows, int(round(height * scale)))
        small_rgb_img = img.resize((small_w, small_h), Image.Resampling.BILINEAR)
        small_gray_img = small_rgb_img.convert("L")

        rgb = np.asarray(small_rgb_img, dtype=np.float32)
        gray = np.asarray(small_gray_img, dtype=np.float32)

    # 1. 自动判别是否为黑底白字 / 深色模式截图（V1.8.0 新增）
    is_dark_mode = _detect_dark_background(gray)

    # 2. 识别主体有效纸面区域 paper_bounds 及像素级纸面掩码
    paper_bounds, paper_mask = _estimate_paper_bounds(
        rgb,
        gray,
        small_gray_img,
        is_dark_mode=is_dark_mode,
    )

    # 3. 基于纸面内加权积分图做局部自适应去阴影（深色图自动反色提取亮色文字笔划）
    ink_mask = _extract_local_ink_mask(gray, paper_mask, is_dark_mode=is_dark_mode)

    # 4. 擦除纸面边缘的活页打孔黑洞、压边黑条与孤立粗块
    ink_mask = _filter_edge_artifacts_and_holes(
        ink_mask,
        gray,
        paper_bounds,
        is_dark_mode=is_dark_mode,
    )

    # 4. 严格裁剪到 paper_bounds 内部，避免桌面背景残留进入墨迹网格
    px0 = max(0, int(math.floor(paper_bounds.x * small_w)))
    px1 = min(small_w, int(math.ceil(paper_bounds.x2 * small_w)))
    py0 = max(0, int(math.floor(paper_bounds.y * small_h)))
    py1 = min(small_h, int(math.ceil(paper_bounds.y2 * small_h)))
    bounds_mask = np.zeros_like(ink_mask, dtype=np.float32)
    bounds_mask[py0:py1, px0:px1] = 1.0
    ink_mask = ink_mask * bounds_mask

    # 5. 聚合到 grid_rows x grid_cols 墨迹密度网格
    row_edges = np.linspace(0, small_h, grid_rows + 1, dtype=int)
    col_edges = np.linspace(0, small_w, grid_cols + 1, dtype=int)
    ink_grid = np.zeros((grid_rows, grid_cols), dtype=np.float32)
    for r in range(grid_rows):
        r0, r1 = row_edges[r], max(row_edges[r] + 1, row_edges[r + 1])
        for c in range(grid_cols):
            c0, c1 = col_edges[c], max(col_edges[c] + 1, col_edges[c + 1])
            ink_grid[r, c] = float(ink_mask[r0:r1, c0:c1].mean())

    content_regions = _extract_content_regions(ink_grid, paper_bounds)

    return ImageAnalysis(
        image_id=uuid.uuid4().hex[:12],
        width=width,
        height=height,
        ink_grid=ink_grid.tolist(),
        content_regions=content_regions,
        paper_bounds=paper_bounds,
        is_dark_bg=bool(is_dark_mode),
    )


def _box_sum_2d(arr: np.ndarray, half_h: int, half_w: int) -> np.ndarray:
    """利用二维前缀和（积分图）高效计算每个像素邻域窗口之和。"""
    h, w = arr.shape
    integral = np.zeros((h + 1, w + 1), dtype=np.float64)
    integral[1:, 1:] = np.cumsum(np.cumsum(arr.astype(np.float64), axis=0), axis=1)

    ys = np.arange(h)
    xs = np.arange(w)
    r0 = np.clip(ys - half_h, 0, h)
    r1 = np.clip(ys + half_h + 1, 0, h)
    c0 = np.clip(xs - half_w, 0, w)
    c1 = np.clip(xs + half_w + 1, 0, w)

    # 利用广播一次完成整图窗口求和
    return (
        integral[r1[:, None], c1[None, :]]
        - integral[r0[:, None], c1[None, :]]
        - integral[r1[:, None], c0[None, :]]
        + integral[r0[:, None], c0[None, :]]
    )


def _otsu_threshold(values: np.ndarray) -> float:
    """对 0~255 灰度值计算 Otsu 最大类间方差分割阈值。"""
    clipped = np.clip(values, 0.0, 255.0).astype(np.uint8)
    hist = np.bincount(clipped.ravel(), minlength=256).astype(np.float64)
    total = float(hist.sum())
    if total <= 0:
        return 128.0

    prob = hist / total
    omega = np.cumsum(prob)
    bins = np.arange(256, dtype=np.float64)
    mu = np.cumsum(prob * bins)
    mu_t = mu[-1]

    denom = omega * (1.0 - omega)
    valid = denom > 1e-12
    sigma_b2 = np.zeros(256, dtype=np.float64)
    sigma_b2[valid] = ((mu_t * omega[valid] - mu[valid]) ** 2) / denom[valid]
    return float(np.argmax(sigma_b2))


def _detect_dark_background(gray: np.ndarray) -> bool:
    """判断图像是否为黑底白字 / 深色模式截图（避免误把黑桌上的白纸判为深色模式）。"""
    median_luma = float(np.median(gray))
    p70_luma = float(np.percentile(gray, 70))
    return median_luma < 95.0 and p70_luma < 118.0


def _estimate_paper_bounds(
    rgb: np.ndarray,
    gray: np.ndarray,
    small_gray_img: Image.Image,
    *,
    is_dark_mode: bool = False,
) -> tuple[Rect, np.ndarray]:
    """估计主体有效内容区边界框 paper_bounds 与像素级掩码（兼容白纸黑字与黑底白字截图）。"""
    h, w = gray.shape

    # 深色模式 / 黑底白字截图：主体内容区域即为整张深色画布（近全图安全框）
    if is_dark_mode:
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    # 局部最大值滤波（7x7）可抹平细笔划字迹，但大块深色桌面仍保持低亮度
    dilated_gray = np.asarray(
        small_gray_img.filter(ImageFilter.MaxFilter(size=7)),
        dtype=np.float32,
    )
    # 轻微平滑背景亮度与色彩饱和度
    half_h = max(3, int(round(h * 0.018)))
    half_w = max(3, int(round(w * 0.018)))
    area_grid = _box_sum_2d(np.ones((h, w), dtype=np.float32), half_h, half_w)
    bg_luma = (_box_sum_2d(dilated_gray, half_h, half_w) / np.maximum(1.0, area_grid)).astype(np.float32)

    sat = rgb.max(axis=2) - rgb.min(axis=2)
    sat_smooth = (_box_sum_2d(sat, half_h, half_w) / np.maximum(1.0, area_grid)).astype(np.float32)

    p90 = float(np.percentile(bg_luma, 90))
    p10 = float(np.percentile(bg_luma, 10))
    p05 = float(np.percentile(bg_luma, 5))

    # 若整图背景亮度均匀且较亮（例如纯白图、干净扫描笔记），说明无深色桌面背景
    if (p90 - p05) < 42.0 and p05 > 115.0:
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    # 结合 Otsu 阈值与动态范围，区分浅色纸面（含阴影纸面）与深色桌面
    otsu_t = _otsu_threshold(bg_luma)
    # 纸面阈值同时兼顾强渐变阴影（允许纸张暗部明显低于亮部，但显著高于深黑桌面）
    low_guard = p10 + (p90 - p10) * 0.22
    high_guard = min(p90 - 20.0, max(90.0, p90 * 0.62))
    if low_guard > high_guard:
        paper_thresh = (low_guard + high_guard) * 0.5
    else:
        paper_thresh = float(np.clip(otsu_t, low_guard, high_guard))
    paper_thresh = max(52.0, paper_thresh)

    # 纸张通常低饱和；高饱和深色桌面（如木桌、彩垫）一并过滤
    raw_paper = (bg_luma >= paper_thresh) & (
        (sat_smooth < 92.0) | (bg_luma >= paper_thresh + 28.0)
    )

    # 若绝大部分区域均判定为纸面，直接返回安全全图框
    paper_ratio = float(raw_paper.mean())
    if paper_ratio > 0.96:
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)
    if paper_ratio < 0.15:
        # 极端暗图兜底，避免误把整张纸抹空
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    # 在 4 倍粗网格上提取最大连通域作为主体纸张，过滤桌面反光碎斑
    step = 4
    coarse = raw_paper[::step, ::step]
    ch, cw = coarse.shape
    largest_coarse = _largest_connected_component(coarse)
    if largest_coarse.sum() < max(16, int(ch * cw * 0.12)):
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    # 填充纸面内部因打孔/大黑图产生的小空洞，恢复完整纸面掩码
    filled_coarse = _fill_internal_holes(largest_coarse)

    # 利用行列纸面覆盖率确定稳健的内接矩形 paper_bounds（有效避开边框和斜切桌角）
    row_cov = filled_coarse.mean(axis=1)
    col_cov = filled_coarse.mean(axis=0)
    max_row_cov = float(row_cov.max())
    max_col_cov = float(col_cov.max())

    valid_rows = np.where(row_cov >= max(0.25, max_row_cov * 0.50))[0]
    valid_cols = np.where(col_cov >= max(0.25, max_col_cov * 0.50))[0]
    if len(valid_rows) < 4 or len(valid_cols) < 4:
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    y0 = float(valid_rows[0]) / ch
    y1 = float(valid_rows[-1] + 1) / ch
    x0 = float(valid_cols[0]) / cw
    x1 = float(valid_cols[-1] + 1) / cw

    # 向内轻微缩进安全边距，避开纸张切边暗线
    inset_x = 0.012 if (x0 > 0.01 or x1 < 0.99) else 0.02
    inset_y = 0.012 if (y0 > 0.01 or y1 < 0.99) else 0.02
    bx0 = max(0.015, x0 + inset_x)
    by0 = max(0.015, y0 + inset_y)
    bx1 = min(0.985, x1 - inset_x)
    by1 = min(0.985, y1 - inset_y)

    if (bx1 - bx0) < 0.30 or (by1 - by0) < 0.30:
        return Rect(0.02, 0.02, 0.96, 0.96), np.ones((h, w), dtype=np.float32)

    # 上采样回 small 尺寸得到像素级纸面掩码，并与原始亮度掩码求并集内裁剪
    up_mask_img = Image.fromarray((filled_coarse.astype(np.uint8) * 255), mode="L").resize(
        (w, h), Image.Resampling.NEAREST
    )
    paper_mask = (np.asarray(up_mask_img, dtype=np.float32) > 127.0).astype(np.float32)
    paper_bounds = Rect(bx0, by0, bx1 - bx0, by1 - by0).clamped(0.015)
    return paper_bounds, paper_mask


def _largest_connected_component(mask: np.ndarray) -> np.ndarray:
    """在布尔二维数组上找最大 4-连通区域。"""
    h, w = mask.shape
    visited = np.zeros((h, w), dtype=bool)
    best_coords: list[tuple[int, int]] = []

    for r in range(h):
        for c in range(w):
            if not mask[r, c] or visited[r, c]:
                continue
            queue: deque[tuple[int, int]] = deque([(r, c)])
            visited[r, c] = True
            comp: list[tuple[int, int]] = []
            while queue:
                cr, cc = queue.popleft()
                comp.append((cr, cc))
                for nr, nc in ((cr - 1, cc), (cr + 1, cc), (cr, cc - 1), (cr, cc + 1)):
                    if 0 <= nr < h and 0 <= nc < w and mask[nr, nc] and not visited[nr, nc]:
                        visited[nr, nc] = True
                        queue.append((nr, nc))
            if len(comp) > len(best_coords):
                best_coords = comp

    out = np.zeros((h, w), dtype=bool)
    for r, c in best_coords:
        out[r, c] = True
    return out


def _fill_internal_holes(mask: np.ndarray) -> np.ndarray:
    """从四条图像边界向内泛洪标记外部背景，从而填充纸面内部孔洞。"""
    h, w = mask.shape
    ext_bg = np.zeros((h, w), dtype=bool)
    queue: deque[tuple[int, int]] = deque()

    for r in range(h):
        for c in (0, w - 1):
            if not mask[r, c] and not ext_bg[r, c]:
                ext_bg[r, c] = True
                queue.append((r, c))
    for c in range(w):
        for r in (0, h - 1):
            if not mask[r, c] and not ext_bg[r, c]:
                ext_bg[r, c] = True
                queue.append((r, c))

    while queue:
        cr, cc = queue.popleft()
        for nr, nc in ((cr - 1, cc), (cr + 1, cc), (cr, cc - 1), (cr, cc + 1)):
            if 0 <= nr < h and 0 <= nc < w and not mask[nr, nc] and not ext_bg[nr, nc]:
                ext_bg[nr, nc] = True
                queue.append((nr, nc))

    return ~ext_bg


def _extract_local_ink_mask(
    gray: np.ndarray,
    paper_mask: np.ndarray,
    *,
    is_dark_mode: bool = False,
) -> np.ndarray:
    """利用纸面加权积分图计算局部背景亮度，消除光照阴影并提取细笔划字迹（兼容深色模式反色文字）。"""
    h, w = gray.shape
    # 局部背景窗口约占图像宽高的 13%，既能跟踪光照阴影渐变，又不会吞掉细字迹
    half_h = max(10, int(round(h * 0.068)))
    half_w = max(10, int(round(w * 0.068)))

    weighted_sum = _box_sum_2d(gray * paper_mask, half_h, half_w)
    weight_cnt = _box_sum_2d(paper_mask, half_h, half_w)
    local_bg = (weighted_sum / np.maximum(1.0, weight_cnt)).astype(np.float32)

    # 白底黑字取 local_bg - gray；黑底白字自动反色取 gray - local_bg
    if is_dark_mode:
        contrast_diff = np.clip(gray - local_bg, 0.0, 255.0) * paper_mask
    else:
        contrast_diff = np.clip(local_bg - gray, 0.0, 255.0) * paper_mask

    paper_diffs = contrast_diff[paper_mask > 0.5]
    if paper_diffs.size == 0:
        return np.zeros_like(gray, dtype=np.float32)

    # 纯色无字页面直接返回全 0 墨迹掩码，避免把微小噪点误判为文字
    if float(np.percentile(paper_diffs, 99.2)) < 14.0:
        return np.zeros_like(gray, dtype=np.float32)

    adaptive_thresh = max(
        17.0,
        min(42.0, float(np.percentile(paper_diffs, 93)) * 0.45 + 13.0),
    )
    ink_mask = ((contrast_diff > adaptive_thresh) & (paper_mask > 0.5)).astype(np.float32)
    return ink_mask


def _filter_edge_artifacts_and_holes(
    ink_mask: np.ndarray,
    gray: np.ndarray,
    paper_bounds: Rect,
    *,
    is_dark_mode: bool = False,
) -> np.ndarray:
    """过滤靠近纸张边缘的活页打孔黑洞、边缘压边条与超大实心块。"""
    h, w = ink_mask.shape
    cleaned = ink_mask.copy()

    # 深色截图无活页纸打孔黑洞，仅保留极贴边防越界清理即可，避免误擦亮色小字
    if is_dark_mode:
        return cleaned

    px0 = max(0, int(math.floor(paper_bounds.x * w)))
    px1 = min(w, int(math.ceil(paper_bounds.x2 * w)))
    py0 = max(0, int(math.floor(paper_bounds.y * h)))
    py1 = min(h, int(math.ceil(paper_bounds.y2 * h)))
    pw = max(1, px1 - px0)
    ph = max(1, py1 - py0)

    # 左右边缘打孔带（约占纸面宽度的 14%）以及极近上下纸边带
    left_band_x = px0 + int(round(pw * 0.14))
    right_band_x = px1 - int(round(pw * 0.14))
    edge_strip = max(3, int(round(min(pw, ph) * 0.015)))

    binary = cleaned > 0.5
    visited = np.zeros((h, w), dtype=bool)
    paper_median_gray = float(np.median(gray[py0:py1, px0:px1])) if (py1 > py0 and px1 > px0) else 200.0

    # 扫描所有连通暗斑，针对性擦除活页孔洞、贴边阴影条与实心大黑块
    for r in range(py0, py1):
        for c in range(px0, px1):
            if not binary[r, c] or visited[r, c]:
                continue
            # 仅对落入边缘带或可能是大块实心暗斑的种子做精细检查
            queue: deque[tuple[int, int]] = deque([(r, c)])
            visited[r, c] = True
            comp: list[tuple[int, int]] = []
            min_r = max_r = r
            min_c = max_c = c
            gray_sum = 0.0

            while queue:
                cr, cc = queue.popleft()
                comp.append((cr, cc))
                gray_sum += float(gray[cr, cc])
                if cr < min_r:
                    min_r = cr
                if cr > max_r:
                    max_r = cr
                if cc < min_c:
                    min_c = cc
                if cc > max_c:
                    max_c = cc
                for nr, nc in ((cr - 1, cc), (cr + 1, cc), (cr, cc - 1), (cr, cc + 1)):
                    if py0 <= nr < py1 and px0 <= nc < px1 and binary[nr, nc] and not visited[nr, nc]:
                        visited[nr, nc] = True
                        queue.append((nr, nc))

            area = len(comp)
            bw = max_c - min_c + 1
            bh = max_r - min_r + 1
            bbox_area = bw * bh
            fill_ratio = area / max(1, bbox_area)
            aspect = bw / max(1.0, float(bh))
            mean_g = gray_sum / max(1, area)
            center_c = 0.5 * (min_c + max_c)

            in_side_margin = center_c <= left_band_x or center_c >= right_band_x
            touches_border = (
                min_c <= px0 + edge_strip
                or max_c >= px1 - edge_strip
                or min_r <= py0 + edge_strip
                or max_r >= py1 - edge_strip
            )

            # 判定 1：左右边缘带内的圆形/块状活页打孔黑洞（实心、高填充率、中等大小、极暗）
            is_binder_hole = (
                in_side_margin
                and min(bw, bh) >= 5
                and max(bw, bh) <= max(pw, ph) * 0.14
                and fill_ratio >= 0.45
                and 0.42 <= aspect <= 2.35
                and area >= 24
                and mean_g < paper_median_gray - 32.0
            )
            # 判定 2：紧贴纸张四边的阴影黑条或折痕暗块
            is_border_shadow = (
                touches_border
                and area >= 20
                and (fill_ratio >= 0.50 or aspect >= 6.0 or aspect <= 0.17)
            )
            # 判定 3：纸面任意位置的超大实心黑块（如手指、夹子、未切净的深色桌角）
            is_huge_blob = (
                min(bw, bh) >= 18
                and area >= 360
                and fill_ratio >= 0.62
            )

            if is_binder_hole or is_border_shadow or is_huge_blob:
                for pr, pc in comp:
                    cleaned[pr, pc] = 0.0

    return cleaned


def _extract_content_regions(
    ink_grid: np.ndarray,
    paper_bounds: Rect | None = None,
) -> list[Rect]:
    """在有效纸面内的墨迹密度网格中找出若干分布均匀的有字区域，用于笔迹锚定。"""
    rows, cols = ink_grid.shape

    if paper_bounds is not None:
        min_r = max(0, int(math.floor(paper_bounds.y * rows)))
        max_r = min(rows - 1, int(math.ceil(paper_bounds.y2 * rows)) - 1)
        min_c = max(0, int(math.floor(paper_bounds.x * cols)))
        max_c = min(cols - 1, int(math.ceil(paper_bounds.x2 * cols)) - 1)
    else:
        min_r, max_r, min_c, max_c = 0, rows - 1, 0, cols - 1

    if max_r <= min_r or max_c <= min_c:
        return []

    sub_grid = ink_grid[min_r : max_r + 1, min_c : max_c + 1]
    row_density = sub_grid.mean(axis=1)
    active_rel_rows = np.where(row_density > 0.022)[0]
    if len(active_rel_rows) < 2:
        return []

    # 将连续活跃行合并成段落行带
    bands: list[tuple[int, int]] = []
    start = int(active_rel_rows[0]) + min_r
    prev = start
    for rel_r in active_rel_rows[1:]:
        r_int = int(rel_r) + min_r
        if r_int - prev > 2:
            bands.append((start, prev))
            start = r_int
        prev = r_int
    bands.append((start, prev))

    regions: list[Rect] = []
    for r0, r1 in bands:
        band_slice = ink_grid[r0 : r1 + 1, min_c : max_c + 1]
        col_density = band_slice.mean(axis=0)
        active_rel_cols = np.where(col_density > 0.03)[0]
        if len(active_rel_cols) == 0:
            continue

        c0 = int(active_rel_cols[0]) + min_c
        c1 = int(active_rel_cols[-1]) + min_c

        # 若该行带较长，截取墨迹最密集的局部短语区间作为锚点目标
        span = c1 - c0 + 1
        target_span = min(span, max(5, int((max_c - min_c + 1) * 0.28)))
        best_c = c0
        best_score = -1.0
        for cand in range(c0, c1 - target_span + 2):
            score = float(ink_grid[r0 : r1 + 1, cand : cand + target_span].mean())
            if score > best_score:
                best_score = score
                best_c = cand

        # 过滤微弱噪点行
        if best_score < 0.03:
            continue

        h_rows = min(r1 - r0 + 1, max(3, int(rows * 0.075)))
        rect = Rect(
            x=best_c / cols,
            y=r0 / rows,
            w=target_span / cols,
            h=h_rows / rows,
        )
        rect = _clamp_rect_inside(rect, paper_bounds)
        regions.append(rect)

    # 最多均匀挑选 6 个有代表性的文字内容区
    if len(regions) > 6:
        idxs = np.linspace(0, len(regions) - 1, 6, dtype=int)
        regions = [regions[i] for i in idxs]
    return regions


def _clamp_rect_inside(rect: Rect, bounds: Rect | None) -> Rect:
    """将矩形安全限制在指定纸面边界内。"""
    if bounds is None:
        return rect.clamped(0.03)
    min_x = bounds.x + 0.008
    min_y = bounds.y + 0.008
    max_x = bounds.x2 - 0.008
    max_y = bounds.y2 - 0.008
    w = max(0.03, min(rect.w, max(0.03, max_x - min_x)))
    h = max(0.025, min(rect.h, max(0.025, max_y - min_y)))
    x = max(min_x, min(rect.x, max_x - w))
    y = max(min_y, min(rect.y, max_y - h))
    return Rect(round(x, 4), round(y, 4), round(w, 4), round(h, 4))
