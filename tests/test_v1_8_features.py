"""墨伴 InkMate V1.8.0（14 项实测深度重构）自动化验收测试（全程离线，零联网）。

覆盖范围：
1. 黑底白字满版英语截图识别（RGB(24,24,24) + 6 行满宽白字）+ 默认右侧图外零堆叠排布（box.x >= 1.0）+ 图外曲线引导线；
2. AI 精准锚点保真（防拉偏 #12）：source="gemini" 的紧致单词锚点经 layout_annotations 后原位保真不左偏；
3. 词级精准挖空 cloze_box / cloze_hint + 先 quote 后 box_2d 解析（Mock 5 学科 + 离线 Gemini，含缺失自动派生 + 896px/18_000ms）；
4. 后端版本 1.8.0、/api/health 零密钥泄露、RelayoutRequest 图外坐标与 prefer_margin_outside 透传；
5. 前端 V1.8.0 全套契约（双图并排分屏同步、真全屏 + fullscreenchange + Esc 按钮聚焦放行、V 键轻按切换、
   L 型角标调宽/调字号、词级挖空 cloze_box、离屏扩边导出、分类折叠标签栏、显眼撤回键与「↻ 旋转」、mobile.html 大片可点击区）。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.notes import health_check, relayout_notes
from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, Rect
from app.main import app
from app.schemas.annotation import AnnotationSchema, RectSchema, RelayoutRequest
from app.services.annotator.base import calibrate_anchor_by_line_text
from app.services.annotator.gemini import GEMINI_TIMEOUT_MS, GeminiAnnotator
from app.services.annotator.mock import MockAnnotator
from app.services.image_service import analyze_note_image


def _make_dark_mode_ielts_png(width: int = 960, height: int = 1200) -> bytes:
    """构造黑底白字满版雅思英语截图（背景 RGB(24,24,24) + 6 行满宽亮白文字笔划）。"""
    img = Image.new("RGB", (width, height), (24, 24, 24))
    draw = ImageDraw.Draw(img)
    line_ys = [150, 310, 470, 630, 790, 950]
    white = (238, 240, 245)
    for row_idx, y_mid in enumerate(line_ys):
        # 模拟满宽英文印刷/手写行（左侧到右侧 65..895px）
        for x in range(70, 880, 18):
            h = 11 + ((x + row_idx * 7) % 7)
            draw.line([(x, y_mid - h // 2), (x + 11, y_mid + h // 2)], fill=white, width=4)
            draw.line([(x + 3, y_mid + 3), (x + 13, y_mid - 2)], fill=white, width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestV18Features(unittest.TestCase):
    """墨伴 InkMate V1.8.0 核心重构验收测试。"""

    def test_dark_mode_english_detection_and_outside_margin_zero_overlap(self) -> None:
        """黑底白字满版英语截图识别 + 默认右侧图外单列零堆叠排布 + 引导线延伸到图外。"""
        dark_bytes = _make_dark_mode_ielts_png()
        analysis = analyze_note_image(dark_bytes)

        # 1. 黑底白字截图必须识别出亮色文字行，绝不漏检为空
        self.assertGreaterEqual(
            len(analysis.content_regions),
            4,
            f"黑底白字截图漏检文字行，仅检出 {len(analysis.content_regions)} 处",
        )
        mean_grid_ink = sum(sum(r) for r in analysis.ink_grid) / (
            len(analysis.ink_grid) * len(analysis.ink_grid[0])
        )
        self.assertGreater(mean_grid_ink, 0.03, "黑底白字截图墨迹网格不应为空")

        # 2. 构造 6 条分布于各行的批注，默认 prefer_margin_outside=True 排到右侧画布外
        drafts = [
            AnnotationItem(
                id=f"dark_{i}",
                category=("correction", "supplement", "encouragement", "inspiration")[i % 4],
                color=("#C81E24", "#1D4ED8", "#15803D", "#6D28D9")[i % 4],
                text=f"第 {i + 1} 行：建议用更精准的学术替换词提升表达地道度",
                anchor=Rect(0.28 + (i % 3) * 0.14, 0.11 + i * 0.13, 0.18, 0.036),
                box=Rect(0.6, 0.11 + i * 0.13, 0.25, 0.06),
                source="gemini",
            )
            for i in range(6)
        ]

        laid_out = layout_annotations(
            drafts,
            analysis.ink_grid,
            paper_bounds=analysis.paper_bounds,
            prefer_margin_outside=True,
        )
        self.assertEqual(len(laid_out), 6)

        for item in laid_out:
            self.assertGreaterEqual(item.box.x, 1.0, f"{item.id} 默认应排在图片右侧画布外: {item.box}")
            self.assertLessEqual(item.box.x2, 1.68 + 1e-4, f"{item.id} 超出画布扩展右界: {item.box}")
            strokes = build_strokes_for_annotation(item)
            arrow_strokes = [s for s in strokes if s.kind == "arrow"]
            self.assertGreaterEqual(len(arrow_strokes), 1, f"{item.id} 图外批注应生成引导线")
            xs = [pt[0] for s in arrow_strokes for pt in s.points]
            self.assertGreater(max(xs), 1.0, f"{item.id} 引导线应平滑延伸至图外右侧")
            self.assertLess(min(xs), 1.0, f"{item.id} 引导线另一端应指回原图锚点")

        # 3. 严格零堆叠且垂直间距 >= 0.015
        by_y = sorted(laid_out, key=lambda it: it.box.y)
        for i in range(len(by_y) - 1):
            gap = by_y[i + 1].box.y - by_y[i].box.y2
            self.assertGreaterEqual(
                gap,
                0.015,
                f"图外批注 {by_y[i].id} 与 {by_y[i + 1].id} 间距不足导致拥挤/堆叠: gap={gap:.4f}",
            )

    def test_ai_anchor_preserved_without_ink_drift(self) -> None:
        """AI 精准锚点保真（防拉偏 #12）：source='gemini' 在满行墨迹中不被吸附左偏。"""
        dark_bytes = _make_dark_mode_ielts_png()
        analysis = analyze_note_image(dark_bytes)
        exact_anchor = Rect(0.612, 0.254, 0.095, 0.032)

        for prefer_outside in (True, False):
            with self.subTest(prefer_outside=prefer_outside):
                item = AnnotationItem(
                    id="exact_what",
                    category="correction",
                    color="#C81E24",
                    text="此处 what 引导主语从句，注意谓语单复数",
                    anchor=exact_anchor,
                    box=Rect(0.65, 0.25, 0.24, 0.06),
                    source="gemini",
                    quote="what was similar",
                    cloze_box=Rect(0.612, 0.254, 0.048, 0.032),
                    cloze_hint="从句引导词",
                )
                laid_out = layout_annotations(
                    [item],
                    analysis.ink_grid,
                    paper_bounds=analysis.paper_bounds,
                    prefer_margin_outside=prefer_outside,
                )
                res_anchor = laid_out[0].anchor
                self.assertAlmostEqual(res_anchor.x, exact_anchor.x, delta=1e-3)
                self.assertAlmostEqual(res_anchor.y, exact_anchor.y, delta=1e-3)
                self.assertAlmostEqual(res_anchor.w, exact_anchor.w, delta=1e-3)
                self.assertAlmostEqual(res_anchor.h, exact_anchor.h, delta=1e-3)

    def test_word_level_cloze_quote_and_gemini_speedup(self) -> None:
        """校验词级挖空 cloze_box/cloze_hint + quote/line_text（Mock 5 学科 + 离线 Gemini）与 1440px/35s 高清配置。"""
        self.assertEqual(GEMINI_TIMEOUT_MS, 35_000)

        # 生成一张超大图验证发送给 Gemini 时压缩至长边 <= 1440px
        big_img = Image.new("RGB", (2200, 1400), (248, 246, 240))
        draw = ImageDraw.Draw(big_img)
        for y in (260, 520, 780, 1040):
            draw.line([(140, y), (1800, y)], fill=(30, 34, 42), width=7)
        buf = io.BytesIO()
        big_img.save(buf, format="JPEG", quality=92)
        big_bytes = buf.getvalue()
        analysis = analyze_note_image(big_bytes)

        # 1. Mock 5 学科均产出 line_text、quote、紧凑 cloze_box 与 cloze_hint
        for subj in ("general", "english", "math", "cs", "humanities"):
            items = MockAnnotator().generate(analysis, subject=subj)
            self.assertGreaterEqual(len(items), 4)
            for it in items:
                self.assertTrue(len(it.line_text) > 0, f"{subj} Mock 缺少 line_text")
                self.assertTrue(len(it.quote) > 0, f"{subj} Mock 缺少 quote")
                self.assertIsNotNone(it.cloze_box, f"{subj} Mock 缺少 cloze_box")
                assert it.cloze_box is not None
                self.assertLessEqual(it.cloze_box.w, 0.25, f"{subj} cloze_box 过宽不像词级挖空")
                self.assertTrue(1 <= len(it.cloze_hint) <= 10, f"{subj} cloze_hint 不规范: {it.cloze_hint}")

        # 2. 离线 Gemini：同时覆盖显式 cloze_box_2d 与缺失自动派生紧凑词框
        payload = {
            "page_summary": "雅思图表作文高频替换与语法精修",
            "annotations": [
                {
                    "category": "correction",
                    "mark_type": "circle",
                    "line_text": "Overall, what was similar in both charts was the steady growth.",
                    "quote": "what was similar",
                    "text": "主语从句表达略口语，建议改为 a similar trend was observed",
                    "tags": ["主语从句", "学术表达"],
                    "box_2d": [180, 180, 230, 420],
                    "cloze_box_2d": [182, 184, 226, 260],
                    "cloze_hint": "可替换表达",
                },
                {
                    "category": "supplement",
                    "mark_type": "underline",
                    "line_text": "There was a sharp increase in solar power usage after 2010.",
                    "quote": "sharp increase",
                    "text": "可替换为 dramatic surge 提升词汇多样性",
                    "tags": ["同义替换"],
                    "box_2d": [360, 200, 415, 450],
                    # 故意不返回 cloze_box_2d，验证自动从 anchor 收紧派生紧凑 cloze_box
                },
            ],
        }
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(
            output_text=json.dumps(payload, ensure_ascii=False)
        )
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            gem = GeminiAnnotator(api_key="dummy-v18-key")
            gem_items = gem.generate(analysis, image_bytes=big_bytes, subject="english")

            mock_genai.Client.assert_called_once_with(
                api_key="dummy-v18-key",
                http_options={"timeout": 35_000},
            )
            sent_b64 = fake_client.interactions.create.call_args.kwargs["input"][1]["data"]
            with Image.open(io.BytesIO(base64.b64decode(sent_b64))) as sent_img:
                self.assertLessEqual(max(sent_img.size), 1440, "发图长边应压缩至 <= 1440px")

        self.assertEqual(len(gem_items), 2)
        self.assertEqual(gem_items[0].quote, "what was similar")
        self.assertIn("what was similar", gem_items[0].line_text)
        self.assertEqual(gem_items[0].cloze_hint, "可替换表达")
        self.assertIsNotNone(gem_items[0].cloze_box)
        assert gem_items[0].cloze_box is not None
        self.assertLessEqual(gem_items[0].cloze_box.w, 0.25)

        # 第 2 条虽未提供 cloze_box_2d，也应自动派生紧凑词级 cloze_box
        self.assertEqual(gem_items[1].quote, "sharp increase")
        self.assertIsNotNone(gem_items[1].cloze_box)
        assert gem_items[1].cloze_box is not None
        self.assertLessEqual(gem_items[1].cloze_box.w, 0.25)

    def test_v1_8_1_line_text_calibration_fixes_left_drift(self) -> None:
        """对抗实测：黑底白字长英文句故意传入偏左到 dishwasher 的锚点，校准后稳稳包住 also go up。"""
        sentence = "The percentage of microwave and dishwasher also go up, but microwave increase"
        width, height = 1400, 420
        img = Image.new("RGB", (width, height), (20, 22, 26))
        draw = ImageDraw.Draw(img)

        # 用统一等比像素条在 x=[0.06, 0.94]、y=[0.42, 0.49] 模拟一整行高对比白字投影
        x0_px, x1_px = int(width * 0.06), int(width * 0.94)
        y0_px, y1_px = int(height * 0.42), int(height * 0.49)
        for x in range(x0_px, x1_px, 10):
            draw.rectangle([(x, y0_px), (x + 6, y1_px)], fill=(238, 240, 245))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        img_bytes = buf.getvalue()
        analysis = analyze_note_image(img_bytes)

        # 故意构造明显偏左的原始锚点（落在 dishwasher 区间 x≈0.34~0.44），目标是右侧的 also go up
        drifted_anchor = Rect(0.34, 0.415, 0.10, 0.08)
        cal_anchor, cal_cloze = calibrate_anchor_by_line_text(
            drifted_anchor,
            sentence,
            "also go up",
            analysis,
            image_bytes=img_bytes,
            cloze_quote="go up",
        )
        # 校准后红圈应明显向右纠偏并稳稳包住 also go up 真实区间（x≈0.55~0.67，含宁宽余量），绝不停留在偏左的 dishwasher
        self.assertGreater(cal_anchor.cx, drifted_anchor.cx + 0.15, f"校准未纠偏右移: {cal_anchor}")
        self.assertGreaterEqual(cal_anchor.x, 0.50, f"校准左缘仍偏左到 dishwasher: {cal_anchor}")
        self.assertLessEqual(cal_anchor.x, 0.56, f"校准左缘漏掉 also 开头: {cal_anchor}")
        self.assertGreaterEqual(cal_anchor.x2, 0.66, f"校准右缘漏掉 up 结尾: {cal_anchor}")
        self.assertLessEqual(cal_anchor.x2, 0.72, f"校准右缘异常越界: {cal_anchor}")
        self.assertIsNotNone(cal_cloze)
        assert cal_cloze is not None
        self.assertGreaterEqual(cal_cloze.x, cal_anchor.x - 0.01)
        self.assertLessEqual(cal_cloze.x2, cal_anchor.x2 + 0.01)

    def test_v1_8_api_version_health_and_relayout_outside_contract(self) -> None:
        """校验 app.version == 1.8.1、/api/health 零密钥泄露与 /api/notes/relayout 图外透传。"""
        self.assertEqual(app.version, "1.8.1")
        mock_cfg = {
            "configured_mode": "mock",
            "gemini_api_key": "NEVER-LEAK-V18-GEMINI",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_deep_model": "gemini-3.8-flash",
            "openai_api_key": "NEVER-LEAK-V18-OPENAI",
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "openai_configured": False,
            "effective_mode": "mock",
        }
        with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
            health = health_check()
        self.assertEqual(health["version"], "1.8.1")
        self.assertNotIn("NEVER-LEAK-V18", json.dumps(health, ensure_ascii=False))

        # 校验 RelayoutRequest 接受图外坐标、默认 prefer_margin_outside=True 及透传生效
        req_default = RelayoutRequest(
            image_id="missing_cache_fallback",
            annotations=[
                AnnotationSchema(
                    id="out-1",
                    category="supplement",
                    color="#1D4ED8",
                    text="图外右侧测试批注",
                    anchor=RectSchema(x=0.18, y=0.25, w=0.20, h=0.04),
                    box=RectSchema(x=1.045, y=0.24, w=0.33, h=0.06),
                    source="gemini",
                    quote="test phrase",
                    cloze_box=RectSchema(x=0.18, y=0.25, w=0.08, h=0.03),
                    cloze_hint="核心词组",
                )
            ],
        )
        self.assertTrue(req_default.prefer_margin_outside)
        res_outside = relayout_notes(req_default)
        self.assertGreaterEqual(res_outside["annotations"][0]["box"]["x"], 1.0)
        self.assertEqual(res_outside["annotations"][0]["quote"], "test phrase")
        self.assertEqual(res_outside["annotations"][0]["cloze_hint"], "核心词组")

        req_inside = RelayoutRequest(
            image_id="missing_cache_fallback",
            annotations=req_default.annotations,
            prefer_margin_outside=False,
        )
        res_inside = relayout_notes(req_inside)
        in_box = res_inside["annotations"][0]["box"]
        self.assertLessEqual(in_box["x"] + in_box["w"], 1.0 + 1e-4)

    def test_frontend_v1_8_contracts_and_mobile_evolution(self) -> None:
        """校验前端 V1.8.0 全部新增 DOM ID、双图分屏、真全屏、L 角标、扩边导出、分类标签与手机页进化。"""
        html_text = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        css_text = (FRONTEND_DIR / "css" / "style.css").read_text(encoding="utf-8")
        state_text = (FRONTEND_DIR / "js" / "state.js").read_text(encoding="utf-8")
        renderer_text = (FRONTEND_DIR / "js" / "renderer.js").read_text(encoding="utf-8")
        exporter_text = (FRONTEND_DIR / "js" / "exporter.js").read_text(encoding="utf-8")
        app_text = (FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
        mobile_text = (FRONTEND_DIR / "mobile.html").read_text(encoding="utf-8")

        self.assertIn("V1.8.1", html_text)
        # V1.8.1 前端精修契约：点选单箭头、画笔旁显眼中文撤回重做、裁剪旋转可撤销、垂直手风琴标签无横向滚动
        self.assertRegex(state_text, r'arrowMode:\s*"selected"')
        self.assertIn("normalizeArrowMode", state_text)
        self.assertIn("history-image", state_text)
        self.assertIn("preserveHistory", state_text)
        self.assertIn("_pruneSelection()", state_text)
        self.assertIn("_shouldShowArrowForAnnotation", renderer_text)
        self.assertIn("primarySelectedId", renderer_text)
        self.assertIn("引导线: 点选", app_text)
        self.assertIn("pageFileByImageUrl", app_text)
        self.assertIn("tag-accordion-item", app_text)
        self.assertIn("↶ 撤回", html_text)
        self.assertIn("↷ 重做", html_text)
        self.assertIn(".tag-accordion-item", css_text)
        self.assertRegex(css_text, r"\.tag-accordion-item\s*\{[^}]*flex-shrink:\s*0")
        self.assertIn("overflow-x: hidden;", css_text)
        # 确认撤回/重做已移动到画笔工具组附近（出现在 draw-toolbar 之后或紧邻）
        self.assertLess(html_text.index("draw-toolbar"), html_text.index('id="btn-undo"'))
        html_ids = set(re.findall(r'\bid="([^"]+)"', html_text))
        for dom_id in (
            "split-original-pane",
            "split-original-scroll",
            "split-original-canvas",
            "split-original-img",
            "tag-filter-wrap",
            "btn-toggle-tags",
            "compare-banner",
        ):
            self.assertIn(dom_id, html_ids, f"index.html 缺少 V1.8.0 DOM ID: #{dom_id}")

        # 确认已精简顶栏对比按钮与旧卷帘拉杆，且按钮文案改为「↻ 旋转」
        self.assertNotIn("btn-compare-original", html_ids)
        self.assertNotIn("split-compare-bar", html_ids)
        self.assertNotIn("split-compare-handle", html_ids)
        self.assertIn("↻ 旋转", html_text)

        # 图外引导线三态与自动扩边导出
        self.assertIn("arrowMode", state_text)
        self.assertIn("cycleArrowMode", state_text)
        self.assertIn("isAnnotationOutsideImage", state_text)
        self.assertIn("getAllNotebookTagsByCategory", state_text)
        self.assertIn("computeExpandedExportBounds", exporter_text)
        self.assertIn("#FAF6EE", exporter_text)

        # 右下角 L 型角标 + 词级挖空 + 双图并排分屏 + 真全屏 + Esc 放行按钮焦点 + V 键轻按切换
        self.assertIn("box-corner-handle", renderer_text)
        self.assertIn("ann.cloze_box", renderer_text)
        self.assertIn("is-split-side-by-side", app_text)
        self.assertIn("requestFullscreen", app_text)
        self.assertIn("fullscreenchange", app_text)
        self.assertIn('activeEl.tagName === "BUTTON"', app_text)
        self.assertIn("store.toggleCompareOriginal()", app_text)
        self.assertIn("justify-content: flex-start", css_text)

        # 手机端大片可点击区与脉冲动效且零外链
        mobile_ids = set(re.findall(r'\bid="([^"]+)"', mobile_text))
        for dom_id in ("mobile-drop-area", "btn-mobile-rotate", "mobile-history-list", "upload-progress-track"):
            self.assertIn(dom_id, mobile_ids, f"mobile.html 缺少 V1.8.0 DOM ID: #{dom_id}")
        urls = [
            u
            for u in re.findall(r"https?://[^\s\"'<>)]+", mobile_text)
            if not u.startswith("http://www.w3.org/2000/svg")
        ]
        self.assertEqual(urls, [], f"mobile.html 严禁外部链接: {urls}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
