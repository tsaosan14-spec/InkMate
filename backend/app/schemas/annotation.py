"""批注、框选精批、追问对话与手绘笔迹接口的 Pydantic 请求/响应模型定义。"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields
from typing import Any

from pydantic import BaseModel, Field

from app.core.models import AnnotationItem, Rect, Stroke


class RectSchema(BaseModel):
    """归一化矩形区域模型（支持图内 [0, 1] 及左右双侧图外、底部自然延伸坐标 x ∈ [-0.80, 1.90]、y ∈ [-0.35, 2.60]）。"""

    x: float = Field(..., description="左上角归一化横坐标（允许延伸至左右两侧图外画布）")
    y: float = Field(..., description="左上角归一化纵坐标（允许延伸至上下图外画布）")
    w: float = Field(..., description="归一化宽度")
    h: float = Field(..., description="归一化高度")

    def to_domain(self) -> Rect:
        """转换为核心领域层的 Rect 对象。"""
        return Rect(x=self.x, y=self.y, w=self.w, h=self.h)


class StrokeSchema(BaseModel):
    """单条手绘矢量笔迹模型（点列允许延伸至左右双侧与底部图外画布 x ∈ [-0.80, 1.90]、y ∈ [-0.35, 2.60]）。"""

    kind: str = Field(..., description="笔迹类型：circle/underline/wavy/check/bracket/arrow")
    points: list[list[float]] = Field(
        default_factory=list,
        description="归一化点列 [[x, y], ...]（允许左右/底部图外扩展坐标）",
    )
    width: float = Field(default=2.4, description="笔迹基准线宽")
    opacity: float = Field(default=0.92, description="笔迹透明度")
    taper: bool = Field(default=True, description="是否启用钢笔可变宽笔锋渲染")

    def to_domain(self) -> Stroke:
        """转换为核心领域层的 Stroke 对象（向后兼容 taper 字段）。"""
        kwargs: dict[str, object] = {
            "kind": self.kind,
            "points": [[float(p[0]), float(p[1])] for p in self.points],
            "width": self.width,
            "opacity": self.opacity,
        }
        stroke_field_names = {f.name for f in dataclass_fields(Stroke)}
        if "taper" in stroke_field_names:
            kwargs["taper"] = self.taper
        return Stroke(**kwargs)  # type: ignore[arg-type]


class AnnotationSchema(BaseModel):
    """单条四色批注的完整传输模型，与 core.models.AnnotationItem 一一对应。"""

    id: str = Field(..., description="批注唯一标识")
    category: str = Field(..., description="四色分类：correction/supplement/encouragement/inspiration")
    color: str = Field(..., description="批注十六进制颜色")
    text: str = Field(..., description="批注文字内容")
    visible: bool = Field(default=True, description="是否显示该条批注")
    mark_type: str = Field(default="circle", description="锚点标记样式")
    font_size: int = Field(default=22, description="建议展示字号")
    rotation: float = Field(default=0.0, description="轻微手写倾角（度）")
    anchor: RectSchema = Field(..., description="原图字迹锚点区域")
    box: RectSchema = Field(..., description="留白处批注文字框区域")
    strokes: list[StrokeSchema] = Field(default_factory=list, description="关联手绘笔迹列表")
    source: str = Field(default="mock", description="批注来源标识")
    tags: list[str] = Field(default_factory=list, description="考点知识标签列表")
    mastery: str = Field(default="new", description="掌握度状态：new / fuzzy / mastered")
    quote: str = Field(default="", description="原图被批注的精确短词或词组")
    line_text: str = Field(default="", description="批注目标所在的整行完整原文（用于行内精准定位校准）")
    cloze_box: RectSchema | None = Field(default=None, description="词级精准挖空区域")
    cloze_hint: str = Field(default="", description="挖空遮罩简短提示（≤8 字）")

    def to_domain(self) -> AnnotationItem:
        """转换为核心领域层的 AnnotationItem 对象（向后兼容 tags、mastery、quote、line_text 与词级挖空字段）。"""
        kwargs: dict[str, Any] = {
            "id": self.id,
            "category": self.category,
            "color": self.color,
            "text": self.text,
            "visible": self.visible,
            "mark_type": self.mark_type,
            "font_size": self.font_size,
            "rotation": self.rotation,
            "anchor": self.anchor.to_domain(),
            "box": self.box.to_domain(),
            "strokes": [s.to_domain() for s in self.strokes],
            "source": self.source,
        }
        item_field_names = {f.name for f in dataclass_fields(AnnotationItem)}
        if "tags" in item_field_names:
            kwargs["tags"] = [str(t).strip() for t in (self.tags or []) if str(t).strip()]
        if "mastery" in item_field_names:
            raw_mastery = (self.mastery or "new").strip().lower()
            kwargs["mastery"] = raw_mastery if raw_mastery in {"new", "fuzzy", "mastered"} else "new"
        if "quote" in item_field_names:
            kwargs["quote"] = str(self.quote or "").strip()
        if "line_text" in item_field_names:
            kwargs["line_text"] = str(self.line_text or "").strip()
        if "cloze_box" in item_field_names:
            kwargs["cloze_box"] = self.cloze_box.to_domain() if self.cloze_box is not None else None
        if "cloze_hint" in item_field_names:
            kwargs["cloze_hint"] = str(self.cloze_hint or "").strip()
        return AnnotationItem(**kwargs)


class ImageMetaSchema(BaseModel):
    """分析接口返回的笔记图像元数据结构（向后兼容 is_dark_bg 暗底标识）。"""

    image_id: str = Field(..., description="图像缓存唯一标识")
    width: int = Field(..., description="EXIF 校正后的原图像素宽")
    height: int = Field(..., description="EXIF 校正后的原图像素高")
    grid_rows: int = Field(default=64, description="墨迹密度网格行数")
    grid_cols: int = Field(default=48, description="墨迹密度网格列数")
    detected_regions: list[RectSchema] = Field(default_factory=list, description="检测到的候选文字区域")
    paper_bounds: RectSchema | None = Field(default=None, description="有效纸面边界框")
    is_dark_bg: bool = Field(default=False, description="是否为深色/黑底白字截图")


class RelayoutRequest(BaseModel):
    """智能避让重排接口请求模型。"""

    image_id: str = Field(..., description="此前分析接口返回的图片标识")
    annotations: list[AnnotationSchema] = Field(default_factory=list, description="待重新排版的批注列表")
    prefer_margin_outside: bool = Field(
        default=True,
        description="是否默认将批注整齐排在图片右侧画布外侧（False 时回落图内贴身避让）",
    )
    image_width: int | None = Field(
        default=None,
        ge=1,
        le=20000,
        description="前端当前页真实图片像素宽度（服务重启缓存未命中时仍可精准计算双栏高度）",
    )
    image_height: int | None = Field(
        default=None,
        ge=1,
        le=20000,
        description="前端当前页真实图片像素高度（服务重启缓存未命中时仍可精准计算双栏高度）",
    )


class InkPreviewRequest(BaseModel):
    """单条手绘笔迹实时预览请求模型。"""

    annotation_id: str = Field(..., description="批注 ID（同时用作手绘抖动确定性随机种子）")
    category: str = Field(..., description="四色分类")
    mark_type: str = Field(..., description="目标标记样式：circle/underline/wavy/check/bracket")
    anchor: RectSchema = Field(..., description="锚点矩形区域")
    box: RectSchema = Field(..., description="批注文字框矩形区域")


class RegionAnalyzeRequest(BaseModel):
    """画布局部框选精批接口请求模型。"""

    image_id: str = Field(..., description="此前分析接口返回的图片标识")
    crop_box: RectSchema = Field(..., description="用户在画布上框选的归一化局部区域")
    mode: str = Field(default="auto", description="批注模式：auto/gemini/gemini_deep/openai/mock")
    subject: str = Field(default="general", description="学科预设键名")
    style: str = Field(default="gentle", description="伴学风格预设键名")
    custom_hint: str = Field(default="", description="可选补充要求（最多 120 字符）")
    existing_annotations: list[AnnotationSchema] = Field(
        default_factory=list,
        description="画布当前已有批注列表，用于新批注防重叠避让",
    )


class FollowupRequest(BaseModel):
    """针对单条批注发起 AI 追问的请求模型。"""

    annotation_id: str = Field(..., description="所追问的批注 ID")
    category: str = Field(..., description="批注四色分类")
    annotation_text: str = Field(..., description="该条批注的原文内容")
    question: str = Field(..., description="学生提出的具体追问问题")
    subject: str = Field(default="general", description="学科预设键名")
    style: str = Field(default="gentle", description="伴学风格预设键名")
    mode: str = Field(default="auto", description="批注模式：auto/gemini/gemini_deep/openai/mock")
    history: list[dict[str, str]] = Field(
        default_factory=list,
        description="该条批注的历史追问记录 [{role, text}, ...]",
    )


class PdfPagePayload(BaseModel):
    """整本 PDF 导出请求中的单页图片载荷。"""

    filename: str = Field(default="page.png", description="该页笔记的原始文件名")
    data_url: str = Field(..., description="单页合成图的 DataURL（PNG/JPEG/WEBP）或纯 Base64 字符串")


class ExportPdfRequest(BaseModel):
    """多页高清整本 PDF 合并导出请求模型。"""

    title: str = Field(default="墨伴_整本批注", description="导出 PDF 文件标题名")
    pages: list[PdfPagePayload] = Field(default_factory=list, description="按顺序待合并的笔记页列表")


class BackupSaveRequest(BaseModel):
    """本地磁盘工程保险箱保存请求模型。"""

    title: str = Field(default="墨伴笔记", description="备份标题名称")
    project: dict[str, Any] = Field(..., description="完整的 .inkmate.json 笔记本工程数据")
