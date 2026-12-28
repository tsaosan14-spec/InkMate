"""真实多模态 AI 批注服务占位实现。"""

from __future__ import annotations

from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.services.annotator.base import BaseAnnotator


class AIAnnotatorStub(BaseAnnotator):
    """预留给未启用真实 AI 模式时的安全占位类。"""

    def generate(
        self,
        analysis: ImageAnalysis,
        image_bytes: bytes | None = None,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
    ) -> list[AnnotationItem]:
        """调用时明确抛出中文提示，防止误调用占位服务。"""
        _ = (analysis, image_bytes, subject, style, custom_hint)
        raise NotImplementedError(
            "真实 AI 联调尚未开启：当前占位类仅作安全隔离，"
            "请在配置 GEMINI_API_KEY 后使用 GeminiAnnotator。"
        )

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
        """调用时明确抛出中文提示，防止误调用占位服务。"""
        _ = (analysis, crop_box, image_bytes, subject, style, custom_hint, existing_annotations)
        raise NotImplementedError("真实 AI 联调尚未开启：局部精批请使用 GeminiAnnotator 或 OpenAICompatAnnotator。")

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
        """调用时明确抛出中文提示，防止误调用占位服务。"""
        _ = (annotation_text, category, question, subject, style, history)
        raise NotImplementedError("真实 AI 联调尚未开启：追问答疑请使用 GeminiAnnotator 或 OpenAICompatAnnotator。")
