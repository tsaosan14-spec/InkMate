"""基于官方 google-genai Interactions API 的真实视觉批注生成器（V1.5 完整版）。

核心链路：
1. 整页分析 `generate`：EXIF 校正 + 长边 <= 1024px JPEG 压缩 -> Interactions API（30s 超时 + flash-lite minimal 极速档 + 超时降级）-> 避让排版与钢笔笔锋笔迹；
2. 局部精批 `generate_region`：精确裁剪 `crop_box` 高清子图 -> 生成 2~3 条深度精批 -> 局部坐标精准逆映射回整页 -> 标记已有批注占区防重叠避让 -> 生成唯一 `reg_<uuid6>` 批注；
3. 单条追问 `followup`：基于原批注、学科风格与最近 6 轮对话历史返回 120~260 字清晰中文教学解答。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.services.annotator.base import (
    MAX_CUSTOM_HINT_CHARS,
    VALID_CATEGORIES,
    VALID_MARK_TYPES,
    BaseAnnotator,
    avoid_existing_outside_boxes,
    build_draft_annotations_from_raw,
    build_followup_prompt,
    build_ink_grid_with_occupied,
    build_region_vision_prompt,
    build_usage_dict,
    build_vision_prompt,
    make_empty_usage,
    map_local_ocr_lines_to_page,
    normalize_crop_box,
    parse_annotations_json,
    parse_vision_payload,
    prepare_cropped_image_base64,
    prepare_full_image_base64,
    sanitize_custom_hint,
)
from app.services.ocr_service import extract_ocr_lines

try:
    from google import genai  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - 未安装 SDK 时延迟到运行时提示
    genai = None  # type: ignore[assignment]

# 默认与超时自动降级使用的极速视觉模型
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
FAST_FALLBACK_MODEL = "gemini-3.5-flash-lite"
# 客户端请求超时（毫秒）：V1.8.1 放宽至 35 秒保障高清发图 + 中度思考稳定完成
GEMINI_TIMEOUT_MS = 35_000
# 限制底层 google-genai SDK 最大尝试次数（最多 2 次），避免代理瞬断时默认 4~5 次退避重试卡成两分钟
GEMINI_MAX_RETRY_ATTEMPTS = 2

# Interactions API 结构化输出 JSON Schema（V1.8.1：先 line_text 再 quote 再 box_2d + 词级 cloze_quote/cloze_box_2d）
GEMINI_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "page_summary": {
            "type": "string",
        },
        "annotations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "properties": {
                    "line_index": {
                        "type": "integer",
                    },
                    "line_text": {
                        "type": "string",
                    },
                    "quote": {
                        "type": "string",
                    },
                    "box_2d": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "cloze_quote": {
                        "type": "string",
                    },
                    "cloze_box_2d": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "cloze_hint": {
                        "type": "string",
                    },
                    "category": {
                        "type": "string",
                        "enum": list(VALID_CATEGORIES),
                    },
                    "mark_type": {
                        "type": "string",
                        "enum": list(VALID_MARK_TYPES),
                    },
                    "text": {
                        "type": "string",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 3,
                    },
                },
                "required": ["line_text", "quote", "category", "mark_type", "text", "box_2d"],
            },
        },
    },
    "required": ["annotations"],
}


class GeminiAnnotator(BaseAnnotator):
    """使用 Gemini 多模态视觉能力看图生成真实中文学习批注、局部精批与追问答疑。"""

    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> None:
        super().__init__()
        self.api_key = (api_key or "").strip()
        self.model = (model or DEFAULT_GEMINI_MODEL).strip()
        self.last_used_model: str = self.model
        self.fallback_used: bool = False
        self.last_usage = make_empty_usage()
        self.last_page_summary = ""

    def _get_client(self) -> Any:
        """校验密钥并构造带 35 秒超时与有限重试（attempts=2）的 google-genai 客户端。"""
        if not self.api_key:
            raise ValueError("尚未配置 GEMINI_API_KEY，无法调用 Gemini 视觉批注服务。")
        sdk = genai
        if sdk is None:
            try:
                from google import genai as runtime_genai  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "未检测到 google-genai 依赖，请先安装 google-genai>=3.8.0。"
                ) from exc
            sdk = runtime_genai
        http_options = _build_http_options(sdk)
        try:
            return sdk.Client(
                api_key=self.api_key,
                http_options=http_options,
            )
        except (TypeError, ValueError):
            if "retry_options" in http_options:
                return sdk.Client(
                    api_key=self.api_key,
                    http_options={"timeout": GEMINI_TIMEOUT_MS},
                )
            raise

    def _run_with_fallback(self, client: Any, payload_builder: Any) -> Any:
        """执行 Interactions API 请求；较重模型超时或断连时自动降级重试极速模型一次。"""
        self.last_used_model = self.model
        self.fallback_used = False
        try:
            return payload_builder(client, self.model)
        except Exception as exc:
            if (
                self.model.lower() != FAST_FALLBACK_MODEL.lower()
                and _is_timeout_or_connection_error(exc)
            ):
                interaction = payload_builder(client, FAST_FALLBACK_MODEL)
                self.last_used_model = FAST_FALLBACK_MODEL
                self.fallback_used = True
                return interaction
            raise

    def generate(
        self,
        analysis: ImageAnalysis,
        image_bytes: bytes | None = None,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
    ) -> list[AnnotationItem]:
        """调用 Gemini Interactions API 看图生成整页四色批注并完成避让与手绘渲染。"""
        if not self.api_key:
            raise ValueError("尚未配置 GEMINI_API_KEY，无法调用 Gemini 视觉批注服务。")
        if not image_bytes:
            raise ValueError("Gemini 视觉批注需要提供原始笔记图片数据（image_bytes）。")

        ocr_lines = extract_ocr_lines(image_bytes, is_dark_bg=analysis.is_dark_bg)
        image_b64 = _prepare_image_base64(image_bytes)
        prompt = _build_vision_prompt(
            analysis.paper_bounds,
            subject=subject,
            style=style,
            custom_hint=custom_hint,
            ocr_lines=ocr_lines,
        )

        # 有本地 OCR 词级精准锚定护航时改用 low 思考档（极速 6~14s 消灭 126s 长尾）；无 OCR 时保持 medium 保障纯视觉定位
        vision_thinking = "low" if ocr_lines else "medium"
        client = self._get_client()
        interaction = self._run_with_fallback(
            client,
            lambda c, m: _create_interaction(
                c,
                m,
                prompt,
                image_b64,
                thinking_level=vision_thinking,
            ),
        )

        raw_text = _extract_interaction_text(interaction)
        self.last_usage = _extract_interaction_usage(
            interaction,
            prompt_text=prompt,
            output_text=raw_text,
            has_image=True,
        )
        page_summary, raw_items = parse_vision_payload(raw_text)
        self.last_page_summary = page_summary

        draft_items = build_draft_annotations_from_raw(
            raw_items,
            analysis,
            source="gemini",
            crop_box=None,
            max_items=6,
            id_prefix="ann",
            image_bytes=image_bytes,
            ocr_lines=ocr_lines,
        )
        if not draft_items:
            raise RuntimeError("Gemini 返回结果中未解析出有效的纸面批注条目，请重试或切换模拟模式。")

        laid_out = layout_annotations(
            draft_items,
            analysis.ink_grid,
            paper_bounds=analysis.paper_bounds,
            image_width=analysis.width,
            image_height=analysis.height,
        )
        return [replace(item, strokes=build_strokes_for_annotation(item)) for item in laid_out]

    def generate_region(
        self,
        analysis: ImageAnalysis,
        crop_box: Rect,
        image_bytes: bytes | None = None,
        *,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
        existing_annotations: list[AnnotationItem] | None = None,
    ) -> list[AnnotationItem]:
        """对用户框选区域精确裁剪高清子图并生成 2~3 条深度精批（自动逆映射与避让已有框）。"""
        if not self.api_key:
            raise ValueError("尚未配置 GEMINI_API_KEY，无法调用 Gemini 局部精批服务。")
        if not image_bytes:
            raise ValueError("Gemini 局部精批需要提供原始笔记图片数据（image_bytes）。")

        import base64 as _b64

        norm_crop = normalize_crop_box(crop_box)
        cropped_b64 = prepare_cropped_image_base64(image_bytes, norm_crop, max_side=1440, quality=90)
        local_ocr_lines = extract_ocr_lines(
            _b64.b64decode(cropped_b64),
            is_dark_bg=analysis.is_dark_bg,
        )
        page_ocr_lines = map_local_ocr_lines_to_page(local_ocr_lines, norm_crop)
        prompt = build_region_vision_prompt(
            subject=subject,
            style=style,
            custom_hint=custom_hint,
            ocr_lines=local_ocr_lines,
        )

        region_thinking = "low" if local_ocr_lines else "medium"
        client = self._get_client()
        interaction = self._run_with_fallback(
            client,
            lambda c, m: _create_interaction(
                c,
                m,
                prompt,
                cropped_b64,
                thinking_level=region_thinking,
            ),
        )

        raw_text = _extract_interaction_text(interaction)
        self.last_usage = _extract_interaction_usage(
            interaction,
            prompt_text=prompt,
            output_text=raw_text,
            has_image=True,
        )
        raw_items = _parse_gemini_json(raw_text)

        draft_items = build_draft_annotations_from_raw(
            raw_items,
            analysis,
            source="gemini",
            crop_box=norm_crop,
            max_items=3,
            id_prefix="reg",
            image_bytes=image_bytes,
            ocr_lines=page_ocr_lines,
        )
        if not draft_items:
            raise RuntimeError("Gemini 未在该框选区域识别出有效批注，请适当放大选区后重试。")

        # 把已有批注框标记进临时墨迹网格并避开已有图外双侧框，零重叠追加新精批
        occupied_grid = build_ink_grid_with_occupied(analysis.ink_grid, existing_annotations)
        laid_out = layout_annotations(
            draft_items,
            occupied_grid,
            paper_bounds=analysis.paper_bounds,
            image_width=analysis.width,
            image_height=analysis.height,
        )
        laid_out = avoid_existing_outside_boxes(laid_out, existing_annotations)
        return [replace(item, strokes=build_strokes_for_annotation(item)) for item in laid_out]

    def followup(
        self,
        annotation_text: str,
        category: str,
        question: str,
        *,
        subject: str = "general",
        style: str = "gentle",
        history: list[dict[str, str]] | None = None,
    ) -> str:
        """围绕单条批注调用 Gemini Interactions API 给出 120~260 字中文教学解答。"""
        if not self.api_key:
            raise ValueError("尚未配置 GEMINI_API_KEY，无法调用 Gemini 追问答疑服务。")
        cleaned_q = (question or "").strip()
        if not cleaned_q:
            raise ValueError("请输入你想追问的具体问题。")

        prompt = build_followup_prompt(
            annotation_text=annotation_text,
            category=category,
            question=cleaned_q,
            subject=subject,
            style=style,
            history=history,
        )

        client = self._get_client()
        interaction = self._run_with_fallback(
            client,
            lambda c, m: _create_text_interaction(c, m, prompt),
        )
        answer = _extract_interaction_text(interaction)
        self.last_usage = _extract_interaction_usage(
            interaction,
            prompt_text=prompt,
            output_text=answer,
            has_image=False,
        )
        if not answer:
            raise RuntimeError("Gemini 未返回有效解答，请稍后重试。")
        return answer


def _supports_http_retry_options(sdk: Any) -> bool:
    """检测当前 google-genai SDK 的 types.HttpOptions 是否原生支持 retry_options 字段。"""
    types_mod = getattr(sdk, "types", None)
    http_opts_cls = getattr(types_mod, "HttpOptions", None)
    if http_opts_cls is None:
        return False
    fields = getattr(http_opts_cls, "model_fields", None)
    if not isinstance(fields, dict):
        fields = getattr(http_opts_cls, "__fields__", None)
    return isinstance(fields, dict) and "retry_options" in fields


def _build_http_options(sdk: Any) -> dict[str, Any]:
    """构造 google-genai 客户端 http_options：35s 超时，并在 SDK 支持时显式限制最多 2 次尝试。"""
    http_options: dict[str, Any] = {"timeout": GEMINI_TIMEOUT_MS}
    if _supports_http_retry_options(sdk):
        http_options["retry_options"] = {"attempts": GEMINI_MAX_RETRY_ATTEMPTS}
    return http_options


def _create_interaction(
    client: Any,
    model: str,
    prompt: str,
    image_b64: str,
    *,
    thinking_level: str | None = None,
) -> Any:
    """统一封装视觉结构化输出 Interactions API 调用：有 OCR 护航用 low 极速档，无 OCR 用 medium 精准档。"""
    kwargs: dict[str, Any] = {
        "model": model,
        "store": False,
        "input": [
            {"type": "text", "text": prompt},
            {"type": "image", "data": image_b64, "mime_type": "image/jpeg"},
        ],
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": GEMINI_RESPONSE_SCHEMA,
        },
    }
    if "flash-lite" in model.lower():
        kwargs["generation_config"] = {"thinking_level": thinking_level or "medium"}
    return client.interactions.create(**kwargs)


def _create_text_interaction(client: Any, model: str, prompt: str) -> Any:
    """封装纯文本教学答疑 Interactions API 调用（追问采用 low 思考档位兼顾流畅与准确）。"""
    kwargs: dict[str, Any] = {
        "model": model,
        "store": False,
        "input": [{"type": "text", "text": prompt}],
    }
    if "flash-lite" in model.lower():
        kwargs["generation_config"] = {"thinking_level": "low"}
    return client.interactions.create(**kwargs)


def _is_timeout_or_connection_error(exc: BaseException) -> bool:
    """判断异常是否属于网络超时或连接断开，用于触发自动降级快速模型。"""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    keywords = (
        "timeout",
        "timed out",
        "disconnect",
        "connection",
        "remoteprotocolerror",
        "readerror",
        "connecterror",
        "broken pipe",
        "reset by peer",
        "eof",
        "deadline exceeded",
        "504",
        "503",
    )
    return any(k in name or k in msg for k in keywords)


def _read_usage_field(usage_obj: Any, *keys: str) -> Any:
    """兼容从字典或 SDK 对象上按候选字段名读取 Token 计数。"""
    if usage_obj is None:
        return None
    for key in keys:
        if isinstance(usage_obj, dict) and key in usage_obj and usage_obj[key] is not None:
            return usage_obj[key]
        val = getattr(usage_obj, key, None)
        if val is not None:
            return val
    return None


def _extract_interaction_usage(
    interaction: Any,
    prompt_text: str,
    output_text: str,
    has_image: bool = True,
) -> dict[str, int | bool]:
    """优先提取 Gemini Interactions 真实 Token 用量，缺失时做透明估算。"""
    usage_obj = getattr(interaction, "usage", None)
    if usage_obj is None:
        usage_obj = getattr(interaction, "usage_metadata", None)
    if usage_obj is None and isinstance(interaction, dict):
        usage_obj = interaction.get("usage") or interaction.get("usage_metadata")

    in_tok = _read_usage_field(
        usage_obj,
        "input_tokens",
        "total_input_tokens",
        "prompt_token_count",
        "prompt_tokens",
    )
    out_tok = _read_usage_field(
        usage_obj,
        "output_tokens",
        "total_output_tokens",
        "candidates_token_count",
        "completion_tokens",
    )
    tot_tok = _read_usage_field(
        usage_obj,
        "total_tokens",
        "total_token_count",
    )
    return build_usage_dict(
        in_tok,
        out_tok,
        tot_tok,
        prompt_text=prompt_text,
        output_text=output_text,
        has_image=has_image,
    )


def _extract_interaction_text(interaction: Any) -> str:
    """兼容提取 Interactions API 响应文本。"""
    text = getattr(interaction, "output_text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()

    outputs = getattr(interaction, "outputs", None)
    if isinstance(outputs, list):
        parts: list[str] = []
        for out in outputs:
            out_text = getattr(out, "text", None)
            if isinstance(out_text, str) and out_text.strip():
                parts.append(out_text.strip())
            elif isinstance(out, dict) and isinstance(out.get("text"), str):
                parts.append(out["text"].strip())
        if parts:
            return "\n".join(parts)
    return ""


# 保留模块内原有辅助函数名，确保历史测试与调用方 100% 向后兼容
def _sanitize_custom_hint(custom_hint: str, max_len: int = MAX_CUSTOM_HINT_CHARS) -> str:
    return sanitize_custom_hint(custom_hint, max_len=max_len)


def _prepare_image_base64(
    image_bytes: bytes,
    max_side: int = 1440,
    quality: int = 88,
) -> str:
    return prepare_full_image_base64(image_bytes, max_side=max_side, quality=quality)


def _build_vision_prompt(
    paper_bounds: Rect | None,
    subject: str = "general",
    style: str = "gentle",
    custom_hint: str = "",
    ocr_lines: list[Any] | None = None,
) -> str:
    return build_vision_prompt(
        paper_bounds=paper_bounds,
        subject=subject,
        style=style,
        custom_hint=custom_hint,
        ocr_lines=ocr_lines,
    )


def _parse_gemini_json(raw_text: str) -> list[dict[str, Any]]:
    return parse_annotations_json(raw_text)
