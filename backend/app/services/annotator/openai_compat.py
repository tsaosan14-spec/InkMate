"""OpenAI 兼容多模态视觉批注器（纯 Python 标准库 urllib.request 实现，零新依赖）。

兼容任意遵循 OpenAI `/chat/completions` 多模态协议的模型服务：
- OpenAI 官方接口（https://api.openai.com/v1）
- 各类 OpenAI 兼容中转站 / 代理网关
- 本地部署的 Ollama（http://127.0.0.1:11434/v1，支持免 Key 调用）
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from typing import Any

from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.services.annotator.base import (
    MAX_FOLLOWUP_HISTORY,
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
)
from app.services.ocr_service import extract_ocr_lines


class OpenAICompatAnnotator(BaseAnnotator):
    """基于标准 OpenAI `/chat/completions` 多模态协议的通用批注生成器。"""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout: float = 45.0,
    ) -> None:
        super().__init__()
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
        self.model = (model or "gpt-4o-mini").strip()
        self.timeout = max(5.0, float(timeout))
        self.last_used_model: str = self.model
        self.last_usage = make_empty_usage()
        self.last_page_summary = ""

    def _endpoint_url(self) -> str:
        """规范化补全 `/chat/completions` 端点路径。"""
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def _is_local_endpoint(self) -> bool:
        """判断 base_url 是否指向本机服务（如本地 Ollama，允许无 API Key 调用）。"""
        parsed = urllib.parse.urlparse(self.base_url)
        host = (parsed.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _validate_auth(self) -> None:
        """非本机端点必须配置有效的 API Key。"""
        if not self.api_key and not self._is_local_endpoint():
            raise ValueError(
                "尚未配置 OPENAI_API_KEY，无法调用远程 OpenAI 兼容视觉服务（本地 Ollama 可免 Key）。"
            )

    def _post_chat_completions(
        self,
        messages: list[dict[str, Any]],
        *,
        expect_json: bool = False,
        prompt_text: str = "",
        has_image: bool = False,
    ) -> str:
        """使用标准库 urllib.request 发送 Chat Completions 请求，提取文本并记录 Token 用量。"""
        self._validate_auth()
        url = self._endpoint_url()

        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.35,
        }
        if expect_json:
            body["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            url=url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                err_text = exc.read().decode("utf-8", errors="replace")[:200]
                detail = f"（{err_text}）" if err_text else ""
            except Exception:
                detail = ""
            raise RuntimeError(
                f"OpenAI 兼容接口返回 HTTP {exc.code}，请检查模型名、地址或额度配置{detail}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise RuntimeError(
                f"无法连接 OpenAI 兼容服务（{self.base_url}），请检查网络或本地服务状态。"
            ) from exc

        try:
            data = json.loads(raw_resp)
        except json.JSONDecodeError as exc:
            raise RuntimeError("OpenAI 兼容接口返回了非 JSON 响应。") from exc

        content = _extract_openai_content(data)
        self.last_usage = _extract_openai_usage(
            data,
            prompt_text=prompt_text,
            output_text=content,
            has_image=has_image,
        )
        return content

    def generate(
        self,
        analysis: ImageAnalysis,
        image_bytes: bytes | None = None,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
    ) -> list[AnnotationItem]:
        """调用 OpenAI 兼容多模态接口分析整页笔记，产出四色批注与手绘笔迹。"""
        self._validate_auth()
        if not image_bytes:
            raise ValueError("OpenAI 兼容视觉批注需要提供原始笔记图片数据（image_bytes）。")

        ocr_lines = extract_ocr_lines(image_bytes, is_dark_bg=analysis.is_dark_bg)
        image_b64 = prepare_full_image_base64(image_bytes, max_side=1440, quality=88)
        prompt = build_vision_prompt(
            analysis.paper_bounds,
            subject=subject,
            style=style,
            custom_hint=custom_hint,
            ocr_lines=ocr_lines,
        )

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                    },
                ],
            }
        ]
        raw_text = self._post_chat_completions(
            messages,
            expect_json=True,
            prompt_text=prompt,
            has_image=True,
        )
        page_summary, raw_items = parse_vision_payload(raw_text)
        self.last_page_summary = page_summary

        draft_items = build_draft_annotations_from_raw(
            raw_items,
            analysis,
            source="openai",
            crop_box=None,
            max_items=6,
            id_prefix="ann",
            image_bytes=image_bytes,
            ocr_lines=ocr_lines,
        )
        if not draft_items:
            raise RuntimeError("OpenAI 兼容模型未返回有效纸面批注条目，请重试。")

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
        """对框选区域精确裁剪子图并调用 OpenAI 兼容模型生成 2~3 条深度精批。"""
        self._validate_auth()
        if not image_bytes:
            raise ValueError("OpenAI 兼容局部精批需要提供原始笔记图片数据（image_bytes）。")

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

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{cropped_b64}"},
                    },
                ],
            }
        ]
        raw_text = self._post_chat_completions(
            messages,
            expect_json=True,
            prompt_text=prompt,
            has_image=True,
        )
        raw_items = parse_annotations_json(raw_text)

        draft_items = build_draft_annotations_from_raw(
            raw_items,
            analysis,
            source="openai",
            crop_box=norm_crop,
            max_items=3,
            id_prefix="reg",
            image_bytes=image_bytes,
            ocr_lines=page_ocr_lines,
        )
        if not draft_items:
            raise RuntimeError("OpenAI 兼容模型未在选区内识别出有效批注，请重试。")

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
        """调用 OpenAI 兼容文本对话接口针对单条批注回答学生追问。"""
        self._validate_auth()
        cleaned_q = (question or "").strip()
        if not cleaned_q:
            raise ValueError("请输入你想追问的具体问题。")

        prompt = build_followup_prompt(
            annotation_text=annotation_text,
            category=category,
            question=cleaned_q,
            subject=subject,
            style=style,
            history=history[-MAX_FOLLOWUP_HISTORY:] if history else None,
        )
        messages = [
            {
                "role": "system",
                "content": "你是墨伴 InkMate 学习助手，擅长用简洁清晰的中文做笔记答疑。",
            },
            {"role": "user", "content": prompt},
        ]
        answer = self._post_chat_completions(
            messages,
            expect_json=False,
            prompt_text=prompt,
            has_image=False,
        )
        if not answer:
            raise RuntimeError("OpenAI 兼容模型未返回有效解答，请重试。")
        return answer


def _extract_openai_usage(
    payload: dict[str, Any],
    *,
    prompt_text: str,
    output_text: str,
    has_image: bool = True,
) -> dict[str, int | bool]:
    """从 OpenAI Chat Completions 响应提取真实 usage，缺失时透明估算。"""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    in_tok = usage.get("prompt_tokens") if usage.get("prompt_tokens") is not None else usage.get("input_tokens")
    out_tok = usage.get("completion_tokens") if usage.get("completion_tokens") is not None else usage.get("output_tokens")
    tot_tok = usage.get("total_tokens")
    return build_usage_dict(
        in_tok,
        out_tok,
        tot_tok,
        prompt_text=prompt_text,
        output_text=output_text,
        has_image=has_image,
    )


def _extract_openai_content(payload: dict[str, Any]) -> str:
    """从 OpenAI Chat Completions JSON 响应中安全提取助手文本。"""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("OpenAI 兼容响应缺少 choices 字段。")

    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None

    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for seg in content:
            if isinstance(seg, dict) and isinstance(seg.get("text"), str):
                parts.append(seg["text"].strip())
        return "\n".join(p for p in parts if p).strip()
    return ""
