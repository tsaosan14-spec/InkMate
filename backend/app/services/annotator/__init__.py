"""批注生成服务子包（含抽象基类、Mock、Gemini、OpenAI 兼容与安全占位实现）。"""

from app.services.annotator.ai_stub import AIAnnotatorStub
from app.services.annotator.base import BaseAnnotator
from app.services.annotator.gemini import GeminiAnnotator
from app.services.annotator.mock import MockAnnotator
from app.services.annotator.openai_compat import OpenAICompatAnnotator

__all__ = [
    "BaseAnnotator",
    "MockAnnotator",
    "GeminiAnnotator",
    "OpenAICompatAnnotator",
    "AIAnnotatorStub",
]
