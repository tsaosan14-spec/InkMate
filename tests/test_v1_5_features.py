"""墨伴 InkMate V1.5（Sprint 1）新增核心功能离线自动化测试。

覆盖范围（全程离线零联网，不触碰真实 .env 密钥）：
1. 纯 Python 标准 QR Code 生成器（backend/app/core/qr.py）矩阵维度、Finder 图案、Dark Module 与 SVG 输出
2. MockAnnotator & GeminiAnnotator 局部框选精批（generate_region）：裁剪、局部坐标逆映射与已有框避让
3. MockAnnotator & GeminiAnnotator 单条批注追问（followup）：多轮历史注入与超时降级
4. OpenAICompatAnnotator（Mock urllib.request.urlopen）：整页分析、局部精批、追问及本机 Ollama 免 Key
5. 手机局域网扫码秒传完整状态流转（session -> poll waiting -> upload -> poll ready -> image -> reset waiting）
6. FastAPI 路由 /api/notes/analyze_region 与 /api/notes/followup 契约与异常兜底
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

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageDraw
from starlette.requests import Request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.mobile import (
    _MOBILE_SESSIONS,
    _pick_best_lan_ip,
    fetch_mobile_image,
    get_mobile_session,
    poll_mobile_session,
    upload_mobile_photo,
)
from app.api.notes import analyze_note, analyze_note_region, followup_annotation
from app.core.models import AnnotationItem, Rect, Stroke
from app.core.qr import generate_qr_matrix, generate_qr_svg
from app.schemas.annotation import FollowupRequest, RectSchema, RegionAnalyzeRequest
from app.services.annotator.gemini import FAST_FALLBACK_MODEL, GeminiAnnotator
from app.services.annotator.mock import MockAnnotator
from app.services.annotator.openai_compat import OpenAICompatAnnotator
from app.services.image_service import analyze_note_image


def _make_note_png_bytes(width: int = 900, height: int = 1200) -> bytes:
    """生成模拟手写笔记 PNG 字节。"""
    img = Image.new("RGB", (width, height), (250, 246, 238))
    draw = ImageDraw.Draw(img)
    for y in (180, 360, 560, 760, 960):
        draw.line([(90, y), (450, y)], fill=(28, 32, 42), width=6)
        draw.line([(90, y + 28), (430, y + 28)], fill=(28, 32, 42), width=5)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_fake_request(host: str = "127.0.0.1:18000") -> Request:
    """构造轻量 Starlette Request 对象用于测试 mobile session 路由。"""
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/mobile/session",
        "headers": [(b"host", host.encode("ascii"))],
        "scheme": "http",
        "server": ("127.0.0.1", 18000),
    }
    return Request(scope)


def _rect_overlap_ratio(a: Rect, b: Rect) -> float:
    ix0, iy0 = max(a.x, b.x), max(a.y, b.y)
    ix1, iy1 = min(a.x2, b.x2), min(a.y2, b.y2)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    return inter / max(min(a.w * a.h, b.w * b.h), 1e-9)


class _FakeUrllibResponse:
    """模拟 urllib.request.urlopen 返回的上下文管理器对象。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeUrllibResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class TestV15Features(unittest.TestCase):
    """V1.5 全部新特性离线综合测试。"""

    def test_qr_code_matrix_finders_and_svg(self) -> None:
        """校验纯 Python QR 矩阵尺寸、3 个 7x7 Finder 图案、Dark Module 与 SVG 输出。"""
        url = "http://192.168.1.105:18000/mobile.html?sid=a1b2c3d4"
        matrix = generate_qr_matrix(url)
        size = len(matrix)

        # 标准 QR 尺寸必为 21 + 4*(version - 1)，Version 1~6 对应 21..41
        self.assertIn(size, {21, 25, 29, 33, 37, 41})
        self.assertTrue(all(len(row) == size for row in matrix))

        version = (size - 21) // 4 + 1
        # 校验标准 Dark Module 位于 (4*version + 9, 8)
        self.assertTrue(matrix[4 * version + 9][8])

        # 校验左上、右上、左下三个 7x7 Finder 定位符标准图案
        expected_finder = [
            [1, 1, 1, 1, 1, 1, 1],
            [1, 0, 0, 0, 0, 0, 1],
            [1, 0, 1, 1, 1, 0, 1],
            [1, 0, 1, 1, 1, 0, 1],
            [1, 0, 1, 1, 1, 0, 1],
            [1, 0, 0, 0, 0, 0, 1],
            [1, 1, 1, 1, 1, 1, 1],
        ]
        for origin_r, origin_c in ((0, 0), (0, size - 7), (size - 7, 0)):
            for dr in range(7):
                for dc in range(7):
                    self.assertEqual(
                        int(bool(matrix[origin_r + dr][origin_c + dc])),
                        expected_finder[dr][dc],
                        f"Finder 图案错误 at ({origin_r + dr}, {origin_c + dc})",
                    )

        svg = generate_qr_svg(url, module_size=6, border=4)
        self.assertTrue(svg.startswith("<svg "))
        self.assertTrue(svg.endswith("</svg>"))
        self.assertIn("<path ", svg)
        self.assertIn("viewBox=", svg)

    def test_stroke_taper_backward_compatibility(self) -> None:
        """校验 Stroke.taper 默认 True 且 from_dict 兼容不含 taper 的旧数据。"""
        legacy = Stroke.from_dict({"kind": "circle", "points": [[0.1, 0.2], [0.3, 0.4]]})
        self.assertTrue(legacy.taper)
        serialized = legacy.to_dict()
        self.assertIn("taper", serialized)
        self.assertTrue(serialized["taper"])

        flat = Stroke.from_dict({"kind": "underline", "points": [[0.1, 0.2], [0.3, 0.4]], "taper": False})
        self.assertFalse(flat.taper)

    def test_mock_and_gemini_generate_region_mapping_and_avoidance(self) -> None:
        """测试 Mock 与 Gemini 的局部框选精批：逆映射回整页 [0, 1] 且避让已有批注框。"""
        img_bytes = _make_note_png_bytes()
        analysis = analyze_note_image(img_bytes)
        crop_box = Rect(0.10, 0.25, 0.45, 0.30)

        # 预设已有批注占据右侧上中区域，验证新增批注尽量避让
        existing = [
            AnnotationItem(
                id="ann-existing-1",
                category="supplement",
                color="#1D4ED8",
                text="已有批注占位",
                anchor=Rect(0.15, 0.28, 0.20, 0.05),
                box=Rect(0.62, 0.26, 0.26, 0.12),
            )
        ]

        # 1. MockAnnotator.generate_region
        mock_reg = MockAnnotator().generate_region(
            analysis,
            crop_box,
            image_bytes=img_bytes,
            subject="english",
            style="strict",
            existing_annotations=existing,
        )
        self.assertEqual(len(mock_reg), 2)
        for it in mock_reg:
            self.assertTrue(it.id.startswith("reg_"))
            self.assertGreaterEqual(it.anchor.x, crop_box.x - 0.03)
            self.assertLessEqual(it.anchor.x2, crop_box.x2 + 0.03)
            self.assertGreaterEqual(it.box.x, 0.0)
            self.assertLessEqual(it.box.x2, 1.68 + 1e-4)
            self.assertGreaterEqual(len(it.strokes), 1)
            self.assertTrue(all(s.taper for s in it.strokes))
            self.assertLess(_rect_overlap_ratio(it.box, existing[0].box), 0.15)

        # 2. GeminiAnnotator.generate_region（离线 Mock）
        fake_region_payload = {
            "annotations": [
                {
                    "category": "correction",
                    "mark_type": "circle",
                    "text": "局部精批：此处介词搭配有误，建议改用 consistent with",
                    "box_2d": [150, 120, 380, 620],
                },
                {
                    "category": "inspiration",
                    "mark_type": "wavy",
                    "text": "局部启发：把这句从句改写成分词短语，句子会更凝练",
                    "box_2d": [560, 160, 820, 720],
                },
            ]
        }
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(
            output_text=json.dumps(fake_region_payload, ensure_ascii=False)
        )

        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            gem_reg = GeminiAnnotator(api_key="dummy-key").generate_region(
                analysis,
                crop_box,
                image_bytes=img_bytes,
                subject="english",
                style="exam",
                custom_hint="深挖语法细节",
                existing_annotations=existing,
            )

        self.assertEqual(len(gem_reg), 2)
        for it in gem_reg:
            self.assertTrue(it.id.startswith("reg_"))
            self.assertEqual(it.source, "gemini")
            # 确认局部 box_2d 已精准逆映射回 crop_box 所在整页范围
            self.assertGreaterEqual(it.anchor.cx, crop_box.x - 0.02)
            self.assertLessEqual(it.anchor.cx, crop_box.x2 + 0.02)
            self.assertGreaterEqual(it.anchor.cy, crop_box.y - 0.02)
            self.assertLessEqual(it.anchor.cy, crop_box.y2 + 0.02)
            self.assertLess(_rect_overlap_ratio(it.box, existing[0].box), 0.15)
            self.assertGreaterEqual(len(it.strokes), 1)

    def test_mock_and_gemini_followup(self) -> None:
        """测试 Mock 与 Gemini 单条批注追问（含 6 轮历史截断与超时降级）。"""
        mock_ans = MockAnnotator().followup(
            annotation_text="主谓一致需核对",
            category="correction",
            question="为什么这里不能用复数动词？",
            subject="english",
            style="gentle",
        )
        self.assertGreater(len(mock_ans), 30)
        self.assertIn("主谓一致", mock_ans)

        # 构造超过 6 轮的历史记录，验证只保留最近 6 条且触发重模型超时自动降级
        long_history = [
            {"role": "user" if i % 2 == 0 else "assistant", "text": f"历史轮次_{i}"}
            for i in range(10)
        ]
        fake_client = MagicMock()
        fake_client.interactions.create.side_effect = [
            TimeoutError("timeout"),
            SimpleNamespace(output_text="因为主语中心词是单数名词，修饰语不影响谓语单复数，例如 The quality of these apples is great。"),
        ]
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            gem = GeminiAnnotator(api_key="dummy-key", model="gemini-3.8-flash")
            ans = gem.followup(
                annotation_text="主谓一致需核对",
                category="correction",
                question="请给一个例句讲透",
                subject="english",
                style="gentle",
                history=long_history,
            )

        self.assertIn("主语", ans)
        self.assertEqual(gem.last_used_model, FAST_FALLBACK_MODEL)
        prompt_sent = fake_client.interactions.create.call_args_list[0].kwargs["input"][0]["text"]
        self.assertIn("历史轮次_9", prompt_sent)
        self.assertNotIn("历史轮次_0", prompt_sent)

    def test_openai_compat_annotator_offline(self) -> None:
        """离线 Mock urllib.request.urlopen 验证 OpenAICompatAnnotator 与本机 Ollama 免 Key。"""
        img_bytes = _make_note_png_bytes()
        analysis = analyze_note_image(img_bytes)

        # 1. 远程地址无 Key 应明确抛出 ValueError
        with self.assertRaises(ValueError):
            OpenAICompatAnnotator(
                api_key="",
                base_url="https://api.openai.com/v1",
                model="gpt-4o-mini",
            ).generate(analysis, image_bytes=img_bytes)

        # 2. 本机 Ollama 免 Key 调用 generate + generate_region + followup
        vision_resp = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "annotations": [
                                    {
                                        "category": "correction",
                                        "mark_type": "circle",
                                        "text": "边界条件漏判空数组，先判 len==0 再遍历",
                                        "box_2d": [160, 120, 230, 440],
                                    },
                                    {
                                        "category": "supplement",
                                        "mark_type": "underline",
                                        "text": "补充：二分查找循环不变量需与开闭区间一致",
                                        "box_2d": [420, 130, 490, 450],
                                    },
                                ]
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ]
        }
        followup_resp = {
            "choices": [
                {
                    "message": {
                        "content": "使用左闭右闭区间 [l, r] 时循环条件写 l <= r，收缩边界用 mid±1 即可避免死循环。"
                    }
                }
            ]
        }

        captured_reqs: list[tuple[str, dict]] = []

        def _fake_urlopen(req, timeout=45.0):
            body = json.loads(req.data.decode("utf-8"))
            captured_reqs.append((req.full_url, body))
            if len(captured_reqs) <= 2:
                return _FakeUrllibResponse(vision_resp)
            return _FakeUrllibResponse(followup_resp)

        with patch("app.services.annotator.openai_compat.urllib.request.urlopen", side_effect=_fake_urlopen):
            oa = OpenAICompatAnnotator(
                api_key="",
                base_url="http://127.0.0.1:11434/v1",
                model="llava-local",
            )
            full_items = oa.generate(analysis, image_bytes=img_bytes, subject="cs", style="strict")
            reg_items = oa.generate_region(
                analysis,
                Rect(0.10, 0.20, 0.45, 0.35),
                image_bytes=img_bytes,
                subject="cs",
            )
            ans = oa.followup(
                annotation_text="边界条件漏判",
                category="correction",
                question="为什么用 l <= r？",
                subject="cs",
            )

        self.assertEqual(len(full_items), 2)
        self.assertTrue(all(it.source == "openai" for it in full_items))
        self.assertEqual(len(reg_items), 2)
        self.assertTrue(all(it.id.startswith("reg_") for it in reg_items))
        self.assertIn("死循环", ans)

        # 验证请求路径与多模态 image_url 格式符合 OpenAI Vision 协议
        self.assertEqual(captured_reqs[0][0], "http://127.0.0.1:11434/v1/chat/completions")
        first_content = captured_reqs[0][1]["messages"][0]["content"]
        self.assertEqual(first_content[1]["type"], "image_url")
        self.assertTrue(first_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_mobile_session_upload_poll_and_fetch_flow(self) -> None:
        """端到端内存测试手机扫码秒传完整流转与消费后重置 waiting。"""
        _MOBILE_SESSIONS.clear()
        png_bytes = _make_note_png_bytes(400, 500)

        async def _run_flow() -> None:
            session_info = get_mobile_session(_make_fake_request("127.0.0.1:18000"))
            sid = session_info["sid"]
            self.assertIn(f"/mobile.html?sid={sid}", session_info["upload_url"])
            self.assertIn("<svg ", session_info["qr_svg"])
            self.assertEqual(session_info["expires_in"], 600)

            # 1. 上传前轮询为 waiting
            poll1 = poll_mobile_session(sid)
            self.assertEqual(poll1["status"], "waiting")

            # 2. 手机上传照片
            upload_file = UploadFile(
                file=io.BytesIO(png_bytes),
                filename="phone_note.png",
                headers={"content-type": "image/png"},
            )
            up_res = await upload_mobile_photo(sid, file=upload_file)
            self.assertTrue(up_res["ok"])
            self.assertEqual(up_res["filename"], "phone_note.png")
            self.assertEqual(up_res["size"], len(png_bytes))

            # 3. 上传后轮询变为 ready
            poll2 = poll_mobile_session(sid)
            self.assertEqual(poll2["status"], "ready")
            self.assertEqual(poll2["image_url"], f"/api/mobile/image/{sid}")

            # 4. 电脑端拉取图片二进制，验证完全一致且自动重置为 waiting 支持连拍
            img_resp = fetch_mobile_image(sid)
            self.assertEqual(img_resp.media_type, "image/png")
            self.assertEqual(img_resp.body, png_bytes)

            poll3 = poll_mobile_session(sid)
            self.assertEqual(poll3["status"], "waiting")

            # 5. 不存在的会话轮询返回 expired，拉取返回 404
            self.assertEqual(poll_mobile_session("nonexist")["status"], "expired")
            with self.assertRaises(HTTPException) as exc_ctx:
                fetch_mobile_image("nonexist")
            self.assertEqual(exc_ctx.exception.status_code, 404)

        asyncio.run(_run_flow())

    def test_pick_best_lan_ip_filters_proxy_tun_and_virtual_gateways(self) -> None:
        """校验局域网 IP 探测能严格过滤代理 TUN 198.18/15、链路本地与回环地址并择优。"""
        self.assertEqual(
            _pick_best_lan_ip(["198.18.0.1", "169.254.1.5", "127.0.0.1", "192.168.31.88"]),
            "192.168.31.88",
        )
        self.assertEqual(
            _pick_best_lan_ip(["198.18.0.1", "198.19.12.34", "10.0.0.5"]),
            "10.0.0.5",
        )
        self.assertEqual(
            _pick_best_lan_ip(["198.18.0.1", "192.168.137.1", "172.20.10.6"]),
            "172.20.10.6",
        )
        self.assertEqual(
            _pick_best_lan_ip(["198.18.0.1", "169.254.10.2", "127.0.0.1", "0.0.0.0", "bad-ip"]),
            "127.0.0.1",
        )
        self.assertEqual(_pick_best_lan_ip([]), "127.0.0.1")

    def test_notes_analyze_region_and_followup_routes(self) -> None:
        """测试 /api/notes/analyze -> /api/notes/analyze_region -> /api/notes/followup 路由闭环与兜底。"""
        png_bytes = _make_note_png_bytes(600, 800)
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

        async def _run_routes() -> None:
            with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
                upload = UploadFile(
                    file=io.BytesIO(png_bytes),
                    filename="note.png",
                    headers={"content-type": "image/png"},
                )
                analyzed = await analyze_note(
                    file=upload,
                    mode="mock",
                    subject="math",
                    style="gentle",
                    custom_hint="",
                )
                self.assertIn("elapsed_ms", analyzed)
                self.assertIsInstance(analyzed["elapsed_ms"], int)
                image_id = analyzed["image"]["image_id"]

                # 局部框选精批成功复用原图缓存
                reg_req = RegionAnalyzeRequest(
                    image_id=image_id,
                    crop_box=RectSchema(x=0.10, y=0.20, w=0.45, h=0.30),
                    mode="mock",
                    subject="math",
                    style="exam",
                )
                reg_res = analyze_note_region(reg_req)
                self.assertEqual(reg_res["mode"], "mock")
                self.assertIsInstance(reg_res["elapsed_ms"], int)
                self.assertEqual(len(reg_res["annotations"]), 2)

                # 缓存失效返回 404 中文提示
                with self.assertRaises(HTTPException) as exc_404:
                    analyze_note_region(
                        RegionAnalyzeRequest(
                            image_id="missing_id_999",
                            crop_box=RectSchema(x=0.1, y=0.2, w=0.3, h=0.2),
                            mode="mock",
                        )
                    )
                self.assertEqual(exc_404.exception.status_code, 404)
                self.assertIn("缓存", str(exc_404.exception.detail))

                # 单条追问正常返回
                fu_res = followup_annotation(
                    FollowupRequest(
                        annotation_id="ann-1",
                        category="correction",
                        annotation_text="这里移项漏了负号",
                        question="帮我讲透移项变号规则",
                        subject="math",
                        style="gentle",
                        mode="mock",
                    )
                )
                self.assertIn("answer", fu_res)
                self.assertGreater(len(fu_res["answer"]), 20)
                self.assertIsInstance(fu_res["elapsed_ms"], int)

                # 空追问问题返回 400
                with self.assertRaises(HTTPException) as exc_400:
                    followup_annotation(
                        FollowupRequest(
                            annotation_id="ann-1",
                            category="correction",
                            annotation_text="这里移项漏了负号",
                            question="   ",
                            mode="mock",
                        )
                    )
                self.assertEqual(exc_400.exception.status_code, 400)

        asyncio.run(_run_routes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
