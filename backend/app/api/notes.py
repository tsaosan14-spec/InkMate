"""笔记分析、局部框选精批、单条追问、智能重排与手绘笔迹预览 API 路由实现。"""

from __future__ import annotations

from collections import OrderedDict
import inspect
from pathlib import Path
import re
import time
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from PIL import UnidentifiedImageError

from app.config import (
    ALLOWED_CONTENT_TYPES,
    CATEGORY_META,
    MAX_UPLOAD_BYTES,
    STYLE_PRESETS,
    SUBJECT_PRESETS,
    load_runtime_config,
)
from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.schemas.annotation import (
    FollowupRequest,
    InkPreviewRequest,
    RegionAnalyzeRequest,
    RelayoutRequest,
)
from app.services.annotator.mock import MockAnnotator
from app.services.image_service import analyze_note_image

router = APIRouter(tags=["notes"])

# 最近 16 张已分析笔记图的内存 LRU 缓存，供重排接口复用真实 ink_grid 与 paper_bounds
_MAX_CACHE_SIZE = 16
_ANALYSIS_CACHE: OrderedDict[str, ImageAnalysis] = OrderedDict()

# 最近 8 张已上传原图字节的内存 LRU 缓存，供局部框选精批接口免重复传图复用
_MAX_IMAGE_BYTES_CACHE_SIZE = 8
_IMAGE_BYTES_CACHE: OrderedDict[str, bytes] = OrderedDict()

# 允许的图片扩展名兜底集合（应对部分客户端未携带标准 Content-Type 的情况）
_ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}

# 缓存未命中时的回退空白网格尺寸（64 行 x 48 列，与 analyze_note_image 保持一致）
_FALLBACK_GRID_ROWS = 64
_FALLBACK_GRID_COLS = 48

# 支持的分析请求模式与输入长度上限
_VALID_REQUEST_MODES = {"auto", "gemini", "gemini_deep", "openai", "mock"}
_MAX_CUSTOM_HINT_LEN = 120
_MAX_QUESTION_LEN = 300
_MAX_HISTORY_TURNS = 12
_API_VERSION = "1.9.0"


def _extract_usage_dict(annotator: Any) -> dict[str, int | bool]:
    """统一读取批注器最近一次调用的 Token 用量结构，缺失时安全回退全零对象。"""
    raw = getattr(annotator, "last_usage", None)
    if not isinstance(raw, dict):
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated": False,
        }
    input_tokens = max(0, int(raw.get("input_tokens", 0) or 0))
    output_tokens = max(0, int(raw.get("output_tokens", 0) or 0))
    total_tokens = max(0, int(raw.get("total_tokens", input_tokens + output_tokens) or 0))
    if total_tokens == 0 and (input_tokens or output_tokens):
        total_tokens = input_tokens + output_tokens
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated": bool(raw.get("estimated", False)),
    }


def _normalize_subject(raw_subject: str) -> str:
    """规范化学科预设键名，非法值安全回退为 general。"""
    key = (raw_subject or "general").strip().lower()
    return key if key in SUBJECT_PRESETS else "general"


def _normalize_style(raw_style: str) -> str:
    """规范化批注风格键名，非法值安全回退为 gentle。"""
    key = (raw_style or "gentle").strip().lower()
    return key if key in STYLE_PRESETS else "gentle"


def _sanitize_custom_hint(raw_hint: str) -> str:
    """清洗自定义补充要求：去除首尾空白、折叠换行与连续空白、截断至最多 120 字符。"""
    collapsed = re.sub(r"\s+", " ", (raw_hint or "")).strip()
    return collapsed[:_MAX_CUSTOM_HINT_LEN]


def _sanitize_history(raw_history: list[dict[str, str]]) -> list[dict[str, str]]:
    """清洗追问历史记录，只保留合法 role/text 项并限制最近轮次。"""
    cleaned: list[dict[str, str]] = []
    for item in (raw_history or [])[-_MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip().lower()
        text = re.sub(r"\s+", " ", str(item.get("text", ""))).strip()
        if role in {"user", "assistant", "model"} and text:
            normalized_role = "assistant" if role == "model" else role
            cleaned.append({"role": normalized_role, "text": text[:600]})
    return cleaned


def _cache_put(analysis: ImageAnalysis, raw_bytes: bytes | None = None) -> None:
    """将图片分析结果及原图字节写入 LRU 缓存，超出上限时淘汰最久未使用的条目。"""
    image_id = analysis.image_id
    if image_id in _ANALYSIS_CACHE:
        _ANALYSIS_CACHE.move_to_end(image_id)
    _ANALYSIS_CACHE[image_id] = analysis
    while len(_ANALYSIS_CACHE) > _MAX_CACHE_SIZE:
        evicted_id, _ = _ANALYSIS_CACHE.popitem(last=False)
        _IMAGE_BYTES_CACHE.pop(evicted_id, None)

    if raw_bytes is not None:
        if image_id in _IMAGE_BYTES_CACHE:
            _IMAGE_BYTES_CACHE.move_to_end(image_id)
        _IMAGE_BYTES_CACHE[image_id] = raw_bytes
        while len(_IMAGE_BYTES_CACHE) > _MAX_IMAGE_BYTES_CACHE_SIZE:
            _IMAGE_BYTES_CACHE.popitem(last=False)


def _cache_get(image_id: str) -> ImageAnalysis | None:
    """按 image_id 读取分析缓存并刷新其最近使用顺序。"""
    analysis = _ANALYSIS_CACHE.get(image_id)
    if analysis is not None:
        _ANALYSIS_CACHE.move_to_end(image_id)
    return analysis


def _cache_get_image_bytes(image_id: str) -> bytes | None:
    """按 image_id 读取原图字节缓存并刷新其最近使用顺序。"""
    raw = _IMAGE_BYTES_CACHE.get(image_id)
    if raw is not None:
        _IMAGE_BYTES_CACHE.move_to_end(image_id)
    return raw


def _validate_upload_type(file: UploadFile) -> None:
    """校验上传文件的 MIME 类型或文件扩展名是否为支持的图片格式。"""
    content_type = (file.content_type or "").lower().strip()
    suffix = Path(file.filename or "").suffix.lower()

    if content_type and content_type in ALLOWED_CONTENT_TYPES:
        return
    if not content_type and suffix in _ALLOWED_SUFFIXES:
        return
    if content_type == "application/octet-stream" and suffix in _ALLOWED_SUFFIXES:
        return

    raise HTTPException(
        status_code=400,
        detail="不支持的文件格式，请上传 PNG、JPG 或 WEBP 格式的笔记图片。",
    )


def _format_ai_error(exc: Exception, plan_mode: str, cfg: dict[str, Any]) -> str:
    """将远端/本地模型调用异常转为安全、清晰的中文提示，并确保绝不泄露任何 API Key。"""
    raw_msg = str(exc) or exc.__class__.__name__
    for secret_key in ("gemini_api_key", "openai_api_key"):
        secret_val = str(cfg.get(secret_key, "") or "")
        if secret_val:
            raw_msg = raw_msg.replace(secret_val, "***")
    lower = raw_msg.lower()

    if plan_mode == "openai":
        if any(tok in lower for tok in ("401", "403", "invalid_api_key", "unauthorized", "authentication")):
            return "OpenAI 兼容接口鉴权失败：请检查 .env 中的 OPENAI_API_KEY 是否正确。"
        if any(tok in lower for tok in ("429", "quota", "rate limit")):
            return "OpenAI 兼容接口触发限流或额度不足，请稍后重试，或切换其他模式。"
        if any(tok in lower for tok in ("timeout", "timed out", "connect", "connection", "refused", "urlerror", "dns")):
            return "无法连接到 OpenAI 兼容服务：请检查 .env 中的 OPENAI_BASE_URL 与网络/本地 Ollama 状态。"
        if any(tok in lower for tok in ("404", "not found", "model")):
            return "OpenAI 兼容模型不可用：请检查 .env 中的 OPENAI_MODEL 配置。"
        return f"调用 OpenAI 兼容模型失败（{exc.__class__.__name__}），请稍后重试或切换为离线模拟模式。"

    if any(tok in lower for tok in ("api_key_invalid", "invalid api key", "api key not valid", "401", "403", "unauthenticated", "permission_denied")):
        return "Gemini API 鉴权失败：请检查项目根目录 .env 中的 GEMINI_API_KEY 是否正确且未过期。"
    if any(tok in lower for tok in ("429", "resource_exhausted", "quota", "rate limit")):
        return "Gemini API 当前触发限流或免费额度已用完，请稍后重试，或临时切换为离线模拟模式。"
    if any(tok in lower for tok in ("timeout", "timed out", "connect", "connection", "network", "dns", "proxy", "ssl")):
        return "无法连接到 Gemini 服务：请检查本机网络或代理设置后重试，也可切换为离线模拟模式。"
    if any(tok in lower for tok in ("404", "not found", "model")):
        return "所配置的 Gemini 模型不可用：请检查 .env 中的 GEMINI_MODEL 配置（默认建议 gemini-3.5-flash-lite）。"
    return f"调用 Gemini 视觉批注失败（{exc.__class__.__name__}），请稍后重试或切换为离线模拟模式。"


def _resolve_annotator_plan(requested_mode: str, cfg: dict[str, Any]) -> tuple[str, str, str | None]:
    """
    结合请求 mode 与 .env 运行时配置，确定实际执行计划：
    返回 (plan_mode, target_model, notice)。
    """
    mode = (requested_mode or "auto").strip().lower()
    if mode not in _VALID_REQUEST_MODES:
        raise HTTPException(
            status_code=400,
            detail="无效的批注模式参数，仅支持 auto、gemini、gemini_deep、openai 或 mock。",
        )

    if mode == "mock":
        return "mock", "mock", None

    if mode == "gemini":
        if not cfg["gemini_configured"]:
            raise HTTPException(
                status_code=400,
                detail="尚未在项目根目录 .env 中填入 GEMINI_API_KEY",
            )
        return "gemini", cfg["gemini_model"], None

    if mode == "gemini_deep":
        if not cfg["gemini_configured"]:
            raise HTTPException(
                status_code=400,
                detail="尚未在项目根目录 .env 中填入 GEMINI_API_KEY",
            )
        return "gemini_deep", cfg["gemini_deep_model"], None

    if mode == "openai":
        if not cfg["openai_configured"]:
            raise HTTPException(
                status_code=400,
                detail="尚未在项目根目录 .env 中配置 OPENAI_API_KEY（或本机 Ollama 的 OPENAI_BASE_URL）",
            )
        return "openai", cfg["openai_model"], None

    # auto 模式：优先遵循 .env 生效模式，未配密钥时优雅降级为 mock
    effective = cfg["effective_mode"]
    if effective == "gemini":
        return "gemini", cfg["gemini_model"], None
    if effective == "gemini_deep":
        return "gemini_deep", cfg["gemini_deep_model"], None
    if effective == "openai":
        return "openai", cfg["openai_model"], None

    configured = cfg["configured_mode"]
    if configured in {"gemini", "gemini_deep"} and not cfg["gemini_configured"]:
        return "mock", "mock", "尚未在 .env 填入 GEMINI_API_KEY，当前已自动使用模拟批注模式"
    if configured == "openai" and not cfg["openai_configured"]:
        return "mock", "mock", "尚未在 .env 配置 OpenAI 兼容源，当前已自动使用模拟批注模式"
    return "mock", "mock", None


def _build_annotator(plan_mode: str, target_model: str, cfg: dict[str, Any]) -> Any:
    """按执行计划构造对应的批注器实例。"""
    if plan_mode in {"gemini", "gemini_deep"}:
        from app.services.annotator.gemini import GeminiAnnotator

        return GeminiAnnotator(api_key=cfg["gemini_api_key"], model=target_model)
    if plan_mode == "openai":
        from app.services.annotator.openai_compat import OpenAICompatAnnotator

        return OpenAICompatAnnotator(
            api_key=cfg["openai_api_key"],
            base_url=cfg["openai_base_url"],
            model=target_model,
        )
    return MockAnnotator()


@router.get("/api/health")
def health_check() -> dict[str, Any]:
    """健康检查接口：实时热读 .env，返回版本号、运行模式、双档/多源配置状态、四色及学科风格预设（绝不返回密钥）。"""
    cfg = load_runtime_config()
    return {
        "status": "ok",
        "version": _API_VERSION,
        "mode": cfg["effective_mode"],
        "configured_mode": cfg["configured_mode"],
        "gemini_configured": cfg["gemini_configured"],
        "gemini_model": cfg["gemini_model"],
        "gemini_deep_model": cfg["gemini_deep_model"],
        "openai_configured": cfg["openai_configured"],
        "openai_model": cfg["openai_model"],
        "categories": CATEGORY_META,
        "subjects": SUBJECT_PRESETS,
        "styles": STYLE_PRESETS,
    }


@router.post("/api/notes/analyze")
async def analyze_note(
    file: UploadFile = File(...),
    mode: str = Form("auto"),
    subject: str = Form("general"),
    style: str = Form("gentle"),
    custom_hint: str = Form(""),
) -> dict[str, Any]:
    """上传单页笔记图片，完成纸面与墨迹分析，并按模式、学科与风格生成四色批注。"""
    t0 = time.perf_counter()

    cfg = load_runtime_config()
    plan_mode, target_model, notice = _resolve_annotator_plan(mode, cfg)
    normalized_subject = _normalize_subject(subject)
    normalized_style = _normalize_style(style)
    cleaned_hint = _sanitize_custom_hint(custom_hint)

    _validate_upload_type(file)

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="上传的图片内容为空，请重新选择文件。")

    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"图片大小超过限制（最大支持 {max_mb}MB），请压缩后再上传。",
        )

    try:
        analysis = analyze_note_image(raw_bytes)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="无法解析该图片文件，请确认文件未损坏且为常见图片格式。",
        ) from exc

    # 同步缓存墨迹网格与原图字节，供智能避让重排与局部框选精批复用
    _cache_put(analysis, raw_bytes=raw_bytes)

    annotator = _build_annotator(plan_mode, target_model, cfg)
    if plan_mode == "mock":
        items = annotator.generate(
            analysis,
            subject=normalized_subject,
            style=normalized_style,
            custom_hint=cleaned_hint,
        )
        actual_mode = "mock"
        used_model = "mock"
    else:
        try:
            items = annotator.generate(
                analysis,
                image_bytes=raw_bytes,
                subject=normalized_subject,
                style=normalized_style,
                custom_hint=cleaned_hint,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=_format_ai_error(exc, plan_mode, cfg),
            ) from exc
        actual_mode = plan_mode
        used_model = getattr(annotator, "last_used_model", None) or target_model
        if used_model != target_model:
            notice = f"原配置模型 {target_model} 响应缓慢或中断，已自动切换极速模型 {used_model} 完成批注"

    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
    page_summary = str(getattr(annotator, "last_page_summary", "") or "").strip()
    image_meta = analysis.meta_dict()
    image_meta["is_dark_bg"] = bool(getattr(analysis, "is_dark_bg", False))
    return {
        "mode": actual_mode,
        "model": used_model,
        "subject": normalized_subject,
        "style": normalized_style,
        "notice": notice,
        "elapsed_ms": elapsed_ms,
        "usage": _extract_usage_dict(annotator),
        "page_summary": page_summary,
        "image": image_meta,
        "annotations": [item.to_dict() for item in items],
        "categories": CATEGORY_META,
    }


@router.post("/api/notes/analyze_region")
def analyze_note_region(payload: RegionAnalyzeRequest) -> dict[str, Any]:
    """针对画布上用户框选的局部区域执行高清裁剪与深度精批，自动避开已有批注框。"""
    t0 = time.perf_counter()

    cfg = load_runtime_config()
    plan_mode, target_model, notice = _resolve_annotator_plan(payload.mode, cfg)
    normalized_subject = _normalize_subject(payload.subject)
    normalized_style = _normalize_style(payload.style)
    cleaned_hint = _sanitize_custom_hint(payload.custom_hint)

    analysis = _cache_get(payload.image_id)
    raw_bytes = _cache_get_image_bytes(payload.image_id)
    if analysis is None or raw_bytes is None:
        raise HTTPException(
            status_code=404,
            detail="原图缓存已失效，请重新上传笔记图",
        )

    crop_box = Rect(
        x=max(0.0, min(0.98, float(payload.crop_box.x))),
        y=max(0.0, min(0.98, float(payload.crop_box.y))),
        w=max(0.02, min(1.0, float(payload.crop_box.w))),
        h=max(0.02, min(1.0, float(payload.crop_box.h))),
    ).clamped(0.0)
    existing_items = [item.to_domain() for item in payload.existing_annotations]

    annotator = _build_annotator(plan_mode, target_model, cfg)
    if plan_mode == "mock":
        items = annotator.generate_region(
            analysis,
            crop_box,
            image_bytes=raw_bytes,
            subject=normalized_subject,
            style=normalized_style,
            custom_hint=cleaned_hint,
            existing_annotations=existing_items,
        )
        actual_mode = "mock"
        used_model = "mock"
    else:
        try:
            items = annotator.generate_region(
                analysis,
                crop_box,
                image_bytes=raw_bytes,
                subject=normalized_subject,
                style=normalized_style,
                custom_hint=cleaned_hint,
                existing_annotations=existing_items,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=_format_ai_error(exc, plan_mode, cfg),
            ) from exc
        actual_mode = plan_mode
        used_model = getattr(annotator, "last_used_model", None) or target_model
        if used_model != target_model:
            notice = f"原配置模型 {target_model} 响应缓慢或中断，已自动切换极速模型 {used_model} 完成局部精批"

    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "mode": actual_mode,
        "model": used_model,
        "notice": notice,
        "elapsed_ms": elapsed_ms,
        "usage": _extract_usage_dict(annotator),
        "annotations": [item.to_dict() for item in items],
    }


@router.post("/api/notes/followup")
def followup_annotation(payload: FollowupRequest) -> dict[str, Any]:
    """针对单条批注发起深入追问，返回简洁清晰的教学解答。"""
    t0 = time.perf_counter()

    question = re.sub(r"\s+", " ", (payload.question or "")).strip()[:_MAX_QUESTION_LEN]
    if not question:
        raise HTTPException(status_code=400, detail="请输入你的追问内容。")

    cfg = load_runtime_config()
    plan_mode, target_model, _ = _resolve_annotator_plan(payload.mode, cfg)
    normalized_subject = _normalize_subject(payload.subject)
    normalized_style = _normalize_style(payload.style)
    cleaned_history = _sanitize_history(payload.history)

    annotator = _build_annotator(plan_mode, target_model, cfg)
    if plan_mode == "mock":
        answer = annotator.followup(
            annotation_text=payload.annotation_text,
            category=payload.category,
            question=question,
            subject=normalized_subject,
            style=normalized_style,
            history=cleaned_history,
        )
        actual_mode = "mock"
        used_model = "mock"
    else:
        try:
            answer = annotator.followup(
                annotation_text=payload.annotation_text,
                category=payload.category,
                question=question,
                subject=normalized_subject,
                style=normalized_style,
                history=cleaned_history,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=_format_ai_error(exc, plan_mode, cfg),
            ) from exc
        actual_mode = plan_mode
        used_model = getattr(annotator, "last_used_model", None) or target_model

    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "answer": answer,
        "mode": actual_mode,
        "model": used_model,
        "elapsed_ms": elapsed_ms,
        "usage": _extract_usage_dict(annotator),
    }


@router.post("/api/notes/relayout")
def relayout_notes(payload: RelayoutRequest) -> dict[str, Any]:
    """基于缓存的真实墨迹网格、纸面边界与真实图片宽高对当前批注列表执行避让重排，并重算手绘笔迹。"""
    cached = _cache_get(payload.image_id)
    paper_bounds = None
    image_width = max(1, int(payload.image_width or 1000))
    image_height = max(1, int(payload.image_height or 1000))
    if cached is not None and cached.ink_grid:
        ink_grid = cached.ink_grid
        paper_bounds = getattr(cached, "paper_bounds", None)
        image_width = max(1, int(getattr(cached, "width", image_width) or image_width))
        image_height = max(1, int(getattr(cached, "height", image_height) or image_height))
    else:
        # 若缓存中找不到（例如后端重启后），回退为空白网格但仍尊重前端传入的真实图片尺寸
        ink_grid = [[0.0] * _FALLBACK_GRID_COLS for _ in range(_FALLBACK_GRID_ROWS)]

    domain_items = [item.to_domain() for item in payload.annotations]
    layout_params = inspect.signature(layout_annotations).parameters
    layout_kwargs: dict[str, Any] = {}
    if paper_bounds is not None and "paper_bounds" in layout_params:
        layout_kwargs["paper_bounds"] = paper_bounds
    if "prefer_margin_outside" in layout_params:
        layout_kwargs["prefer_margin_outside"] = payload.prefer_margin_outside
    if "image_width" in layout_params:
        layout_kwargs["image_width"] = image_width
    if "image_height" in layout_params:
        layout_kwargs["image_height"] = image_height
    laid_out = layout_annotations(domain_items, ink_grid, **layout_kwargs)

    # 位置变化后逐条重新生成手绘标记与引导箭头笔迹
    for item in laid_out:
        item.strokes = build_strokes_for_annotation(item)

    return {
        "annotations": [item.to_dict() for item in laid_out],
    }


@router.post("/api/ink/preview")
def preview_ink(payload: InkPreviewRequest) -> dict[str, Any]:
    """根据当前标记样式与起止框位置，即时生成单条批注的手绘笔迹预览。"""
    category_info = CATEGORY_META.get(payload.category, CATEGORY_META["correction"])
    temp_item = AnnotationItem(
        id=payload.annotation_id,
        category=payload.category,
        color=category_info["color"],
        text="",
        mark_type=payload.mark_type,
        anchor=payload.anchor.to_domain(),
        box=payload.box.to_domain(),
    )
    strokes = build_strokes_for_annotation(temp_item)
    return {
        "strokes": [stroke.to_dict() for stroke in strokes],
    }
