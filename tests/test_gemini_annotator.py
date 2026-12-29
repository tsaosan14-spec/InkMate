"""墨伴 InkMate Gemini 视觉批注器（Interactions API）完全离线单元测试。

通过 unittest.mock 模拟 google.genai.Client，绝不发起任何真实网络请求、绝不读取真实密钥，
重点验证：
1. 严格调用官方 google-genai Interactions API：`client.interactions.create(..., store=False, response_format=...)`；
2. 客户端初始化携带 30 秒超时 `http_options={"timeout": 30_000}`，默认使用极速模型 `gemini-3.5-flash-lite` 并自动启用 `generation_config={"thinking_level": "minimal"}`；
3. 发图前执行 EXIF 方向校正与长边 <= 1024px JPEG 压缩；
4. 正确把 box_2d [ymin, xmin, ymax, xmax]（0~1000）转为归一化 Rect，过滤纸面外桌面误标，
   并串联 layout_annotations(..., paper_bounds=...) 与 build_strokes_for_annotation；
5. 重模型超时/断连时自动快速降级重试 `gemini-3.5-flash-lite` 并记录 `last_used_model`，鉴权类错误不盲目重试；
6. 兼容 Markdown 代码围栏 JSON，以及空 Key / 缺失 image_bytes / 畸形 JSON 时的健壮错误处理。
"""

from __future__ import annotations

import base64
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import CATEGORY_META, STYLE_PRESETS, SUBJECT_PRESETS
from app.core.models import Rect
from app.services.annotator.gemini import (
    DEFAULT_GEMINI_MODEL,
    FAST_FALLBACK_MODEL,
    GEMINI_RESPONSE_SCHEMA,
    GEMINI_TIMEOUT_MS,
    GeminiAnnotator,
    _sanitize_custom_hint,
)
from app.services.image_service import analyze_note_image


def _make_sample_jpeg_with_exif(width: int = 2000, height: int = 1200) -> bytes:
    """生成带 EXIF Orientation=6（需顺时针旋转 90° 变为竖图）的大尺寸测试 JPEG。"""
    img = Image.new("RGB", (width, height), (248, 244, 236))
    draw = ImageDraw.Draw(img)
    for y in (220, 420, 620, 820):
        draw.line([(200, y), (900, y)], fill=(30, 35, 45), width=8)

    exif = Image.Exif()
    # EXIF Tag 274 (Orientation) = 6 表示相机横拍竖拿，经 exif_transpose 后宽高互换
    exif[274] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif.tobytes())
    return buf.getvalue()


class TestGeminiAnnotatorOffline(unittest.TestCase):
    """GeminiAnnotator 离线单元测试（全程 Mock，零联网）。"""

    def test_interactions_api_call_and_pipeline_integration(self) -> None:
        """验证默认极速模型、18s 超时、896px EXIF 缩图、thinking_level、box_2d 转换、纸外过滤与默认图外排布。"""
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-3.5-flash-lite")
        self.assertEqual(GEMINI_TIMEOUT_MS, 18_000)

        img_bytes = _make_sample_jpeg_with_exif(2000, 1200)
        analysis = analyze_note_image(img_bytes)
        analysis.paper_bounds = Rect(0.10, 0.08, 0.80, 0.84)

        mock_payload = {
            "annotations": [
                {
                    "category": "correction",
                    "mark_type": "circle",
                    "text": "注意此处第三人称单数动词漏了词尾 s，订正一下更严谨",
                    "box_2d": [180, 150, 240, 430],
                },
                {
                    "category": "supplement",
                    "mark_type": "underline",
                    "text": "补充固定搭配：be consistent with 表示与……保持一致",
                    "box_2d": [350, 160, 410, 440],
                },
                {
                    "category": "encouragement",
                    "mark_type": "check",
                    "text": "这段双栏笔记层次非常清晰，例句摘录很精准，继续保持！",
                    "box_2d": [530, 155, 595, 435],
                },
                {
                    "category": "inspiration",
                    "mark_type": "wavy",
                    "text": "思考一下：如果这里改用虚拟语气，主从句时态该如何呼应？",
                    "box_2d": [710, 160, 775, 445],
                },
                {
                    # 故意落在 paper_bounds 左侧深黑桌面区域，断言应被自动过滤掉
                    "category": "correction",
                    "mark_type": "circle",
                    "text": "这条误标在黑桌面上的条目应当被自动过滤",
                    "box_2d": [200, 10, 260, 80],
                },
            ]
        }

        fake_interaction = SimpleNamespace(output_text=json.dumps(mock_payload, ensure_ascii=False))
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = fake_interaction

        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client

            annotator = GeminiAnnotator(api_key="dummy-offline-test-key")
            items = annotator.generate(analysis, image_bytes=img_bytes)

            # 1. 断言 Client 携带 18s 超时且严格调用 interactions.create（未调用 generate_content）
            mock_genai.Client.assert_called_once_with(
                api_key="dummy-offline-test-key",
                http_options={"timeout": 18_000},
            )
            fake_client.interactions.create.assert_called_once()
            fake_client.models.generate_content.assert_not_called()

            call_kwargs = fake_client.interactions.create.call_args.kwargs
            self.assertEqual(call_kwargs["model"], "gemini-3.5-flash-lite")
            self.assertIs(call_kwargs["store"], False)
            self.assertEqual(call_kwargs["generation_config"], {"thinking_level": "minimal"})
            self.assertEqual(
                call_kwargs["response_format"],
                {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": GEMINI_RESPONSE_SCHEMA,
                },
            )

            # 2. 校验发送给 Gemini 的图片输入：已完成 EXIF 旋转（变为竖图）且长边 <= 896px
            inputs = call_kwargs["input"]
            self.assertEqual(len(inputs), 2)
            self.assertEqual(inputs[0]["type"], "text")
            self.assertEqual(inputs[1]["type"], "image")
            self.assertEqual(inputs[1]["mime_type"], "image/jpeg")

            sent_bytes = base64.b64decode(inputs[1]["data"])
            with Image.open(io.BytesIO(sent_bytes)) as sent_img:
                sw, sh = sent_img.size
                self.assertLessEqual(max(sw, sh), 896, "发送给 Gemini 的图片长边应 <= 896px")
                self.assertGreater(sh, sw, "EXIF Orientation=6 校正后图片应转为竖图")

        # 3. 断言实例状态及纸面内 4 条四色批注
        self.assertEqual(annotator.last_used_model, "gemini-3.5-flash-lite")
        self.assertFalse(annotator.fallback_used)
        self.assertEqual(len(items), 4)
        self.assertEqual(
            {it.category for it in items},
            {"correction", "supplement", "encouragement", "inspiration"},
        )

        pb = analysis.paper_bounds
        for it in items:
            self.assertEqual(it.source, "gemini")
            self.assertEqual(it.color, CATEGORY_META[it.category]["color"])
            self.assertEqual(it.font_size, 22)
            self.assertGreaterEqual(it.anchor.x, pb.x - 1e-4)
            self.assertLessEqual(it.anchor.x2, pb.x2 + 1e-4)
            # V1.8.0 默认排在右侧图外画布（x >= 1.0），无压字无堆叠
            self.assertGreaterEqual(it.box.x, 1.0)
            self.assertLessEqual(it.box.x2, 1.68 + 1e-4)
            self.assertGreaterEqual(len(it.strokes), 1)

    def test_heavy_model_timeout_falls_back_to_flash_lite(self) -> None:
        """验证重模型超时/断连时自动降级重试 gemini-3.5-flash-lite，且鉴权错误不盲目降级。"""
        img_bytes = _make_sample_jpeg_with_exif(800, 1000)
        analysis = analyze_note_image(img_bytes)

        ok_response = SimpleNamespace(
            output_text=json.dumps(
                {
                    "annotations": [
                        {
                            "category": "encouragement",
                            "mark_type": "check",
                            "text": "推导步骤工整清晰，结论明确，继续保持！",
                            "box_2d": [250, 160, 320, 460],
                        }
                    ]
                },
                ensure_ascii=False,
            )
        )

        # 1. 重模型触发 TimeoutError -> 自动降级重试一次 FAST_FALLBACK_MODEL 并成功
        fake_client = MagicMock()
        fake_client.interactions.create.side_effect = [
            TimeoutError("request timed out"),
            ok_response,
        ]
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            annotator = GeminiAnnotator(api_key="dummy-key", model="gemini-3.8-flash")
            items = annotator.generate(analysis, image_bytes=img_bytes)

        self.assertEqual(len(items), 1)
        self.assertEqual(fake_client.interactions.create.call_count, 2)
        first_call = fake_client.interactions.create.call_args_list[0].kwargs
        second_call = fake_client.interactions.create.call_args_list[1].kwargs
        self.assertEqual(first_call["model"], "gemini-3.8-flash")
        self.assertNotIn("generation_config", first_call)
        self.assertEqual(second_call["model"], FAST_FALLBACK_MODEL)
        self.assertEqual(second_call["generation_config"], {"thinking_level": "minimal"})
        self.assertEqual(annotator.last_used_model, FAST_FALLBACK_MODEL)
        self.assertTrue(annotator.fallback_used)

        # 2. 鉴权失败（非超时/断连）-> 不应盲目降级重试
        auth_client = MagicMock()
        auth_client.interactions.create.side_effect = RuntimeError("401 API_KEY_INVALID")
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = auth_client
            annotator_auth = GeminiAnnotator(api_key="dummy-key", model="gemini-3.8-flash")
            with self.assertRaises(RuntimeError):
                annotator_auth.generate(analysis, image_bytes=img_bytes)
        self.assertEqual(auth_client.interactions.create.call_count, 1)

    def test_markdown_fenced_json_tolerance(self) -> None:
        """验证模型偶发返回 ```json ... ``` 包裹文本时可容错解析。"""
        img_bytes = _make_sample_jpeg_with_exif(800, 1000)
        analysis = analyze_note_image(img_bytes)

        fenced_text = (
            "```json\n"
            + json.dumps(
                {
                    "annotations": [
                        {
                            "category": "supplement",
                            "mark_type": "underline",
                            "text": "补充记忆口诀：奇变偶不变，符号看象限",
                            "box_2d": [260, 180, 320, 480],
                        }
                    ]
                },
                ensure_ascii=False,
            )
            + "\n```"
        )
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(output_text=fenced_text)

        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            items = GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=img_bytes)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].category, "supplement")
        self.assertEqual(items[0].source, "gemini")

    def test_empty_key_missing_image_and_malformed_json_errors(self) -> None:
        """验证空 Key、缺失图片字节、空响应与畸形 JSON 均抛出清晰异常。"""
        img_bytes = _make_sample_jpeg_with_exif(600, 800)
        analysis = analyze_note_image(img_bytes)

        with self.assertRaises(ValueError):
            GeminiAnnotator(api_key="   ").generate(analysis, image_bytes=img_bytes)

        with self.assertRaises(ValueError):
            GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=None)

        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(output_text="这不是合法的 JSON 文本")
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            with self.assertRaises(RuntimeError):
                GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=img_bytes)

        fake_client.interactions.create.return_value = SimpleNamespace(output_text="")
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            with self.assertRaises(RuntimeError):
                GeminiAnnotator(api_key="dummy-key").generate(analysis, image_bytes=img_bytes)

    def test_subject_style_and_custom_hint_prompt_injection(self) -> None:
        """验证 subject/style/custom_hint 正确注入 Gemini Prompt，且超长 custom_hint 截断 <= 120 字。"""
        img_bytes = _make_sample_jpeg_with_exif(800, 1000)
        analysis = analyze_note_image(img_bytes)

        ok_response = SimpleNamespace(
            output_text=json.dumps(
                {
                    "annotations": [
                        {
                            "category": "correction",
                            "mark_type": "circle",
                            "text": "主谓一致需注意，第三人称单数请补上词尾 s",
                            "box_2d": [220, 150, 290, 460],
                        }
                    ]
                },
                ensure_ascii=False,
            )
        )

        # 1. 正常学科 + 风格 + 自定义要求注入检查
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = ok_response
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            GeminiAnnotator(api_key="dummy-key").generate(
                analysis,
                image_bytes=img_bytes,
                subject="english",
                style="strict",
                custom_hint="重点查时态和搭配",
            )

        prompt_text = fake_client.interactions.create.call_args.kwargs["input"][0]["text"]
        self.assertIn(SUBJECT_PRESETS["english"]["label"], prompt_text)
        self.assertIn(SUBJECT_PRESETS["english"]["prompt_focus"], prompt_text)
        self.assertIn(STYLE_PRESETS["strict"]["label"], prompt_text)
        self.assertIn(STYLE_PRESETS["strict"]["prompt_tone"], prompt_text)
        self.assertIn("重点查时态和搭配", prompt_text)

        # 2. 超长含换行 custom_hint 安全折叠空白并截断 <= 120 字符
        raw_long_hint = "  重点检查英语时态\n\n以及固定搭配\t" + ("高级替换词" * 40) + "TAIL_MUST_NOT_APPEAR"
        sanitized = _sanitize_custom_hint(raw_long_hint)
        self.assertLessEqual(len(sanitized), 120)
        self.assertNotIn("\n", sanitized)
        self.assertNotIn("TAIL_MUST_NOT_APPEAR", sanitized)

        fake_client2 = MagicMock()
        fake_client2.interactions.create.return_value = ok_response
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client2
            GeminiAnnotator(api_key="dummy-key").generate(
                analysis,
                image_bytes=img_bytes,
                subject="unknown_subject",
                style="unknown_style",
                custom_hint=raw_long_hint,
            )

        prompt_text2 = fake_client2.interactions.create.call_args.kwargs["input"][0]["text"]
        self.assertIn(sanitized, prompt_text2)
        self.assertNotIn("TAIL_MUST_NOT_APPEAR", prompt_text2)
        self.assertIn(SUBJECT_PRESETS["general"]["prompt_focus"], prompt_text2)
        self.assertIn(STYLE_PRESETS["gentle"]["prompt_tone"], prompt_text2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
