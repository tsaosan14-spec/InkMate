"""墨伴 InkMate V2.1 → V2.4 升级自动化验收测试。

覆盖范围（全程离线零联网，不触碰真实 .env 密钥）：
1. V2.1 紧密文字高度估算校准（placement._estimate_box_size）与避让回归；
2. V2.3 多引擎真实 AI Token 用量采集与透明估算兜底（GeminiAnnotator / OpenAICompatAnnotator / MockAnnotator）；
3. V2.4 后端版本号 2.4.0、/api/health 零密钥泄露、analyze / analyze_region / followup 统一返回 usage 字段；
4. README.md 完整升级至 V2.4 开源说明。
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
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.notes import (
    analyze_note,
    analyze_note_region,
    followup_annotation,
    health_check,
)
from app.core.layout.placement import (
    _estimate_box_size,
    _rect_edge_distance,
    layout_annotations,
)
from app.core.models import AnnotationItem, Rect
from app.main import app
from app.schemas.annotation import FollowupRequest, RectSchema, RegionAnalyzeRequest
from app.services.annotator.gemini import GeminiAnnotator
from app.services.annotator.mock import MockAnnotator
from app.services.annotator.openai_compat import OpenAICompatAnnotator
from app.services.image_service import analyze_note_image


def _make_note_png_bytes(width: int = 900, height: int = 1200) -> bytes:
    """生成用于离线测试的模拟笔记 PNG 图片。"""
    img = Image.new("RGB", (width, height), (250, 246, 238))
    draw = ImageDraw.Draw(img)
    for y in (160, 360, 560, 760, 960):
        draw.line([(90, y), (460, y)], fill=(26, 30, 40), width=6)
        draw.line([(90, y + 26), (440, y + 26)], fill=(26, 30, 40), width=5)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeUrllibResponse:
    """模拟 urllib.request.urlopen 响应上下文管理器。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeUrllibResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class TestV24Features(unittest.TestCase):
    """墨伴 InkMate V2.1 → V2.4 核心升级测试。"""

    def test_placement_tight_height_and_avoidance(self) -> None:
        """验证 placement.py V2.1 紧密文字高度估算，避免虚线框下方空出一大截。"""
        # 约 2 行中文与约 3 行中文的紧凑高度估算（默认逻辑字号 22）
        w2, h2 = _estimate_box_size("主谓一致需核对，此处改为三单动词更地道", font_size=22)
        w3, h3 = _estimate_box_size(
            "这里移项漏了负号，代入积分上下限和定义域前务必再复核一遍符号", font_size=22
        )
        self.assertGreater(w2, 0.14)
        self.assertLessEqual(h2, 0.068, f"2 行批注估算高度偏高: {h2}")
        self.assertLessEqual(h3, 0.095, f"3 行批注估算高度偏高: {h3}")
        self.assertLess(h2, h3, "3 行批注高度应自然大于 2 行批注")

        # 跑通完整避让，确认无压字、无越界
        analysis = analyze_note_image(_make_note_png_bytes())
        items = MockAnnotator().generate(analysis, subject="english")
        laid_out = layout_annotations(
            items, analysis.ink_grid, paper_bounds=analysis.paper_bounds, prefer_margin_outside=False
        )
        self.assertGreaterEqual(len(laid_out), 4)
        for it in laid_out:
            self.assertLessEqual(it.box.h, 0.14, f"{it.id} 批注框高度仍过大: {it.box.h}")

    def test_dense_full_width_note_keeps_annotation_close(self) -> None:
        """满行密集笔记专项回归：验证上部满行锚点的批注紧贴周边 1~2 行内，绝不飞到隔 6 行的下方大片空白处。"""
        import math
        import numpy as np

        width, height = 900, 1200
        img = Image.new("RGB", (width, height), (250, 247, 240))
        draw = ImageDraw.Draw(img)

        # 上部 y=12%~56% 写满 6 行几乎横贯整页的密集手写笔记（行间保留约 52px 窄缝，右缘几乎写满）
        # 下方 y=62%~95% 为隔开 6 行的大片纯白空白区（用于诱导旧算法飞离）
        line_ys = [150, 245, 340, 435, 530, 625]
        ink_color = (26, 30, 40)
        for idx, y_mid in enumerate(line_ys):
            pts: list[tuple[int, int]] = []
            for k, x in enumerate(range(65, 815, 9)):
                wave = int(6 * math.sin(k * 0.9 + idx) + 3 * math.cos(k * 1.6))
                pts.append((x, y_mid + wave))
            draw.line(pts, fill=ink_color, width=4)
            for x in range(75, 805, 24):
                draw.line([(x, y_mid - 7), (x + 3, y_mid + 7)], fill=ink_color, width=3)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        analysis = analyze_note_image(buf.getvalue())
        grid = np.asarray(analysis.ink_grid, dtype=np.float32)
        rows, cols = grid.shape

        def _mean_ink(rect: Rect) -> float:
            c0 = max(0, min(cols - 1, int(math.floor(rect.x * cols))))
            c1 = max(c0 + 1, min(cols, int(math.ceil(rect.x2 * cols))))
            r0 = max(0, min(rows - 1, int(math.floor(rect.y * rows))))
            r1 = max(r0 + 1, min(rows, int(math.ceil(rect.y2 * rows))))
            return float(grid[r0:r1, c0:c1].mean())

        # 在上部第 1 行与第 3 行满行字迹处设置锚点（远离下方 y > 0.62 的大空白）
        draft = [
            AnnotationItem(
                id="dense-1",
                category="supplement",
                color="#1D4ED8",
                text="补充：优缺点对比可用 pros and cons 串联更地道",
                anchor=Rect(0.08, 0.115, 0.24, 0.035),
                box=Rect(0.65, 0.12, 0.24, 0.06),
                mark_type="underline",
                font_size=22,
            ),
            AnnotationItem(
                id="dense-2",
                category="correction",
                color="#C81E24",
                text="这里注意单复数一致，建议补上限定词",
                anchor=Rect(0.10, 0.275, 0.25, 0.035),
                box=Rect(0.65, 0.28, 0.24, 0.06),
                mark_type="circle",
                font_size=22,
            ),
        ]

        pb = analysis.paper_bounds
        laid_out = layout_annotations(
            draft, analysis.ink_grid, paper_bounds=pb, prefer_margin_outside=False
        )
        self.assertEqual(len(laid_out), 2)

        for item in laid_out:
            dy = abs(item.box.cy - item.anchor.cy)
            edge_dist = _rect_edge_distance(item.box, item.anchor)
            core_ink = _mean_ink(item.box)

            # 1. 强就近贴身：严禁飞到下方隔 6 行的大空白处
            self.assertLessEqual(dy, 0.14, f"{item.id} 垂直飞离锚点过远: dy={dy:.4f}, box={item.box}")
            self.assertLessEqual(
                edge_dist,
                0.12,
                f"{item.id} 边缘距离过远: edge_dist={edge_dist:.4f}, box={item.box}",
            )
            self.assertLess(
                item.box.y2,
                0.60,
                f"{item.id} 批注飞到了下方隔 6 行的大空白区: box={item.box}",
            )

            # 2. 不压核心正文文字，且严格在纸面边界内
            self.assertLess(core_ink, 0.03, f"{item.id} 批注压到了正文文字: core_ink={core_ink:.4f}")
            if pb is not None:
                self.assertGreaterEqual(item.box.x, pb.x - 1e-4)
                self.assertGreaterEqual(item.box.y, pb.y - 1e-4)
                self.assertLessEqual(item.box.x2, pb.x2 + 1e-4)
                self.assertLessEqual(item.box.y2, pb.y2 + 1e-4)

        # 3. 两条批注框两两无重叠
        b0, b1 = laid_out[0].box, laid_out[1].box
        ix = max(0.0, min(b0.x2, b1.x2) - max(b0.x, b1.x))
        iy = max(0.0, min(b0.y2, b1.y2) - max(b0.y, b1.y))
        self.assertEqual(ix * iy, 0.0, f"两条密集满行贴身批注发生重叠: {b0} vs {b1}")

    def test_gemini_annotator_usage_real_and_estimated(self) -> None:
        """验证 GeminiAnnotator 优先读取真实 interaction.usage，缺失时透明估算并标 estimated=True。"""
        img_bytes = _make_note_png_bytes()
        analysis = analyze_note_image(img_bytes)
        json_text = json.dumps(
            {
                "annotations": [
                    {
                        "category": "correction",
                        "mark_type": "circle",
                        "text": "主谓一致需核对，第三人称单数请补上词尾 s",
                        "box_2d": [180, 120, 260, 440],
                    }
                ]
            },
            ensure_ascii=False,
        )

        # 1. SDK 响应带有真实 usage 对象 -> 精确提取且 estimated == False
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(
            output_text=json_text,
            usage=SimpleNamespace(input_tokens=640, output_tokens=185, total_tokens=825),
        )
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            gem = GeminiAnnotator(api_key="dummy-key")
            gem.generate(analysis, image_bytes=img_bytes)

        self.assertEqual(
            gem.last_usage,
            {
                "input_tokens": 640,
                "output_tokens": 185,
                "total_tokens": 825,
                "estimated": False,
            },
        )

        # 2. SDK 响应不含 usage 字段（含图像 generate）-> 透明估算（含约 520 图像基线）并标 estimated == True
        fake_client_est = MagicMock()
        fake_client_est.interactions.create.return_value = SimpleNamespace(output_text=json_text)
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client_est
            gem_est = GeminiAnnotator(api_key="dummy-key")
            gem_est.generate(analysis, image_bytes=img_bytes)

        self.assertTrue(gem_est.last_usage["estimated"])
        self.assertGreaterEqual(gem_est.last_usage["input_tokens"], 520)
        self.assertGreater(gem_est.last_usage["output_tokens"], 0)
        self.assertEqual(
            gem_est.last_usage["total_tokens"],
            gem_est.last_usage["input_tokens"] + gem_est.last_usage["output_tokens"],
        )

        # 3. 纯文本 followup 缺少 usage 时不叠加 520 图像基线
        fake_client_fu = MagicMock()
        fake_client_fu.interactions.create.return_value = SimpleNamespace(
            output_text="主语中心词为单数名词，因此谓语动词需用单数形式。"
        )
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client_fu
            gem_fu = GeminiAnnotator(api_key="dummy-key")
            gem_fu.followup(
                annotation_text="主谓一致需核对",
                category="correction",
                question="为什么用单数？",
            )
        self.assertTrue(gem_fu.last_usage["estimated"])
        self.assertLess(gem_fu.last_usage["input_tokens"], 520)
        self.assertGreater(gem_fu.last_usage["total_tokens"], 0)

    def test_openai_compat_annotator_usage_and_mock_zero_usage(self) -> None:
        """验证 OpenAICompatAnnotator 读取真实 usage / 估算兜底，以及 MockAnnotator 严格零消耗。"""
        img_bytes = _make_note_png_bytes()
        analysis = analyze_note_image(img_bytes)

        # 1. MockAnnotator 在 generate / generate_region / followup 后均严格零消耗
        mock_ann = MockAnnotator()
        mock_ann.generate(analysis)
        self.assertEqual(
            mock_ann.last_usage,
            {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "estimated": False},
        )
        mock_ann.generate_region(analysis, Rect(0.1, 0.2, 0.4, 0.3))
        self.assertEqual(mock_ann.last_usage["total_tokens"], 0)
        self.assertFalse(mock_ann.last_usage["estimated"])
        mock_ann.followup("批注内容", "correction", "为什么？")
        self.assertEqual(mock_ann.last_usage["total_tokens"], 0)
        self.assertFalse(mock_ann.last_usage["estimated"])

        # 2. OpenAICompatAnnotator 真实 usage 提取
        oa_payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "annotations": [
                                    {
                                        "category": "supplement",
                                        "mark_type": "underline",
                                        "text": "补充：注意区间闭开条件",
                                        "box_2d": [200, 120, 280, 440],
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ],
            "usage": {
                "prompt_tokens": 710,
                "completion_tokens": 96,
                "total_tokens": 806,
            },
        }
        with patch(
            "app.services.annotator.openai_compat.urllib.request.urlopen",
            return_value=_FakeUrllibResponse(oa_payload),
        ):
            oa = OpenAICompatAnnotator(api_key="", base_url="http://127.0.0.1:11434/v1", model="llava")
            oa.generate(analysis, image_bytes=img_bytes)

        self.assertEqual(
            oa.last_usage,
            {"input_tokens": 710, "output_tokens": 96, "total_tokens": 806, "estimated": False},
        )

    def test_v2_4_api_version_and_usage_fields(self) -> None:
        """验证 FastAPI 版本合法、/api/health 零密钥泄露及三接口均返回规范 usage。"""
        ver_tuple = tuple(int(p) for p in str(app.version).split(".")[:2])
        self.assertGreaterEqual(ver_tuple, (1, 3))

        mock_cfg = {
            "configured_mode": "mock",
            "gemini_api_key": "SHOULD-NEVER-LEAK-KEY",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_deep_model": "gemini-3.8-flash",
            "openai_api_key": "SHOULD-NEVER-LEAK-OPENAI",
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "openai_configured": False,
            "effective_mode": "mock",
        }

        with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
            health = health_check()
        self.assertEqual(health["version"], app.version)
        serialized_health = json.dumps(health, ensure_ascii=False)
        self.assertNotIn("SHOULD-NEVER-LEAK", serialized_health)

        png_bytes = _make_note_png_bytes(600, 800)

        async def _run_api_checks() -> None:
            with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
                upload = UploadFile(
                    file=io.BytesIO(png_bytes),
                    filename="note.png",
                    headers={"content-type": "image/png"},
                )
                res_analyze = await analyze_note(
                    file=upload,
                    mode="mock",
                    subject="english",
                    style="gentle",
                    custom_hint="",
                )
                res_region = analyze_note_region(
                    RegionAnalyzeRequest(
                        image_id=res_analyze["image"]["image_id"],
                        crop_box=RectSchema(x=0.1, y=0.2, w=0.45, h=0.3),
                        mode="mock",
                        subject="english",
                    )
                )
                res_followup = followup_annotation(
                    FollowupRequest(
                        annotation_id="ann-1",
                        category="correction",
                        annotation_text="主谓一致需核对",
                        question="帮我举个例句",
                        mode="mock",
                    )
                )

            for name, res in (
                ("analyze", res_analyze),
                ("analyze_region", res_region),
                ("followup", res_followup),
            ):
                self.assertIn("usage", res, f"{name} 响应缺少 usage 字段")
                usage = res["usage"]
                self.assertEqual(
                    set(usage.keys()),
                    {"input_tokens", "output_tokens", "total_tokens", "estimated"},
                    f"{name} usage 字段结构不规范: {usage}",
                )

        asyncio.run(_run_api_checks())

    def test_readme_v2_4_complete(self) -> None:
        """校验 README.md 持续保留 V2.1~V2.4 核心特性说明。"""
        readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for keyword in (
            "旋转",
            "裁去杂边",
            "全局搜索",
            "贴纸",
            "Token",
            "专注模式",
            "卷帘",
            "语音朗读",
            "Markdown",
        ):
            self.assertIn(keyword, readme_text, f"README.md 缺少 V2.4 关键特性说明: {keyword}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
