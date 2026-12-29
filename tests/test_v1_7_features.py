"""墨伴 InkMate V1.7.0 收官版自动化验收测试（全程离线）。

覆盖范围：
1. 后端静态资源无缓存中间件：/、/mobile.html、/js/app.js、/css/style.css 均返回
   Cache-Control: no-cache, must-revalidate，而 /api/health 不受影响；
2. placement.py 同侧页边栏左对齐 _align_margin_columns：多条右侧页边批注左缘对齐、
   不重叠、不越界、不压字，受阻时保持原位；
3. 前端 V1.7.0 契约：整页字号统调按钮、触控板平滑缩放、Esc 逐层关闭栈、
   mobile.html 旋转/轻压缩/已传清单且零外链。
"""

from __future__ import annotations

import asyncio
import re
import sys
import unittest
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.layout.placement import _align_margin_columns, _build_integral_image, layout_annotations
from app.core.models import AnnotationItem, Rect
from app.main import app


async def _asgi_get(path: str) -> tuple[int, dict[str, str]]:
    """不依赖 httpx，直接以 ASGI 协议发起 GET 请求并返回状态码与响应头（小写键）。"""
    status_holder: dict = {}
    headers_holder: dict[str, str] = {}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            status_holder["status"] = message["status"]
            for k, v in message.get("headers", []):
                headers_holder[k.decode().lower()] = v.decode()

    await app(scope, receive, send)
    return status_holder.get("status", 0), headers_holder


def _make_item(idx: int, anchor: Rect, box: Rect) -> AnnotationItem:
    return AnnotationItem(
        id=f"m{idx}",
        category="supplement",
        color="#1D4ED8",
        text="页边批注测试文字",
        anchor=anchor,
        box=box,
    )


class TestV17Features(unittest.TestCase):
    """V1.7.0 收官版验收测试。"""

    def test_no_cache_middleware_headers(self) -> None:
        """静态入口与 JS/CSS 必须带 no-cache 头，API 路径不应被误加。"""
        for path in ("/", "/mobile.html", "/js/app.js", "/css/style.css"):
            with self.subTest(path=path):
                status, headers = asyncio.run(_asgi_get(path))
                self.assertEqual(status, 200, f"{path} 应返回 200")
                self.assertEqual(
                    headers.get("cache-control"),
                    "no-cache, must-revalidate",
                    f"{path} 缺少无缓存响应头",
                )

        status, headers = asyncio.run(_asgi_get("/api/health"))
        self.assertEqual(status, 200)
        self.assertNotEqual(headers.get("cache-control"), "no-cache, must-revalidate")

    def test_margin_column_alignment_aligns_without_overlap(self) -> None:
        """空白纸面上多条右侧页边批注：对齐后左缘一致、框体不重叠、不越界。"""
        grid = np.zeros((64, 48), dtype=np.float32)
        paper = Rect(0.04, 0.04, 0.92, 0.92)
        items = [
            _make_item(0, Rect(0.10, 0.10, 0.20, 0.03), Rect(0.62, 0.10, 0.22, 0.05)),
            _make_item(1, Rect(0.10, 0.30, 0.20, 0.03), Rect(0.64, 0.30, 0.22, 0.05)),
            _make_item(2, Rect(0.10, 0.50, 0.20, 0.03), Rect(0.60, 0.50, 0.22, 0.05)),
        ]
        result = _align_margin_columns(items, _build_integral_image(grid), 64, 48, paper)
        self.assertEqual(len(result), 3)

        margin_xs = [r.box.x for r in result if r.box.x >= paper.x + paper.w * 0.48]
        self.assertGreaterEqual(len(margin_xs), 2, "空白纸面上应至少有 2 条右侧页边批注")
        self.assertLessEqual(
            max(margin_xs) - min(margin_xs),
            0.045 + 1e-6,
            "同侧页边批注左缘应收敛在同一列",
        )

        for r in result:
            self.assertGreaterEqual(r.box.x, paper.x - 1e-6)
            self.assertLessEqual(r.box.x2, paper.x2 + 1e-6)
            self.assertGreaterEqual(r.box.y, paper.y - 1e-6)
            self.assertLessEqual(r.box.y2, paper.y2 + 1e-6)
            for v in (r.box.x, r.box.y, r.box.w, r.box.h):
                self.assertTrue(np.isfinite(v))

        for i in range(len(result)):
            for j in range(i + 1, len(result)):
                a, b = result[i].box, result[j].box
                overlap_w = min(a.x2, b.x2) - max(a.x, b.x)
                overlap_h = min(a.y2, b.y2) - max(a.y, b.y)
                self.assertFalse(
                    overlap_w > 1e-6 and overlap_h > 1e-6,
                    f"批注 {i} 与 {j} 的框体发生重叠",
                )

    def test_margin_column_alignment_never_moves_onto_ink(self) -> None:
        """目标列满是墨迹时，批注绝不为了对齐而被推到压字位置。"""
        grid = np.zeros((64, 48), dtype=np.float32)
        paper = Rect(0.04, 0.04, 0.92, 0.92)
        items = [
            _make_item(0, Rect(0.10, 0.10, 0.20, 0.03), Rect(0.58, 0.10, 0.22, 0.05)),
            _make_item(1, Rect(0.10, 0.40, 0.20, 0.03), Rect(0.50, 0.40, 0.22, 0.05)),
        ]
        # 在 x ∈ [0.76, 0.92)、y ∈ [0.36, 0.50) 铺满墨迹：m1 若对齐到 m0 的 x=0.58 会压字，必须保持原位
        r0, r1 = int(0.36 * 64), int(0.50 * 64)
        c0, c1 = int(0.76 * 48), int(0.92 * 48)
        grid[r0:r1, c0:c1] = 1.0

        result = _align_margin_columns(items, _build_integral_image(grid), 64, 48, paper)
        blocked = next(r for r in result if r.id == "m1")
        # 受阻批注不得与满墨迹区域有实质重叠
        ink_x1, ink_x2 = 0.76, 0.92
        ink_y1, ink_y2 = 0.36, 0.50
        ov_w = min(blocked.box.x2, ink_x2) - max(blocked.box.x, ink_x1)
        ov_h = min(blocked.box.y2, ink_y2) - max(blocked.box.y, ink_y1)
        self.assertFalse(
            ov_w > 0.01 and ov_h > 0.01,
            "页边对齐后批注不得被推到墨迹密集区压字",
        )
        self.assertAlmostEqual(blocked.box.x, 0.50, places=3, msg="受阻批注应保持原位不动")

    def test_frontend_v1_7_contracts_and_mobile_page(self) -> None:
        """前端 V1.7.0 契约：字号统调按钮、触控板平滑缩放、Esc 栈、mobile.html 进化且零外链。"""
        html_text = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        app_text = (FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
        css_text = (FRONTEND_DIR / "css" / "style.css").read_text(encoding="utf-8")
        mobile_text = (FRONTEND_DIR / "mobile.html").read_text(encoding="utf-8")

        self.assertIn("V1.7.0", html_text)
        html_ids = set(re.findall(r'\bid="([^"]+)"', html_text))
        for dom_id in ("btn-page-font-dec", "btn-page-font-inc"):
            self.assertIn(dom_id, html_ids)

        # 字号统调按钮必须位于右侧面板头部，严禁塞进顶栏（保护 1280px 顶栏不折行）
        topbar_block = html_text[html_text.index('<header class="topbar">') : html_text.index("</header>")]
        self.assertNotIn("btn-page-font", topbar_block)
        subbar_start = html_text.index('class="subbar"')
        subbar_end = html_text.index("<main", subbar_start)
        self.assertNotIn("btn-page-font", html_text[subbar_start:subbar_end])
        self.assertIn(".btn-page-font", css_text)

        # 触控板平滑缩放与整页字号统调（单步入撤销栈）
        self.assertIn("Math.exp(-clamp(evt.deltaY, -120, 120) * 0.0028)", app_text)
        self.assertIn("evt.ctrlKey", app_text)
        self.assertIn("1.12", app_text)
        self.assertIn("0.89", app_text)
        self.assertIn("adjustAllPageAnnotationFonts", app_text)
        fn_start = app_text.index("const adjustAllPageAnnotationFonts")
        self.assertIn("batchUpdateAnnotations", app_text[fn_start : fn_start + 1500])

        # Esc 5 层递进关闭栈：每层 return，顺序为 内联改字 → 菜单 → 弹窗 → 工具/选中 → 模式
        esc_start = app_text.index('if (evt.key === "Escape") {\n      // 第 1 层')
        esc_block = app_text[esc_start : esc_start + 4200]
        order = [
            esc_block.index("inlineEditingId"),
            esc_block.index("hasOpenMenu"),
            esc_block.index("exportPreviewModal"),
            esc_block.index("activeTool"),
        ]
        self.assertEqual(order, sorted(order), "Esc 关闭栈层级顺序错误")

        # mobile.html：旋转、轻压缩（2048px / 0.90）、已传清单，零外链
        mobile_ids = set(re.findall(r'\bid="([^"]+)"', mobile_text))
        for dom_id in ("btn-mobile-rotate", "mobile-history-list", "preview-img", "btn-send"):
            self.assertIn(dom_id, mobile_ids)
        for m in re.finditer(r'getElementById\(\s*["\']([^"\']+)["\']\s*\)', mobile_text):
            self.assertIn(m.group(1), mobile_ids, f"mobile.html 缺失 DOM ID: #{m.group(1)}")
        self.assertIn("2048", mobile_text)
        self.assertIn("0.90", mobile_text)
        self.assertIn("toBlob", mobile_text)
        urls = [
            u
            for u in re.findall(r"https?://[^\s\"'<>)]+", mobile_text)
            if not u.startswith("http://www.w3.org/2000/svg")
        ]
        self.assertEqual(urls, [], f"mobile.html 禁止外链: {urls}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
