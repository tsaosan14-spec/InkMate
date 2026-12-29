"""核心领域数据结构（纯标准库 dataclass，便于算法与测试解耦运行）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

VALID_MASTERY_VALUES = ("new", "fuzzy", "mastered")


@dataclass
class Rect:
    """归一化矩形区域（原图内位于 [0.0, 1.0]，图外画布支持扩展范围）。"""

    x: float
    y: float
    w: float
    h: float

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0

    def clamped(self, margin: float = 0.01) -> "Rect":
        """将矩形限制在原图 [0, 1] 安全边界内。"""
        w = max(0.02, min(self.w, 1.0 - 2 * margin))
        h = max(0.02, min(self.h, 1.0 - 2 * margin))
        x = max(margin, min(self.x, 1.0 - margin - w))
        y = max(margin, min(self.y, 1.0 - margin - h))
        return Rect(round(x, 4), round(y, 4), round(w, 4), round(h, 4))

    def clamped_canvas(
        self,
        min_x: float = -0.65,
        max_x: float = 1.75,
        min_y: float = -0.22,
        max_y: float = 2.40,
    ) -> "Rect":
        """将矩形限制在支持左右双侧图外批注栏与底部自然延伸的扩展画布边界内（V1.9.0）。"""
        max_w = max(0.02, max_x - min_x)
        max_h = max(0.02, max_y - min_y)
        w = max(0.02, min(self.w, max_w))
        h = max(0.02, min(self.h, max_h))
        x = max(min_x, min(self.x, max_x - w))
        y = max(min_y, min(self.y, max_y - h))
        return Rect(round(x, 4), round(y, 4), round(w, 4), round(h, 4))

    def to_dict(self) -> dict[str, float]:
        return {
            "x": round(self.x, 4),
            "y": round(self.y, 4),
            "w": round(self.w, 4),
            "h": round(self.h, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Rect":
        return cls(
            x=float(data["x"]),
            y=float(data["y"]),
            w=float(data["w"]),
            h=float(data["h"]),
        )


@dataclass
class Stroke:
    """单条手绘矢量笔迹（支持钢笔可变宽笔锋 taper 与图外画布延伸坐标）。"""

    kind: str  # circle / underline / wavy / check / bracket / arrow
    points: list[list[float]]  # 归一化点列 [[x, y], ...]
    width: float = 2.6
    opacity: float = 0.92
    taper: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "points": [[round(p[0], 4), round(p[1], 4)] for p in self.points],
            "width": round(self.width, 2),
            "opacity": round(self.opacity, 2),
            "taper": bool(self.taper),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Stroke":
        return cls(
            kind=str(data.get("kind", "line")),
            points=[[float(p[0]), float(p[1])] for p in data.get("points", [])],
            width=float(data.get("width", 2.6)),
            opacity=float(data.get("opacity", 0.92)),
            taper=bool(data.get("taper", True)),
        )


def _clean_tags_for_model(raw_tags: Any) -> list[str]:
    """轻量清洗标签列表：去空、去前导 #、去重、单条 <= 10 字、最多 3 条。"""
    if not raw_tags:
        return []
    seq = [raw_tags] if isinstance(raw_tags, str) else list(raw_tags) if isinstance(raw_tags, (list, tuple)) else []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in seq:
        tag = str(item).strip().lstrip("#").strip()
        if not tag:
            continue
        if len(tag) > 10:
            tag = tag[:10].strip()
        if tag and tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
        if len(cleaned) >= 3:
            break
    return cleaned


def _clean_mastery_for_model(raw_mastery: Any) -> str:
    """规范化掌握度状态，非法或缺省值安全回退为 new。"""
    val = str(raw_mastery or "new").strip().lower()
    return val if val in VALID_MASTERY_VALUES else "new"


@dataclass
class AnnotationItem:
    """单条四色批注完整数据结构（V1.8.1 支持整行原文 line_text、原文 quote 与词级挖空）。"""

    id: str
    category: str  # correction / supplement / encouragement / inspiration
    color: str
    text: str
    anchor: Rect
    box: Rect
    visible: bool = True
    mark_type: str = "circle"
    font_size: int = 22
    rotation: float = 0.0
    strokes: list[Stroke] = field(default_factory=list)
    source: str = "mock"
    tags: list[str] = field(default_factory=list)
    mastery: str = "new"  # new / fuzzy / mastered
    line_text: str = ""
    quote: str = ""
    cloze_box: Rect | None = None
    cloze_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "color": self.color,
            "text": self.text,
            "visible": self.visible,
            "mark_type": self.mark_type,
            "font_size": self.font_size,
            "rotation": round(self.rotation, 2),
            "anchor": self.anchor.to_dict(),
            "box": self.box.to_dict(),
            "strokes": [s.to_dict() for s in self.strokes],
            "source": self.source,
            "tags": list(self.tags),
            "mastery": _clean_mastery_for_model(self.mastery),
            "line_text": str(self.line_text or ""),
            "quote": str(self.quote or ""),
            "cloze_box": self.cloze_box.to_dict() if self.cloze_box else None,
            "cloze_hint": str(self.cloze_hint or ""),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AnnotationItem":
        raw_cloze = data.get("cloze_box")
        cloze_rect = Rect.from_dict(raw_cloze) if isinstance(raw_cloze, dict) else None
        return cls(
            id=str(data["id"]),
            category=str(data["category"]),
            color=str(data["color"]),
            text=str(data["text"]),
            visible=bool(data.get("visible", True)),
            mark_type=str(data.get("mark_type", "circle")),
            font_size=int(data.get("font_size", 22)),
            rotation=float(data.get("rotation", 0.0)),
            anchor=Rect.from_dict(data["anchor"]),
            box=Rect.from_dict(data["box"]),
            strokes=[Stroke.from_dict(s) for s in data.get("strokes", [])],
            source=str(data.get("source", "mock")),
            tags=_clean_tags_for_model(data.get("tags")),
            mastery=_clean_mastery_for_model(data.get("mastery")),
            line_text=str(data.get("line_text", "") or "").strip(),
            quote=str(data.get("quote", "") or "").strip(),
            cloze_box=cloze_rect,
            cloze_hint=str(data.get("cloze_hint", "") or "").strip(),
        )


@dataclass
class ImageAnalysis:
    """上传笔记图的分析结果（供排版避让、OCR 预处理、Mock、Gemini 与 OpenAI 兼容生成复用）。"""

    image_id: str
    width: int
    height: int
    ink_grid: list[list[float]]  # shape: [rows][cols]，每格墨迹占比 0.0~1.0
    content_regions: list[Rect]  # 检测到的疑似文字内容块，用于笔迹锚定
    paper_bounds: Rect | None = None  # 识别到的有效纸面边界（排除深色桌面边缘）
    is_dark_bg: bool = False  # 是否为黑底白字 / 深色模式截图（V1.9.0 新增）

    def meta_dict(self) -> dict[str, Any]:
        return {
            "image_id": self.image_id,
            "width": self.width,
            "height": self.height,
            "grid_rows": len(self.ink_grid),
            "grid_cols": len(self.ink_grid[0]) if self.ink_grid else 0,
            "detected_regions": [asdict(r) for r in self.content_regions],
            "paper_bounds": self.paper_bounds.to_dict() if self.paper_bounds else None,
            "is_dark_bg": bool(self.is_dark_bg),
        }
