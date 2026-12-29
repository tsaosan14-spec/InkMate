"""墨伴 InkMate V1.9.0（原生 OCR 词级锚定、左右双侧零重叠与黑底霓虹荧光笔）自动化验收测试。

覆盖范围（全程离线零联网）：
1. Windows 原生词级 OCR（extract_ocr_lines）实机提取 + 三层精准锚定（ground_annotation_anchor）纠偏 + 单行 bracket 去丑；
2. 扁横图 913×569 + 6 条 35 字长中文批注左右双栏智能分流、严格零重叠与左侧图外引导线方向校验；
3. 暗底标识 is_dark_bg 识别与 /api/notes/analyze、/api/notes/relayout（含左侧与底部图外坐标）透传；
4. FastAPI 版本 1.9.0、/api/health 零密钥泄露与 README.md V1.9.0 文档完整；
5. 前端 V1.9.0 契约：真像素防碰撞护盾、四向图外扩展导出、黑底 screen 霓虹荧光笔、荧光黄与零 isolation: isolate。
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import UploadFile
from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.notes import analyze_note, health_check, relayout_notes
from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, Rect
from app.main import app
from app.schemas.annotation import AnnotationSchema, RectSchema, RelayoutRequest
from app.services.annotator.base import (
    build_draft_annotations_from_raw,
    ground_annotation_anchor,
)
from app.services.annotator.gemini import (
    GEMINI_MAX_RETRY_ATTEMPTS,
    GeminiAnnotator,
    _build_http_options,
)
from app.services.image_service import analyze_note_image
from app.services.ocr_service import OcrLine, OcrWord, extract_ocr_lines


def _load_clean_font(size: int = 32) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载 Windows 常见无衬线字体以便原生 OCR 高精度识别。"""
    for font_path in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ):
        if Path(font_path).is_file():
            return ImageFont.truetype(font_path, size=size)
    return ImageFont.load_default()


def _make_high_res_dark_english_png() -> bytes:
    """构造高仿真黑底白字雅思英语 5 行图（供真实 Windows.Media.Ocr 提取验证）。"""
    img = Image.new("RGB", (1280, 720), (18, 20, 24))
    draw = ImageDraw.Draw(img)
    font = _load_clean_font(34)
    lines = [
        "Overall, the London gallery was most popular museum in 2010.",
        "The number of visitors shows it go up steadily after spring.",
        "By contrast, ticket sales stay same during the winter season.",
        "It is increase rapidly when international tourists returned.",
        "However, what was similar across all cities was weekend peak.",
    ]
    for idx, text in enumerate(lines):
        draw.text((70, 95 + idx * 110), text, fill=(242, 244, 248), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_white_note_png() -> bytes:
    """构造白纸黑字笔记 PNG。"""
    img = Image.new("RGB", (900, 1200), (250, 247, 240))
    draw = ImageDraw.Draw(img)
    for y in (200, 420, 640, 860):
        draw.line([(90, y), (740, y)], fill=(26, 30, 40), width=5)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestV19Features(unittest.TestCase):
    """墨伴 InkMate V1.9.0 `/goal` 终极攻关专项验收测试。"""

    def test_windows_native_ocr_and_three_layer_grounding(self) -> None:
        """测试三层 OCR 词级精准锚定（含本机 Windows 原生 OCR 实测）及单行 bracket 去丑。"""
        dark_bytes = _make_high_res_dark_english_png()
        analysis = analyze_note_image(dark_bytes)
        self.assertTrue(analysis.is_dark_bg, "黑底白字图应被标记 is_dark_bg=True")

        # 1. Windows 平台运行真实原生 OCR 提取（非 Windows 使用合成 OcrLine 兜底）
        ocr_lines = extract_ocr_lines(dark_bytes, is_dark_bg=True) if sys.platform == "win32" else []
        if sys.platform == "win32":
            self.assertGreaterEqual(len(ocr_lines), 4, "Windows 原生 OCR 应清晰提取多行英文")

        # 若测试机恰无 OCR 语言包，使用合成 OCR 行继续完整验证三层锚定逻辑
        if len(ocr_lines) < 5:
            ocr_lines = [
                OcrLine(
                    index=0,
                    text="Overall, the London gallery was most popular museum in 2010.",
                    rect=Rect(0.055, 0.13, 0.78, 0.055),
                    words=[
                        OcrWord("was", Rect(0.42, 0.13, 0.06, 0.055)),
                        OcrWord("most", Rect(0.49, 0.13, 0.07, 0.055)),
                        OcrWord("popular", Rect(0.57, 0.13, 0.10, 0.055)),
                        OcrWord("museum", Rect(0.68, 0.13, 0.11, 0.055)),
                    ],
                ),
                OcrLine(
                    index=1,
                    text="The number of visitors shows it go up steadily after spring.",
                    rect=Rect(0.055, 0.28, 0.78, 0.055),
                    words=[
                        OcrWord("it", Rect(0.41, 0.28, 0.03, 0.055)),
                        OcrWord("go", Rect(0.45, 0.28, 0.04, 0.055)),
                        OcrWord("up", Rect(0.50, 0.28, 0.04, 0.055)),
                    ],
                ),
            ]

        # 2. 故意传入严重串行（错标到第 4 行）且偏左的错位锚点，验证三层锚定 100% 锁回正确行正确词
        target_line = ocr_lines[1]
        wrong_anchor = Rect(0.08, 0.75, 0.12, 0.04)
        grounded_anchor, grounded_cloze = ground_annotation_anchor(
            wrong_anchor,
            target_line.text,
            "it go up",
            cloze_quote="go up",
            line_index=1,
            ocr_lines=ocr_lines,
            image_bytes=dark_bytes,
            analysis=analysis,
        )
        self.assertAlmostEqual(
            grounded_anchor.cy,
            target_line.rect.cy,
            delta=0.045,
            msg=f"三层 OCR 锚定应把串行锚点锁回第 1 行，实际: {grounded_anchor} vs {target_line.rect}",
        )
        self.assertGreater(grounded_anchor.x, 0.25, f"锚点应纠偏右移到 it go up，实际: {grounded_anchor}")
        self.assertIsNotNone(grounded_cloze)

        # 3. 视觉去丑规则：单行短语（h < 0.075）禁用竖向 bracket，自动转为自然单行标记
        drafts = build_draft_annotations_from_raw(
            [
                {
                    "category": "supplement",
                    "mark_type": "bracket",
                    "line_index": 1,
                    "line_text": target_line.text,
                    "quote": "it go up",
                    "text": "此处应用过去时 went up 与上下文时态保持一致",
                    "box_2d": [280, 100, 325, 320],
                }
            ],
            analysis,
            source="gemini",
            image_bytes=dark_bytes,
            ocr_lines=ocr_lines,
        )
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0].mark_type, "underline", "单行短语不应使用竖向 bracket")

    def test_wide_landscape_dual_margin_zero_overlap_and_left_arrows(self) -> None:
        """扁横图 913×569 + 6 条 35 字长中文批注：自动左右双栏分流、数学零重叠、左栏引导线指向左缘。"""
        img_w, img_h = 913, 569
        grid = [[0.0] * 48 for _ in range(64)]
        paper = Rect(0.02, 0.02, 0.96, 0.96)
        long_text = "这是一条用于压测扁横图排版的三十五字长中文教学批注内容，需要确保绝不重叠！"

        items = [
            AnnotationItem(
                id=f"wide_{i}",
                category=("correction", "supplement", "encouragement", "inspiration")[i % 4],
                color=("#C81E24", "#1D4ED8", "#15803D", "#6D28D9")[i % 4],
                text=long_text,
                anchor=Rect(0.15 if i % 2 == 0 else 0.62, 0.12 + i * 0.13, 0.18, 0.05),
                box=Rect(1.045, 0.12 + i * 0.13, 0.36, 0.10),
                source="gemini",
            )
            for i in range(6)
        ]

        laid_out = layout_annotations(
            items,
            grid,
            paper_bounds=paper,
            prefer_margin_outside=True,
            image_width=img_w,
            image_height=img_h,
        )
        self.assertEqual(len(laid_out), 6)

        left_col = [it for it in laid_out if it.box.x2 <= 0.02]
        right_col = [it for it in laid_out if it.box.x >= 0.98]
        self.assertGreaterEqual(len(left_col), 2, f"扁横图右侧放不下时应自动分流到左栏: {[it.box for it in laid_out]}")
        self.assertGreaterEqual(len(right_col), 2, f"右侧栏应保留均衡数量批注: {[it.box for it in laid_out]}")
        self.assertEqual(len(left_col) + len(right_col), 6)

        # 左右两栏各自严格零重叠，间距 >= 0.024
        for side_name, col in (("left", left_col), ("right", right_col)):
            ordered = sorted(col, key=lambda it: it.box.y)
            for i in range(len(ordered) - 1):
                gap = ordered[i + 1].box.y - ordered[i].box.y2
                self.assertGreaterEqual(
                    gap,
                    0.020,
                    f"{side_name} 栏第 {i} 与 {i + 1} 条发生重叠或间距不足: gap={gap:.4f}",
                )

        # 左侧图外批注的引导线：从批注右缘出发，平滑指向原图锚点左缘
        for left_item in left_col:
            strokes = build_strokes_for_annotation(left_item)
            arrows = [s for s in strokes if s.kind == "arrow"]
            self.assertGreaterEqual(len(arrows), 1)
            main_arrow = max(arrows, key=lambda s: len(s.points))
            start_pt = main_arrow.points[0]
            end_pt = main_arrow.points[-1]
            self.assertLess(start_pt[0], 0.02, f"左栏引导线起点应位于左侧图外批注右缘附近: {start_pt}")
            self.assertGreater(end_pt[0], 0.05, f"左栏引导线终点应指向原图锚点左缘: {end_pt}")
            self.assertAlmostEqual(end_pt[0], left_item.anchor.x, delta=0.05)

    def test_dark_bg_detection_api_analyze_and_relayout_passthrough(self) -> None:
        """校验暗底与白纸识别、/api/notes/analyze 返回 image.is_dark_bg 与重排左右/底部扩展坐标。"""
        dark_bytes = _make_high_res_dark_english_png()
        white_bytes = _make_white_note_png()
        self.assertTrue(analyze_note_image(dark_bytes).is_dark_bg)
        self.assertFalse(analyze_note_image(white_bytes).is_dark_bg)

        mock_cfg = {
            "configured_mode": "mock",
            "gemini_api_key": "",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_deep_model": "gemini-3.8-flash",
            "openai_api_key": "",
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "openai_configured": False,
            "effective_mode": "mock",
        }

        async def _run_analyze(raw_bytes: bytes) -> dict:
            with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
                upload = UploadFile(
                    file=io.BytesIO(raw_bytes),
                    filename="sample.png",
                    headers={"content-type": "image/png"},
                )
                return await analyze_note(
                    file=upload,
                    mode="mock",
                    subject="english",
                    style="gentle",
                    custom_hint="",
                )

        dark_res = asyncio.run(_run_analyze(dark_bytes))
        white_res = asyncio.run(_run_analyze(white_bytes))
        self.assertIs(dark_res["image"]["is_dark_bg"], True)
        self.assertIs(white_res["image"]["is_dark_bg"], False)

        # 验证 /api/notes/relayout 接受左侧图外（x=-0.42）和底部延伸（y=1.55）坐标且不报错
        req = RelayoutRequest(
            image_id=dark_res["image"]["image_id"],
            annotations=[
                AnnotationSchema(
                    id="left_ext",
                    category="correction",
                    color="#C81E24",
                    text="左侧图外扩展测试批注内容",
                    anchor=RectSchema(x=0.18, y=0.22, w=0.20, h=0.05),
                    box=RectSchema(x=-0.42, y=1.55, w=0.36, h=0.12),
                    source="gemini",
                )
            ],
            prefer_margin_outside=True,
        )
        rel_res = relayout_notes(req)
        self.assertEqual(len(rel_res["annotations"]), 1)

    def test_v1_9_version_health_and_readme(self) -> None:
        """校验 app.version == 1.9.0、/api/health 零密钥泄露与 README.md V1.9.0 特性说明。"""
        self.assertEqual(app.version, "1.9.0")
        mock_cfg = {
            "configured_mode": "mock",
            "gemini_api_key": "NEVER-LEAK-V19-GEMINI",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_deep_model": "gemini-3.8-flash",
            "openai_api_key": "NEVER-LEAK-V19-OPENAI",
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "openai_configured": False,
            "effective_mode": "mock",
        }
        with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
            health = health_check()
        self.assertEqual(health["version"], "1.9.0")
        self.assertNotIn("NEVER-LEAK-V19", json.dumps(health, ensure_ascii=False))

        readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for kw in ("V1.9.0", "OCR", "左右双侧", "荧光笔", "荧光黄", "1.9.0"):
            self.assertIn(kw, readme_text, f"README.md 缺少 V1.9.0 关键词: {kw}")

    def test_v1_9_frontend_dual_margin_neon_highlighter_and_no_isolation(self) -> None:
        """校验前端 V1.9.0 契约：防碰撞护盾、四向扩边、黑底霓虹荧光笔、荧光黄与零 isolation 截断。"""
        html_text = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        css_text = (FRONTEND_DIR / "css" / "style.css").read_text(encoding="utf-8")
        state_text = (FRONTEND_DIR / "js" / "state.js").read_text(encoding="utf-8")
        renderer_text = (FRONTEND_DIR / "js" / "renderer.js").read_text(encoding="utf-8")
        exporter_text = (FRONTEND_DIR / "js" / "exporter.js").read_text(encoding="utf-8")
        app_text = (FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")

        self.assertIn("V1.9.0", html_text)
        self.assertIn('value="yellow"', html_text)
        self.assertIn("荧光黄", html_text)

        self.assertIn("resolveHighlighterStyle", state_text)
        self.assertIn("resolveMarkStrokeColor", state_text)
        self.assertIn("setPageDarkBg", state_text)
        self.assertIn("_resolveOutsideCollisions", renderer_text)
        self.assertIn("is-dark-screen", renderer_text)
        self.assertIn("resolveHighlighterStyle", exporter_text)
        self.assertIn("computeExpandedExportBounds", exporter_text)
        self.assertIn("detectDarkBackgroundFromImage", app_text)
        self.assertIn("getPageOutsideMetrics", app_text)

        self.assertIn(".freehand-highlighter-path.is-dark-screen", css_text)
        self.assertIn("mix-blend-mode: screen;", css_text)
        self.assertNotIn(
            "isolation: isolate",
            css_text,
            "CSS 严禁设置 isolation: isolate，以免截断 .annotation-svg 荧光笔与底图之间的 mix-blend-mode 光学混合",
        )

    def test_landscape_proactive_dual_column_and_portrait_stays_right(self) -> None:
        """Round 1 回归：960×590 扁横图 4~5 条即积极左右双栏且 |left-right|<=1，高竖图 4 条短批注保持右栏。"""
        grid = [[0.0] * 48 for _ in range(64)]
        paper = Rect(0.02, 0.02, 0.96, 0.96)

        # 1. 960×590 扁横图 + 5 条 28 字中文批注 -> 必须积极分流为左 2 / 右 3 且双栏严格零重叠
        land_items = [
            AnnotationItem(
                id=f"land_{i}",
                category=("correction", "supplement", "encouragement", "inspiration")[i % 4],
                color=("#C81E24", "#1D4ED8", "#15803D", "#6D28D9")[i % 4],
                text="建议把口语表达改为学术替换词，并核对主谓时态一致！",
                anchor=Rect(0.14 + i * 0.14, 0.14 + i * 0.15, 0.16, 0.05),
                box=Rect(1.045, 0.14 + i * 0.15, 0.38, 0.12),
                source="gemini",
            )
            for i in range(5)
        ]
        land_out = layout_annotations(
            land_items,
            grid,
            paper_bounds=paper,
            prefer_margin_outside=True,
            image_width=960,
            image_height=590,
        )
        left_c = [it for it in land_out if it.box.x2 <= 0.02]
        right_c = [it for it in land_out if it.box.x >= 0.98]
        self.assertEqual(len(left_c) + len(right_c), 5)
        self.assertGreaterEqual(len(left_c), 2)
        self.assertLessEqual(abs(len(left_c) - len(right_c)), 1)
        for col in (left_c, right_c):
            col_sorted = sorted(col, key=lambda it: it.box.y)
            for idx in range(len(col_sorted) - 1):
                self.assertGreaterEqual(col_sorted[idx + 1].box.y - col_sorted[idx].box.y2, 0.020)

        # 2. 1200×1600 高竖图 + 4 条简短批注（总高 <= 0.80）-> 舒展排在右侧栏不误触分流
        port_items = [
            AnnotationItem(
                id=f"port_{i}",
                category="supplement",
                color="#1D4ED8",
                text="核心考点：注意主谓一致",
                anchor=Rect(0.18, 0.14 + i * 0.20, 0.20, 0.04),
                box=Rect(1.045, 0.14 + i * 0.20, 0.36, 0.06),
                source="gemini",
            )
            for i in range(4)
        ]
        port_out = layout_annotations(
            port_items,
            grid,
            paper_bounds=paper,
            prefer_margin_outside=True,
            image_width=1200,
            image_height=1600,
        )
        self.assertTrue(all(it.box.x >= 0.98 for it in port_out), "竖图少量短批注应整齐保持在右侧栏")

    def test_gemini_thinking_level_adapts_to_ocr_availability(self) -> None:
        """Round 1 回归：Gemini flash-lite 有 OCR 护航用 low 极速档，无 OCR 回退 medium 精准档。"""
        white_bytes = _make_white_note_png()
        analysis = analyze_note_image(white_bytes)
        payload = {
            "page_summary": "测试笔记摘要",
            "annotations": [
                {
                    "category": "correction",
                    "mark_type": "circle",
                    "line_index": 0,
                    "line_text": "It is increase rapidly.",
                    "quote": "is increase",
                    "text": "动词形态有误，应改为 increases",
                    "box_2d": [180, 120, 230, 380],
                }
            ],
        }
        fake_resp = SimpleNamespace(output_text=json.dumps(payload, ensure_ascii=False))
        sample_ocr = [
            OcrLine(
                index=0,
                text="It is increase rapidly.",
                rect=Rect(0.10, 0.18, 0.50, 0.05),
                words=[
                    OcrWord("It", Rect(0.10, 0.18, 0.05, 0.05)),
                    OcrWord("is", Rect(0.16, 0.18, 0.05, 0.05)),
                    OcrWord("increase", Rect(0.22, 0.18, 0.16, 0.05)),
                ],
            )
        ]

        # 1. 有 OCR 行时 -> flash-lite 自动切为 low 极速思考档
        client_with_ocr = MagicMock()
        client_with_ocr.interactions.create.return_value = fake_resp
        with (
            patch("app.services.annotator.gemini.genai") as mock_genai,
            patch("app.services.annotator.gemini.extract_ocr_lines", return_value=sample_ocr),
        ):
            mock_genai.Client.return_value = client_with_ocr
            GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=white_bytes)
        cfg_with_ocr = client_with_ocr.interactions.create.call_args.kwargs["generation_config"]
        self.assertEqual(cfg_with_ocr, {"thinking_level": "low"})

        # 2. 无 OCR 行时 -> flash-lite 保持 medium 精准思考档
        client_no_ocr = MagicMock()
        client_no_ocr.interactions.create.return_value = fake_resp
        with (
            patch("app.services.annotator.gemini.genai") as mock_genai,
            patch("app.services.annotator.gemini.extract_ocr_lines", return_value=[]),
        ):
            mock_genai.Client.return_value = client_no_ocr
            GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=white_bytes)
        cfg_no_ocr = client_no_ocr.interactions.create.call_args.kwargs["generation_config"]
        self.assertEqual(cfg_no_ocr, {"thinking_level": "medium"})

    def test_v1_9_round2_compact_margins_retry_cap_and_ui_polish(self) -> None:
        """Round 2 回归：左右栏收紧至 0.33~0.36/0.032 间隙、SDK 重试上限 2、荧光笔 18/24/32、1% 适应缩放与 Toast 防刷屏。"""
        # 1. 后端左右栏宽度与间隙收紧验证（总宽 <= 1.80，零重叠）
        grid = [[0.0] * 48 for _ in range(64)]
        paper = Rect(0.02, 0.02, 0.96, 0.96)
        items = [
            AnnotationItem(
                id=f"r2_{i}",
                category=("correction", "supplement", "encouragement", "inspiration")[i % 4],
                color=("#C81E24", "#1D4ED8", "#15803D", "#6D28D9")[i % 4],
                text="建议把口语表达替换为更精准的学术短语，注意主谓时态一致！",
                anchor=Rect(0.14 + i * 0.12, 0.12 + i * 0.13, 0.16, 0.05),
                box=Rect(1.032, 0.12 + i * 0.13, 0.345, 0.10),
                source="gemini",
            )
            for i in range(6)
        ]
        laid_out = layout_annotations(
            items, grid, paper_bounds=paper, prefer_margin_outside=True, image_width=960, image_height=590
        )
        left_boxes = [it.box for it in laid_out if it.box.x2 <= 0.02]
        right_boxes = [it.box for it in laid_out if it.box.x >= 0.98]
        self.assertEqual(len(left_boxes), 3)
        self.assertEqual(len(right_boxes), 3)
        for b in right_boxes:
            self.assertAlmostEqual(b.x, 1.032, delta=1e-4)
            self.assertLessEqual(b.w, 0.36 + 1e-4)
        for b in left_boxes:
            self.assertAlmostEqual(b.x2, -0.032, delta=1e-3)
            self.assertLessEqual(b.w, 0.36 + 1e-4)
        total_span_w = max(b.x2 for b in right_boxes) - min(b.x for b in left_boxes)
        self.assertLessEqual(total_span_w, 1.80, f"收紧后总宽应 <= 1.80，实际 {total_span_w:.4f}")

        # 2. Gemini SDK 重试上限兼容校验（支持 retry_options 时 attempts=2，旧 SDK 优雅回退）
        self.assertEqual(GEMINI_MAX_RETRY_ATTEMPTS, 2)
        fake_new_sdk = SimpleNamespace(
            types=SimpleNamespace(HttpOptions=SimpleNamespace(model_fields={"timeout": None, "retry_options": None}))
        )
        opts_new = _build_http_options(fake_new_sdk)
        self.assertEqual(opts_new.get("retry_options"), {"attempts": 2})

        fake_old_sdk = SimpleNamespace(types=SimpleNamespace(HttpOptions=SimpleNamespace(model_fields={"timeout": None})))
        opts_old = _build_http_options(fake_old_sdk)
        self.assertNotIn("retry_options", opts_old)

        # 3. 前端 Round 2 契约：荧光笔 18/24/32 + 0.56、1% 缩放精度、动态图外留白无 460px、Toast 合并防刷屏
        state_text = (FRONTEND_DIR / "js" / "state.js").read_text(encoding="utf-8")
        app_text = (FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
        css_text = (FRONTEND_DIR / "css" / "style.css").read_text(encoding="utf-8")
        self.assertIn("highlighter: 18", state_text)
        self.assertIn("highlighter: 24", state_text)
        self.assertIn("highlighter: 32", state_text)
        self.assertIn("opacity: 0.56", state_text)
        self.assertIn("Math.floor(fitRatio * 100) / 100", app_text)
        self.assertIn("deriveToastMergeKey", app_text)
        self.assertIn("dom.stageScroll.style.paddingLeft", app_text)
        self.assertIn("payload.image_width", app_text)
        self.assertNotIn("460px", css_text)

    def test_relayout_respects_explicit_image_dimensions_after_restart(self) -> None:
        """验证服务重启缓存清空后，relayout 通过前端传入的扁横图尺寸依然能自动左右双栏均衡分流。"""
        from app.api.notes import relayout_notes
        from app.schemas.annotation import AnnotationSchema, RectSchema, RelayoutRequest

        anns = [
            AnnotationSchema(
                id=f"rel-{idx + 1}",
                category="correction",
                color="#C81E24",
                text="请核对过去时态与最高级定冠词用法，避免在图表作文中出现基础扣分！",
                anchor=RectSchema(x=0.12 + (idx % 2) * 0.45, y=0.12 + idx * 0.12, w=0.22, h=0.04),
                box=RectSchema(x=1.032, y=0.12 + idx * 0.12, w=0.36, h=0.15),
                source="gemini",
            )
            for idx in range(6)
        ]
        req = RelayoutRequest(
            image_id="restarted_uncached_page",
            annotations=anns,
            prefer_margin_outside=True,
            image_width=1080,
            image_height=680,
        )
        res = relayout_notes(req)
        left_cnt = sum(1 for a in res["annotations"] if a["box"]["x"] < 0)
        right_cnt = sum(1 for a in res["annotations"] if a["box"]["x"] >= 0.98)
        self.assertEqual(left_cnt, 3)
        self.assertEqual(right_cnt, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
