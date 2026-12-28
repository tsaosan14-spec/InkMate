"""高清多页整本 PDF 导出 API 路由实现（零新增第三方依赖，纯 Pillow 合成）。"""

from __future__ import annotations

import base64
import binascii
import io
import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from PIL import Image, ImageOps, UnidentifiedImageError

from app.schemas.annotation import ExportPdfRequest

router = APIRouter(tags=["export"])

# 导出安全与画质平衡参数
_MAX_PDF_PAGES = 50
_MAX_PAGE_DECODED_BYTES = 25 * 1024 * 1024
_MAX_PAGE_LONG_SIDE = 2400
_PDF_RESOLUTION = 150.0

_DATA_URL_PREFIX_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp);base64,",
    re.IGNORECASE,
)


def _decode_page_data_url(data_url: str, page_num: int) -> bytes:
    """解析单页 DataURL（PNG/JPEG/WEBP）或纯 Base64 字符串，并校验大小上限。"""
    raw = (data_url or "").strip()
    if not raw:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页图片数据为空，无法导出 PDF。",
        )

    if raw.lower().startswith("data:"):
        matched = _DATA_URL_PREFIX_RE.match(raw)
        if not matched:
            raise HTTPException(
                status_code=400,
                detail=f"第 {page_num} 页图片格式不受支持，仅支持 PNG、JPEG 或 WEBP Base64 数据。",
            )
        b64_payload = raw[matched.end() :]
    else:
        b64_payload = raw

    # 清除 Base64 中可能存在的换行与空白，并先按编码长度快速估算拦截超大载荷
    compact_b64 = re.sub(r"\s+", "", b64_payload)
    if not compact_b64:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页 Base64 图片内容为空。",
        )
    if (len(compact_b64) * 3) // 4 > _MAX_PAGE_DECODED_BYTES + 1024:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页图片超过 25MB 上限，请适当降低分辨率后重试。",
        )

    try:
        decoded = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页图片 Base64 编码损坏，无法解析。",
        ) from exc

    if not decoded:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页解码后的图片内容为空。",
        )
    if len(decoded) > _MAX_PAGE_DECODED_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页图片超过 25MB 上限，请适当压缩后重试。",
        )
    return decoded


def _prepare_rgb_page(raw_bytes: bytes, page_num: int) -> Image.Image:
    """用 Pillow 读取单页图像、透明通道铺白底转 RGB，并按长边 ≤ 2400px 等比缩放。"""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            img = ImageOps.exif_transpose(src)

            # 带透明通道的 PNG/WEBP 铺纯白纸底合成，避免 PDF 中透明区变黑
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            if has_alpha:
                rgba = img.convert("RGBA")
                white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(white_bg, rgba).convert("RGB")
                rgba.close()
                white_bg.close()
            else:
                rgb = img.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"第 {page_num} 页图片数据损坏或不是有效的图像文件。",
        ) from exc

    width, height = rgb.size
    long_side = max(width, height)
    if long_side > _MAX_PAGE_LONG_SIDE:
        scale = _MAX_PAGE_LONG_SIDE / float(long_side)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))
        resized = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        rgb.close()
        rgb = resized

    return rgb


def _build_content_disposition(title: str) -> str:
    """构造兼容 RFC 5987 的安全下载头（含 ASCII 回退名与 UTF-8 编码中文名）。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (title or "").strip()).strip(" ._")
    if not cleaned:
        cleaned = "墨伴_整本批注"
    if cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[:-4] or "墨伴_整本批注"
    cleaned = cleaned[:80]
    utf8_filename = f"{cleaned}.pdf"

    # 生成纯 ASCII 回退文件名，兼容旧浏览器
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("._-")
    ascii_filename = f"{ascii_stem}.pdf" if ascii_stem else "inkmate_notebook.pdf"
    encoded_utf8 = quote(utf8_filename, safe="")
    return f'attachment; filename="{ascii_filename}"; filename*=UTF-8\'\'{encoded_utf8}'


@router.post("/api/export/pdf")
def export_notebook_pdf(payload: ExportPdfRequest) -> Response:
    """将多页已合成的笔记图片合并为标准高清多页 PDF 文档并返回下载。"""
    pages = payload.pages or []
    if not pages:
        raise HTTPException(
            status_code=400,
            detail="导出页列表不能为空，请至少添加 1 页笔记后再导出 PDF。",
        )
    if len(pages) > _MAX_PDF_PAGES:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多支持导出 {_MAX_PDF_PAGES} 页 PDF，请分批导出。",
        )

    rgb_images: list[Image.Image] = []
    try:
        for idx, page in enumerate(pages, start=1):
            raw_bytes = _decode_page_data_url(page.data_url, idx)
            rgb_images.append(_prepare_rgb_page(raw_bytes, idx))

        buf = io.BytesIO()
        rgb_images[0].save(
            buf,
            format="PDF",
            save_all=True,
            append_images=rgb_images[1:],
            resolution=_PDF_RESOLUTION,
        )
        pdf_bytes = buf.getvalue()
    finally:
        for img in rgb_images:
            try:
                img.close()
            except Exception:
                pass

    headers = {
        "Content-Disposition": _build_content_disposition(payload.title),
        "Cache-Control": "no-store",
    }
    return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)
