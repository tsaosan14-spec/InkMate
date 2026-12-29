"""墨伴 InkMate 核心算法与 Mock 端到端自动化测试（含手机实拍去噪与防交叉回归）。

仅使用 Python 标准库 unittest 与本地已安装的 numpy / pillow，
无需启动网络服务或联网即可验证：
1. 图像预处理与墨迹密度网格分析（analyze_note_image）
2. 手机实拍缺陷图（深黑桌面 + 活页打孔黑洞 + 明显光照渐变阴影）的纸面估计、去噪与内容提取
3. 离线四色批注生成（MockAnnotator）
4. 笔迹吸附、纸面内留白避让、严禁压字、就近短箭头与引导箭头防交叉（layout_annotations）
5. 手绘矢量标记与弯曲引导箭头生成（build_strokes_for_annotation / build_arrow_stroke）
6. AI 占位器安全阻断（AIAnnotatorStub）与纯白图兜底稳定性
"""

from __future__ import annotations

import io
import math
import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

# 将 backend/ 加入模块搜索路径，以便按 app.* 方式导入后端核心代码
PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import CATEGORY_META
from app.core.ink.strokes import build_arrow_stroke, build_strokes_for_annotation
from app.core.layout.placement import (
    _estimate_arrow_segment,
    _rect_edge_distance,
    _segments_intersect,
    layout_annotations,
)
from app.core.models import AnnotationItem, Rect, Stroke
from app.services.annotator.ai_stub import AIAnnotatorStub
from app.services.annotator.mock import MockAnnotator
from app.services.image_service import analyze_note_image


def _make_simulated_note_image_bytes(width: int = 900, height: int = 1200) -> bytes:
    """使用 Pillow 动态生成一张模拟手写笔记图（暖白纸底 + 左侧若干深色手写行带，右侧留白）。"""
    img = Image.new("RGB", (width, height), (250, 247, 240))
    draw = ImageDraw.Draw(img)

    # 在左侧区域绘制 5 段模拟手写文字行（模拟学生手写笔记，右侧保留较宽裕的旁批空白区）
    band_starts_y = [130, 320, 520, 730, 930]
    ink_color = (28, 34, 46)

    for band_idx, base_y in enumerate(band_starts_y):
        for line_offset in (0, 34):
            y_mid = base_y + line_offset
            x_start = 85 + (band_idx % 2) * 20
            x_end = 470 + (band_idx % 3) * 25
            pts: list[tuple[int, int]] = []
            step = 10
            for idx, x in enumerate(range(x_start, x_end, step)):
                wave = int(9 * math.sin(idx * 0.9 + band_idx) + 5 * math.cos(idx * 1.7))
                pts.append((x, y_mid + wave))
            draw.line(pts, fill=ink_color, width=5)

            for x in range(x_start + 12, x_end - 12, 26):
                draw.line([(x, y_mid - 10), (x + 4, y_mid + 10)], fill=ink_color, width=4)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_realistic_phone_photo_bytes(
    width: int = 900,
    height: int = 1200,
) -> tuple[bytes, dict[str, float], list[tuple[float, float, float]]]:
    """构造高度还原手机实拍缺陷的测试图：
    - 四周深黑桌面边框（左 10%、右 10%、上 8%、下 8%）
    - 纸面内明显的从左到右光照亮度渐变阴影（暗部约 165 -> 亮部约 245）
    - 纸张左侧边缘 4 个深黑圆形活页打孔黑洞
    - 纸面左侧多行手写文字，右侧留出大块空白区
    返回：(PNG 字节, 真实纸张归一化边界字典, 归一化打孔圆心及半径列表)
    """
    # 底层为深黑桌面背景
    arr = np.full((height, width, 3), (24, 22, 20), dtype=np.uint8)

    paper_x0 = int(width * 0.10)   # 90
    paper_x1 = int(width * 0.90)   # 810
    paper_y0 = int(height * 0.08)  # 96
    paper_y1 = int(height * 0.92)  # 1104

    # 在纸面区域构造从左到右明显的亮度渐变阴影（左侧偏暗阴影 165，右侧明亮 245）
    pw = paper_x1 - paper_x0
    ph = paper_y1 - paper_y0
    grad_x = np.linspace(168.0, 246.0, pw, dtype=np.float32)[None, :]
    grad_y = np.linspace(0.0, -14.0, ph, dtype=np.float32)[:, None]
    luma = np.clip(grad_x + grad_y, 150.0, 250.0)

    paper_rgb = np.stack(
        [
            np.clip(luma + 4.0, 0, 255),
            np.clip(luma + 1.0, 0, 255),
            np.clip(luma - 7.0, 0, 255),
        ],
        axis=-1,
    ).astype(np.uint8)
    arr[paper_y0:paper_y1, paper_x0:paper_x1] = paper_rgb

    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)

    # 在纸张左侧边缘绘制 4 个深黑圆形活页打孔黑洞
    hole_cx = paper_x0 + 36  # 紧邻纸张左缘内部
    hole_r = 16
    hole_ys = [240, 480, 720, 960]
    hole_norms: list[tuple[float, float, float]] = []
    for hy in hole_ys:
        draw.ellipse(
            [(hole_cx - hole_r, hy - hole_r), (hole_cx + hole_r, hy + hole_r)],
            fill=(18, 18, 18),
        )
        hole_norms.append((hole_cx / width, hy / height, hole_r / width))

    # 在纸面中左侧（打孔右侧、右侧大留白左侧）绘制 5 段手写细文字行
    band_starts_y = [210, 385, 560, 745, 920]
    ink_color = (26, 32, 44)
    for band_idx, base_y in enumerate(band_starts_y):
        for line_offset in (0, 30):
            y_mid = base_y + line_offset
            x_start = paper_x0 + 95
            x_end = paper_x0 + 380 + (band_idx % 2) * 20
            pts: list[tuple[int, int]] = []
            for idx, x in enumerate(range(x_start, x_end, 8)):
                wave = int(7 * math.sin(idx * 0.95 + band_idx) + 4 * math.cos(idx * 1.6))
                pts.append((x, y_mid + wave))
            draw.line(pts, fill=ink_color, width=4)
            for x in range(x_start + 10, x_end - 10, 22):
                draw.line([(x, y_mid - 8), (x + 3, y_mid + 8)], fill=ink_color, width=3)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    true_paper = {
        "x0": paper_x0 / width,
        "y0": paper_y0 / height,
        "x1": paper_x1 / width,
        "y1": paper_y1 / height,
    }
    return buf.getvalue(), true_paper, hole_norms


def _make_blank_white_image_bytes(width: int = 800, height: int = 1000) -> bytes:
    """生成纯白空白笔记图，用于验证兜底逻辑不崩溃。"""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _rect_mean_ink(ink_grid: list[list[float]], rect: Rect) -> float:
    """计算归一化矩形在墨迹网格中的平均墨迹密度。"""
    grid = np.asarray(ink_grid, dtype=np.float32)
    rows, cols = grid.shape
    c0 = max(0, min(cols - 1, int(math.floor(rect.x * cols))))
    c1 = max(c0 + 1, min(cols, int(math.ceil(rect.x2 * cols))))
    r0 = max(0, min(rows - 1, int(math.floor(rect.y * rows))))
    r1 = max(r0 + 1, min(rows, int(math.ceil(rect.y2 * rows))))
    return float(grid[r0:r1, c0:c1].mean())


def _rect_overlap_ratio(a: Rect, b: Rect) -> float:
    """计算两个矩形重叠面积占较小矩形面积的比例。"""
    ix0 = max(a.x, b.x)
    iy0 = max(a.y, b.y)
    ix1 = min(a.x2, b.x2)
    iy1 = min(a.y2, b.y2)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    min_area = min(a.w * a.h, b.w * b.h)
    return inter / max(min_area, 1e-9)


class TestCorePipeline(unittest.TestCase):
    """核心算法流水线、实拍去噪防交叉与 Mock 端到端测试。"""

    def _assert_rect_valid(self, rect: Rect, label: str, *, allow_outside: bool = False) -> None:
        """断言单个矩形所有数值均为有限浮点数且在合法区间内（图内 [0, 1] 或图外扩展画布）。"""
        for val in (rect.x, rect.y, rect.w, rect.h):
            self.assertFalse(math.isnan(val), f"{label} 包含 NaN")
            self.assertFalse(math.isinf(val), f"{label} 包含 Inf")
        min_x, max_x = (-0.58, 1.68) if allow_outside else (0.0, 1.0)
        min_y, max_y = (-0.12, 1.12) if allow_outside else (0.0, 1.0)
        self.assertGreaterEqual(rect.x, min_x - 1e-6, f"{label}.x 越界: {rect}")
        self.assertGreaterEqual(rect.y, min_y - 1e-6, f"{label}.y 越界: {rect}")
        self.assertGreater(rect.w, 0.0, f"{label}.w 必须大于 0: {rect}")
        self.assertGreater(rect.h, 0.0, f"{label}.h 必须大于 0: {rect}")
        self.assertLessEqual(rect.x2, max_x + 1e-6, f"{label}.x2 超出 {max_x}: {rect}")
        self.assertLessEqual(rect.y2, max_y + 1e-6, f"{label}.y2 超出 {max_y}: {rect}")

    def _assert_strokes_valid(
        self, strokes: list[Stroke], label: str, *, allow_outside: bool = False
    ) -> None:
        """断言笔迹点列非空、无 NaN/Inf 且全部坐标处于合法范围内。"""
        self.assertTrue(len(strokes) >= 1, f"{label} 至少应包含 1 条笔迹")
        for s_idx, stroke in enumerate(strokes):
            self.assertGreaterEqual(len(stroke.points), 2, f"{label} 第 {s_idx} 条笔迹点数过少")
            self.assertFalse(math.isnan(stroke.width), f"{label} 线宽为 NaN")
            self.assertFalse(math.isnan(stroke.opacity), f"{label} 透明度为 NaN")
            is_ext = allow_outside and str(stroke.kind).startswith("arrow")
            min_x, max_x = (-0.65, 1.75) if is_ext else (0.0, 1.0)
            min_y, max_y = (-0.15, 1.15) if is_ext else (0.0, 1.0)
            for p_idx, pt in enumerate(stroke.points):
                self.assertEqual(len(pt), 2, f"{label} 第 {s_idx} 条笔迹第 {p_idx} 点维度错误")
                px, py = pt[0], pt[1]
                self.assertFalse(math.isnan(px) or math.isnan(py), f"{label} 笔迹点出现 NaN")
                self.assertFalse(math.isinf(px) or math.isinf(py), f"{label} 笔迹点出现 Inf")
                self.assertGreaterEqual(px, min_x - 1e-6, f"{label} 笔迹点 x<{min_x}: {px}")
                self.assertLessEqual(px, max_x + 1e-6, f"{label} 笔迹点 x>{max_x}: {px}")
                self.assertGreaterEqual(py, min_y - 1e-6, f"{label} 笔迹点 y<{min_y}: {py}")
                self.assertLessEqual(py, max_y + 1e-6, f"{label} 笔迹点 y>{max_y}: {py}")

    def test_end_to_end_pipeline_and_avoidance(self) -> None:
        """端到端跑通图像分析 -> Mock 生成 -> 避让重排 -> 笔迹生成，验证四色与避让效果。"""
        img_bytes = _make_simulated_note_image_bytes()
        analysis = analyze_note_image(img_bytes)

        self.assertEqual(analysis.width, 900)
        self.assertEqual(analysis.height, 1200)
        self.assertEqual(len(analysis.ink_grid), 64)
        self.assertEqual(len(analysis.ink_grid[0]), 48)
        self.assertIsNotNone(analysis.paper_bounds)
        self.assertGreaterEqual(len(analysis.content_regions), 3, "模拟笔记图应检测到多个文字行带")

        mock_items = MockAnnotator().generate(analysis)
        self.assertGreaterEqual(len(mock_items), 4, "应至少生成 4 条批注以覆盖全部四色")

        expected_categories = {"correction", "supplement", "encouragement", "inspiration"}
        actual_categories = {item.category for item in mock_items}
        self.assertTrue(
            expected_categories.issubset(actual_categories),
            f"未覆盖全部四色类别，期望包含 {expected_categories}，实际为 {actual_categories}",
        )

        # 显式串联 layout_annotations(..., prefer_margin_outside=False) 验证图内避让重排链路
        relayout_items = layout_annotations(mock_items, analysis.ink_grid, prefer_margin_outside=False)
        self.assertEqual(len(relayout_items), len(mock_items))

        final_items: list[AnnotationItem] = []
        for item in relayout_items:
            strokes = build_strokes_for_annotation(item)
            self._assert_rect_valid(item.anchor, f"{item.id}.anchor")
            self._assert_rect_valid(item.box, f"{item.id}.box")
            self._assert_strokes_valid(strokes, f"{item.id}.strokes")
            self.assertIn(item.category, CATEGORY_META)
            self.assertEqual(item.color, CATEGORY_META[item.category]["color"])
            self.assertFalse(math.isnan(item.rotation))
            item.strokes = strokes
            final_items.append(item)

        # 断言避让算法有效：批注 box 平均墨迹密度明显低于文字内容区
        text_ink_densities = [_rect_mean_ink(analysis.ink_grid, r) for r in analysis.content_regions]
        box_ink_densities = [_rect_mean_ink(analysis.ink_grid, it.box) for it in final_items]
        mean_text_ink = sum(text_ink_densities) / len(text_ink_densities)
        mean_box_ink = sum(box_ink_densities) / len(box_ink_densities)

        self.assertGreater(mean_text_ink, 0.08, f"模拟笔记文字区墨迹密度过低: {mean_text_ink:.4f}")
        self.assertLess(
            mean_box_ink,
            mean_text_ink * 0.25,
            f"避让未生效：批注框平均墨迹 {mean_box_ink:.4f} 未明显低于文字区 {mean_text_ink:.4f}",
        )

        for i in range(len(final_items)):
            for j in range(i + 1, len(final_items)):
                overlap = _rect_overlap_ratio(final_items[i].box, final_items[j].box)
                self.assertLess(
                    overlap,
                    0.10,
                    f"批注 {final_items[i].id} 与 {final_items[j].id} 存在严重重叠: {overlap:.2%}",
                )

    def test_phone_photo_denoising_paper_bounds_and_non_crossing_arrows(self) -> None:
        """实拍去噪与短箭头防交叉回归测试：
        验证深黑桌面过滤、活页打孔黑洞过滤、渐变阴影抗干扰、纸面内落位、不压字及箭头防交叉。
        """
        img_bytes, true_paper, hole_norms = _make_realistic_phone_photo_bytes()
        analysis = analyze_note_image(img_bytes)

        # a) paper_bounds 必须准确排除四周深黑桌面边界
        self.assertIsNotNone(analysis.paper_bounds, "实拍图必须输出 paper_bounds")
        pb = analysis.paper_bounds
        assert pb is not None
        self.assertGreaterEqual(pb.x, true_paper["x0"] - 0.02, f"paper_bounds.x 未排除左侧桌面: {pb}")
        self.assertGreaterEqual(pb.y, true_paper["y0"] - 0.02, f"paper_bounds.y 未排除顶部桌面: {pb}")
        self.assertLessEqual(pb.x2, true_paper["x1"] + 0.02, f"paper_bounds.x2 未排除右侧桌面: {pb}")
        self.assertLessEqual(pb.y2, true_paper["y1"] + 0.02, f"paper_bounds.y2 未排除底部桌面: {pb}")

        # b) content_regions 全部位于有效纸面内，不含深黑桌面与活页打孔黑洞
        self.assertGreaterEqual(len(analysis.content_regions), 4, "应识别出多段手写文字内容区")
        for idx, region in enumerate(analysis.content_regions):
            self.assertGreaterEqual(region.x, pb.x - 1e-4, f"内容区 #{idx} 落在纸张左缘外: {region}")
            self.assertLessEqual(region.x2, pb.x2 + 1e-4, f"内容区 #{idx} 落在纸张右缘外: {region}")
            self.assertGreaterEqual(region.y, pb.y - 1e-4, f"内容区 #{idx} 落在纸张上缘外: {region}")
            self.assertLessEqual(region.y2, pb.y2 + 1e-4, f"内容区 #{idx} 落在纸张下缘外: {region}")

            # 确认任何内容区都不会命中左侧活页打孔黑洞
            for h_idx, (hx, hy, hr) in enumerate(hole_norms):
                hole_rect = Rect(hx - hr, hy - hr, hr * 2, hr * 2)
                inter = _rect_overlap_ratio(region, hole_rect)
                self.assertEqual(
                    inter,
                    0.0,
                    f"内容区 #{idx} 误检命中左侧第 {h_idx + 1} 个活页打孔黑洞: {region}",
                )

        # c) 跑通 Mock + layout_annotations(..., paper_bounds=pb, prefer_margin_outside=False)，验证图内避让、不压字、短箭头与零交叉
        mock_items = MockAnnotator().generate(analysis)
        laid_out = layout_annotations(
            mock_items,
            analysis.ink_grid,
            paper_bounds=pb,
            prefer_margin_outside=False,
        )
        self.assertGreaterEqual(len(laid_out), 4)

        segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for item in laid_out:
            # 所有批注 box 严格落在 paper_bounds 内部（绝不写到黑桌面上）
            self.assertGreaterEqual(item.box.x, pb.x - 1e-4, f"{item.id} 批注框越出纸面左界")
            self.assertGreaterEqual(item.box.y, pb.y - 1e-4, f"{item.id} 批注框越出纸面上界")
            self.assertLessEqual(item.box.x2, pb.x2 + 1e-4, f"{item.id} 批注框越出纸面右界")
            self.assertLessEqual(item.box.y2, pb.y2 + 1e-4, f"{item.id} 批注框越出纸面下界")

            # 严禁压字：批注框核心平均墨迹接近 0
            box_ink = _rect_mean_ink(analysis.ink_grid, item.box)
            self.assertLess(box_ink, 0.02, f"{item.id} 批注框疑似压字，墨迹密度={box_ink:.4f}")

            # 强制就近短箭头：垂直偏差和边间距受控，杜绝跨半页长箭头
            edge_dist = _rect_edge_distance(item.box, item.anchor)
            dy = abs(item.box.cy - item.anchor.cy)
            self.assertLessEqual(edge_dist, 0.22, f"{item.id} 引导箭头过长: edge_dist={edge_dist:.4f}")
            self.assertLessEqual(dy, 0.16, f"{item.id} 批注框偏离锚点过远: dy={dy:.4f}")

            # 验证笔迹合法
            strokes = build_strokes_for_annotation(item)
            self._assert_strokes_valid(strokes, f"phone.{item.id}")
            segments.append(_estimate_arrow_segment(item.box, item.anchor))

        # 断言批注框两两无重叠，且引导箭头两两无交叉
        for i in range(len(laid_out)):
            for j in range(i + 1, len(laid_out)):
                overlap = _rect_overlap_ratio(laid_out[i].box, laid_out[j].box)
                self.assertLess(
                    overlap,
                    0.05,
                    f"实拍排版中 {laid_out[i].id} 与 {laid_out[j].id} 批注框重叠: {overlap:.2%}",
                )
                crossed = _segments_intersect(
                    segments[i][0], segments[i][1], segments[j][0], segments[j][1]
                )
                self.assertFalse(
                    crossed,
                    f"实拍排版中 {laid_out[i].id} 与 {laid_out[j].id} 的引导箭头发生交叉打结",
                )

    def test_deterministic_strokes_and_arrow_helper(self) -> None:
        """校验手绘笔迹生成具有确定性，并覆盖全部 5 种标记与独立箭头函数。"""
        anchor = Rect(0.15, 0.25, 0.22, 0.06)
        box = Rect(0.62, 0.24, 0.25, 0.09)

        for mark_type in ("circle", "underline", "wavy", "check", "bracket"):
            ann = AnnotationItem(
                id=f"det-{mark_type}",
                category="correction",
                color=CATEGORY_META["correction"]["color"],
                text="确定性测试批注",
                anchor=anchor,
                box=box,
                mark_type=mark_type,
            )
            s1 = build_strokes_for_annotation(ann)
            s2 = build_strokes_for_annotation(ann)
            self._assert_strokes_valid(s1, f"mark={mark_type}")
            self.assertEqual([s.to_dict() for s in s1], [s.to_dict() for s in s2])
            self.assertEqual(s1[0].kind, mark_type)

        arrow = build_arrow_stroke(box, anchor, seed="arrow-seed-1")
        self.assertEqual(arrow.kind, "arrow")
        self._assert_strokes_valid([arrow], "build_arrow_stroke")

    def test_ai_annotator_stub_raises_not_implemented(self) -> None:
        """断言 AIAnnotatorStub 不会静默运行，明确抛出 NotImplementedError。"""
        analysis = analyze_note_image(_make_blank_white_image_bytes())
        stub = AIAnnotatorStub()
        with self.assertRaises(NotImplementedError) as ctx:
            stub.generate(analysis)
        self.assertIn("真实 AI", str(ctx.exception))

    def test_blank_white_image_fallback(self) -> None:
        """断言纯白空白图片兜底流程不崩溃，且仍能产出合法的四色批注。"""
        analysis = analyze_note_image(_make_blank_white_image_bytes())
        self.assertEqual(analysis.content_regions, [])
        self.assertIsNotNone(analysis.paper_bounds)

        items = MockAnnotator().generate(analysis)
        self.assertGreaterEqual(len(items), 4)

        expected_categories = {"correction", "supplement", "encouragement", "inspiration"}
        self.assertTrue(expected_categories.issubset({item.category for item in items}))

        for item in items:
            self._assert_rect_valid(item.anchor, f"blank.{item.id}.anchor")
            self._assert_rect_valid(item.box, f"blank.{item.id}.box", allow_outside=True)
            self._assert_strokes_valid(item.strokes, f"blank.{item.id}.strokes", allow_outside=True)

    def test_mock_annotator_subject_style_and_hint_differentiation(self) -> None:
        """验证 MockAnnotator 切换不同学科/风格/自定义要求时产出差异化四色批注且无越界。"""
        analysis = analyze_note_image(_make_simulated_note_image_bytes())
        annotator = MockAnnotator()
        expected_categories = {"correction", "supplement", "encouragement", "inspiration"}

        texts_by_subject: dict[str, tuple[str, ...]] = {}
        for subject in ("general", "english", "math", "cs", "humanities"):
            items = annotator.generate(analysis, subject=subject, style="gentle")
            self.assertGreaterEqual(len(items), 4)
            self.assertTrue(expected_categories.issubset({it.category for it in items}))
            for it in items:
                self._assert_rect_valid(it.anchor, f"{subject}.{it.id}.anchor")
                self._assert_rect_valid(it.box, f"{subject}.{it.id}.box", allow_outside=True)
                self._assert_strokes_valid(it.strokes, f"{subject}.{it.id}.strokes", allow_outside=True)
            texts_by_subject[subject] = tuple(it.text for it in items)

        # 断言 english / math / cs / humanities / general 彼此产出明显差异化文案
        self.assertEqual(len(set(texts_by_subject.values())), 5, "不同学科的 Mock 批注内容应当互不相同")
        self.assertTrue(any("时态" in t or "高级替换" in t or "英语" in t for t in texts_by_subject["english"]))
        self.assertTrue(any("负号" in t or "定理" in t or "矩阵" in t for t in texts_by_subject["math"]))
        self.assertTrue(any("复杂度" in t or "越界" in t or "并发" in t for t in texts_by_subject["cs"]))

        # 验证不同风格（gentle vs strict vs exam）与 custom_hint 呼应
        gentle_texts = tuple(it.text for it in annotator.generate(analysis, subject="english", style="gentle"))
        strict_texts = tuple(it.text for it in annotator.generate(analysis, subject="english", style="strict"))
        exam_texts = tuple(
            it.text
            for it in annotator.generate(
                analysis,
                subject="english",
                style="exam",
                custom_hint="重点查时态和搭配",
            )
        )
        self.assertNotEqual(gentle_texts, strict_texts)
        self.assertNotEqual(gentle_texts, exam_texts)
        self.assertNotEqual(strict_texts, exam_texts)
        self.assertTrue(any("重点查时态和搭配" in t for t in exam_texts), "Mock 批注应呼应 custom_hint")


if __name__ == "__main__":
    unittest.main(verbosity=2)
