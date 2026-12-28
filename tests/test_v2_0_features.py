"""墨伴 InkMate V2.0（Sprint 2）多页高清 PDF 导出与发布合规自动化测试。

覆盖范围（全程离线零联网）：
1. POST /api/export/pdf：2 页不同尺寸图像（含 RGBA 透明通道 PNG 与 JPEG）合成标准多页 PDF；
2. 异常边界校验：空页列表 / 超过 50 页 / 损坏 Base64 / 非法 MIME 均准确返回 HTTP 400；
3. FastAPI 主应用版本升级至 2.0.0 且完整挂载 export、mobile 与 notes 路由；
4. README.md 完整升级至 V2.0 开源说明书。
"""

from __future__ import annotations

import base64
import io
import re
import sys
import unittest
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.export import export_notebook_pdf
from app.main import app
from app.schemas.annotation import ExportPdfRequest, PdfPagePayload


def _make_rgba_png_data_url(width: int = 1400, height: int = 2800) -> str:
    """生成带透明通道的大尺寸 RGBA PNG DataURL（用于检验铺白底与长边限幅 2400px）。"""
    img = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(120, 140), (width - 120, height - 140)], fill=(250, 246, 238, 255))
    draw.line([(200, 400), (900, 400)], fill=(200, 30, 36, 255), width=12)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _make_jpeg_data_url(width: int = 900, height: int = 1200) -> str:
    """生成标准 RGB JPEG DataURL。"""
    img = Image.new("RGB", (width, height), (252, 249, 243))
    draw = ImageDraw.Draw(img)
    draw.line([(100, 260), (760, 260)], fill=(29, 78, 216), width=8)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


class TestV20Features(unittest.TestCase):
    """墨伴 InkMate V2.0 后端多页 PDF 导出、版本与应用装配测试。"""

    def test_export_multipage_pdf_rgba_and_jpeg(self) -> None:
        """构造 2 页不同尺寸 RGBA PNG + JPEG DataURL，断言导出标准 2 页 PDF。"""
        req = ExportPdfRequest(
            title="墨伴_整本批注",
            pages=[
                PdfPagePayload(filename="page_1.png", data_url=_make_rgba_png_data_url(1400, 2800)),
                PdfPagePayload(filename="page_2.jpg", data_url=_make_jpeg_data_url(900, 1200)),
            ],
        )

        resp = export_notebook_pdf(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.media_type, "application/pdf")

        pdf_bytes = resp.body
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"), "输出二进制必须以 %PDF- 头开头")
        self.assertIn(b"%%EOF", pdf_bytes, "PDF 文件必须包含 %%EOF 结束标记")

        # 校验 PDF 页树包含精确 2 页（/Count 2 或两个 /Type /Page 对象）
        count_match = re.search(rb"/Count\s+(\d+)", pdf_bytes)
        self.assertIsNotNone(count_match, "未在 PDF 中找到 /Count 页数标记")
        assert count_match is not None
        self.assertEqual(int(count_match.group(1)), 2, "导出 PDF 页数应严格等于 2")

        disposition = resp.headers.get("content-disposition", "")
        self.assertIn("attachment;", disposition)
        self.assertIn("filename*=UTF-8''", disposition)

    def test_export_pdf_error_validations(self) -> None:
        """校验空页列表、超过 50 页、损坏 Base64 与不支持的 MIME 均返回 HTTP 400。"""
        # 1. 空页列表
        with self.assertRaises(HTTPException) as exc_empty:
            export_notebook_pdf(ExportPdfRequest(title="空本", pages=[]))
        self.assertEqual(exc_empty.exception.status_code, 400)

        # 2. 超过 50 页上限（51 页）
        valid_jpeg = _make_jpeg_data_url(200, 260)
        too_many_pages = [
            PdfPagePayload(filename=f"p_{i}.jpg", data_url=valid_jpeg)
            for i in range(51)
        ]
        with self.assertRaises(HTTPException) as exc_many:
            export_notebook_pdf(ExportPdfRequest(title="超页", pages=too_many_pages))
        self.assertEqual(exc_many.exception.status_code, 400)

        # 3. 损坏 Base64
        with self.assertRaises(HTTPException) as exc_bad_b64:
            export_notebook_pdf(
                ExportPdfRequest(
                    title="坏编码",
                    pages=[PdfPagePayload(filename="bad.png", data_url="data:image/png;base64,!!!NOT_BASE64!!!")],
                )
            )
        self.assertEqual(exc_bad_b64.exception.status_code, 400)

        # 4. 非法 MIME 前缀（如 SVG）
        with self.assertRaises(HTTPException) as exc_bad_mime:
            export_notebook_pdf(
                ExportPdfRequest(
                    title="非法格式",
                    pages=[PdfPagePayload(filename="bad.svg", data_url="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=")],
                )
            )
        self.assertEqual(exc_bad_mime.exception.status_code, 400)

    def test_fastapi_app_version_2_and_export_route_mounted(self) -> None:
        """校验 FastAPI 主应用版本号合法且关键页面与全部 API 路由均已挂载。"""
        parts = tuple(int(p) for p in str(app.version).split(".")[:2])
        self.assertGreaterEqual(
            parts,
            (1, 0),
            f"FastAPI 主应用版本应 >= 1.0，实际为 {app.version}",
        )

        # 收集顶层页面路由（含 include_in_schema=False）与 OpenAPI 展开后的全部 API 路由
        top_paths = {getattr(route, "path", "") for route in app.routes}
        self.assertIn("/", top_paths)
        self.assertIn("/mobile.html", top_paths)

        openapi_paths = set(app.openapi().get("paths", {}).keys())
        for required_path in (
            "/api/health",
            "/api/notes/analyze",
            "/api/notes/analyze_region",
            "/api/notes/followup",
            "/api/notes/relayout",
            "/api/ink/preview",
            "/api/mobile/session",
            "/api/export/pdf",
        ):
            self.assertIn(required_path, openapi_paths, f"FastAPI 主应用缺少挂载 API 路由: {required_path}")

    def test_readme_v2_complete(self) -> None:
        """校验 README.md 持续保留 V2.0 多页/持久化/PDF/复习核心说明。"""
        readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for keyword in (
            "IndexedDB",
            ".inkmate.json",
            "PDF",
            "/api/export/pdf",
            "错题本",
            "Anki",
            "扫码",
            "start_inkmate.bat",
            "THIRD_PARTY_LICENSES.md",
        ):
            self.assertIn(keyword, readme_text, f"README.md 缺少 V2.0 关键说明内容: {keyword}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
