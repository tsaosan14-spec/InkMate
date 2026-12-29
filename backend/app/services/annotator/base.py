"""批注生成器抽象基类与跨模型复用工具集（V1.5 支持局部框选精批与单条追问）。"""

from __future__ import annotations

import base64
import difflib
import hashlib
import io
import json
import math
import random
import re
import uuid
from abc import ABC, abstractmethod
from typing import Any

from PIL import Image, ImageOps
import numpy as np

import app.config as app_config
from app.config import CATEGORY_META
from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.services.ocr_service import OcrLine, OcrWord

VALID_CATEGORIES = ("correction", "supplement", "encouragement", "inspiration")
VALID_MARK_TYPES = ("circle", "underline", "wavy", "check", "bracket")
MAX_CUSTOM_HINT_CHARS = 120
MAX_FOLLOWUP_HISTORY = 6

# 当 app.config 尚未注入预设常量时的安全兜底（优先动态读取 app.config 中的权威定义）
FALLBACK_SUBJECT_PRESETS: dict[str, dict[str, str]] = {
    "general": {
        "label": "自动识别",
        "desc": "按笔记内容自动匹配学科",
        "prompt_focus": "自动识别笔记所属学科，重点关注概念准确性、逻辑连贯性与核心考点。",
    },
    "english": {
        "label": "英语作文/阅读",
        "desc": "语法搭配、高级替换词与解题策略",
        "prompt_focus": (
            "这是英语学习/写作/阅读笔记。红纠错重点查拼写、时态、冠词、固定搭配与中式英语；"
            "蓝补充提供地道高级替换词、模板连接词或阅读定位技巧；"
            "紫启发引导举一反三造句或迁移到四六级/考研真题。"
        ),
    },
    "math": {
        "label": "高数/线代/概率",
        "desc": "符号、边界条件与定理前提",
        "prompt_focus": (
            "这是数学推导笔记。红纠错重点查正负号、移项、边界条件、定义域与定理使用前提；"
            "蓝补充补全关键跳步、几何直观或常用二级结论；"
            "紫启发引导思考条件放宽/变式情形。"
        ),
    },
    "cs": {
        "label": "计算机/代码笔记",
        "desc": "复杂度、边界用例与底层原理",
        "prompt_focus": (
            "这是计算机/算法/编程笔记。红纠错重点查边界条件、空指针/越界、时间空间复杂度误判或概念混淆；"
            "蓝补充补充实战场景、数据结构对比或工程最佳实践；"
            "紫启发引导思考更优解法或系统瓶颈。"
        ),
    },
    "humanities": {
        "label": "思政/文科背诵",
        "desc": "关键词精准度、答题框架与辨析",
        "prompt_focus": (
            "这是文科/思政/专业背诵笔记。红纠错重点查专有名词表述偏差、易混概念张冠李戴；"
            "蓝补充提炼记忆口诀、逻辑层次或常考材料结合点；"
            "紫启发引导联系热点案例或对比相近知识点。"
        ),
    },
}

FALLBACK_STYLE_PRESETS: dict[str, dict[str, str]] = {
    "gentle": {
        "label": "温柔伴学",
        "desc": "耐心鼓励、温和提醒",
        "prompt_tone": "语气像温暖细心的学长/学姐，纠错委婉清晰，多给具体正向肯定和温和引导。",
    },
    "strict": {
        "label": "严厉挑刺",
        "desc": "直击痛点、不留情面",
        "prompt_tone": "语气像严谨的阅卷老师，一针见血指出漏洞、不规范表述和失分风险，干练犀利不废话。",
    },
    "exam": {
        "label": "考点提分",
        "desc": "紧扣得分点与高频坑",
        "prompt_tone": "语气紧扣期末/四六级/考研评分标准，每条批注都直指得分关键词、高频易错坑和可背诵的提分模板。",
    },
}


# 单张 1024px 笔记图像输入估算基线 Token 数
IMAGE_BASE_ESTIMATE_TOKENS = 520


def make_empty_usage() -> dict[str, int | bool]:
    """返回标准零消耗 Token 用量结构。"""
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "estimated": False,
    }


def estimate_text_tokens(text: str) -> int:
    """按中英文字符占比粗略估算文本 Token 数（用于 SDK 未返回 usage 时的透明兜底）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    ascii_cnt = sum(1 for ch in cleaned if ord(ch) < 128)
    non_ascii_cnt = len(cleaned) - ascii_cnt
    return max(1, int(round(non_ascii_cnt * 0.72 + ascii_cnt * 0.30)))


def _safe_nonneg_int(value: Any) -> int | None:
    """安全将值转为非负整数，非法或 None 返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def build_usage_dict(
    input_tokens: Any,
    output_tokens: Any,
    total_tokens: Any,
    *,
    prompt_text: str,
    output_text: str,
    has_image: bool = True,
) -> dict[str, int | bool]:
    """优先使用模型返回的真实 Token 用量，缺失时透明估算并标记 estimated=True。"""
    in_tok = _safe_nonneg_int(input_tokens)
    out_tok = _safe_nonneg_int(output_tokens)
    tot_tok = _safe_nonneg_int(total_tokens)

    if in_tok is not None and out_tok is not None and (in_tok > 0 or out_tok > 0):
        total = tot_tok if (tot_tok is not None and tot_tok >= in_tok + out_tok) else (in_tok + out_tok)
        return {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": total,
            "estimated": False,
        }

    if tot_tok is not None and tot_tok > 0:
        est_out = out_tok if out_tok is not None else min(tot_tok, estimate_text_tokens(output_text))
        est_in = in_tok if in_tok is not None else max(0, tot_tok - est_out)
        return {
            "input_tokens": est_in,
            "output_tokens": est_out,
            "total_tokens": tot_tok,
            "estimated": False,
        }

    # 响应未携带真实用量：按输入提示词 + 图像基线（约 520）+ 输出字符数做透明估算
    est_in = estimate_text_tokens(prompt_text) + (IMAGE_BASE_ESTIMATE_TOKENS if has_image else 0)
    est_out = estimate_text_tokens(output_text)
    return {
        "input_tokens": est_in,
        "output_tokens": est_out,
        "total_tokens": est_in + est_out,
        "estimated": True,
    }


class BaseAnnotator(ABC):
    """所有批注生成器（Mock / Gemini / OpenAI 兼容）必须实现的统一接口。"""

    def __init__(self) -> None:
        self.last_usage: dict[str, int | bool] = make_empty_usage()
        self.last_page_summary: str = ""

    @abstractmethod
    def generate(
        self,
        analysis: ImageAnalysis,
        image_bytes: bytes | None = None,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
    ) -> list[AnnotationItem]:
        """根据整页图像分析结果及学科、风格、自定义要求生成结构化批注列表。"""
        raise NotImplementedError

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
        """针对用户框选的局部区域生成 2~3 条深度精批（默认未实现，由子类覆盖）。"""
        _ = (analysis, crop_box, image_bytes, subject, style, custom_hint, existing_annotations)
        raise NotImplementedError("当前批注器尚未实现局部框选精批功能。")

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
        """围绕单条批注回答学生的进一步追问（默认未实现，由子类覆盖）。"""
        _ = (annotation_text, category, question, subject, style, history)
        raise NotImplementedError("当前批注器尚未实现单条批注追问功能。")


def get_subject_preset(subject: str) -> tuple[str, dict[str, str]]:
    """安全读取学科预设配置，未知学科自动回退 general。"""
    presets = getattr(app_config, "SUBJECT_PRESETS", FALLBACK_SUBJECT_PRESETS)
    key = (subject or "general").strip().lower()
    if key not in presets:
        key = "general"
    return key, presets[key]


def get_style_preset(style: str) -> tuple[str, dict[str, str]]:
    """安全读取风格预设配置，未知风格自动回退 gentle。"""
    presets = getattr(app_config, "STYLE_PRESETS", FALLBACK_STYLE_PRESETS)
    key = (style or "gentle").strip().lower()
    if key not in presets:
        key = "gentle"
    return key, presets[key]


def sanitize_custom_hint(custom_hint: str, max_len: int = MAX_CUSTOM_HINT_CHARS) -> str:
    """清洗学生自定义补充要求：去首尾空白、折叠换行与多余空格并截断至 max_len 字。"""
    collapsed = re.sub(r"\s+", " ", (custom_hint or "").strip())
    if len(collapsed) > max_len:
        collapsed = collapsed[:max_len].strip()
    return collapsed


def sanitize_tags(raw_tags: Any, max_tags: int = 3, max_len: int = 10) -> list[str]:
    """清洗单条批注的考点标签：去空、去 # 前缀、去重、单条 <= 10 字、最多 3 个。"""
    if not raw_tags:
        return []
    if isinstance(raw_tags, str):
        candidates = re.split(r"[,，、;；\s]+", raw_tags)
    elif isinstance(raw_tags, (list, tuple, set)):
        candidates = list(raw_tags)
    else:
        return []

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        tag = re.sub(r"\s+", " ", str(raw or "").strip()).lstrip("#").strip()
        if not tag:
            continue
        if len(tag) > max_len:
            tag = tag[:max_len].strip()
        if tag and tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
        if len(cleaned) >= max_tags:
            break
    return cleaned


def sanitize_page_summary(raw_text: Any, max_len: int = 18) -> str:
    """清洗整页一句话主题摘要：去换行与多余空白、去引号，截断至最多 18 字。"""
    if raw_text is None:
        return ""
    collapsed = re.sub(r"\s+", " ", str(raw_text).strip())
    collapsed = collapsed.strip("\"'“”《》【】").rstrip("。！!；;，,")
    if len(collapsed) > max_len:
        collapsed = collapsed[:max_len].strip()
    return collapsed


def sanitize_quote(raw_quote: Any, max_len: int = 48) -> str:
    """清洗被批注的原文短词/词组（Chain-of-Grounding 精准定位依据）。"""
    if raw_quote is None:
        return ""
    collapsed = re.sub(r"\s+", " ", str(raw_quote).strip()).strip("\"'“”")
    if len(collapsed) > max_len:
        collapsed = collapsed[:max_len].strip()
    return collapsed


def sanitize_line_text(raw: Any, max_len: int = 180) -> str:
    """清洗目标批注所在的整行完整原文（V1.8.1 行内比例校准核心依据）。"""
    if raw is None:
        return ""
    collapsed = re.sub(r"\s+", " ", str(raw).strip()).strip("\"'“”")
    if len(collapsed) > max_len:
        collapsed = collapsed[:max_len].strip()
    return collapsed


_NARROW_VISUAL_CHARS = set("iltfjI1.,:;!|'\"()[]{}`")
_WIDE_VISUAL_CHARS = set("MW@#%&")


def _char_visual_width(ch: str) -> float:
    """按字体排版经验估算单个字符的相对视觉宽度权重。"""
    if ch.isspace():
        return 0.42
    if ch in _NARROW_VISUAL_CHARS:
        return 0.48
    if ch in _WIDE_VISUAL_CHARS:
        return 1.05
    if ord(ch) < 128:
        return 0.78
    return 1.55


def _build_visual_prefix_widths(text: str) -> list[float]:
    """构建字符串逐字符累积视觉宽数组，长度 len(text) + 1。"""
    prefix = [0.0]
    acc = 0.0
    for ch in text:
        acc += _char_visual_width(ch)
        prefix.append(acc)
    return prefix


def _locate_substring_visual_ratio(
    line_text: str,
    target: str,
    prefer_ratio: float | None = None,
) -> tuple[float, float] | None:
    """在 line_text 中定位 target（先精确子串，再词级去标点滑动匹配），返回视觉宽相对区间 [r0, r1]。"""
    line = (line_text or "").strip()
    needle = (target or "").strip()
    if not line or not needle:
        return None

    prefix = _build_visual_prefix_widths(line)
    total_w = prefix[-1]
    if total_w <= 1e-6:
        return None

    def _span_to_ratio(s_idx: int, e_idx: int) -> tuple[float, float]:
        r0 = max(0.0, min(1.0, prefix[s_idx] / total_w))
        r1 = max(r0, min(1.0, prefix[e_idx] / total_w))
        return (r0, r1)

    def _pick_closest(spans: list[tuple[int, int]]) -> tuple[int, int]:
        if len(spans) == 1 or prefer_ratio is None:
            return spans[0]
        return min(
            spans,
            key=lambda sp: abs(0.5 * (prefix[sp[0]] + prefix[sp[1]]) / total_w - prefer_ratio),
        )

    # 1. 大小写不敏感精确子串匹配（支持多次出现时择近优先）
    line_low = line.lower()
    needle_low = needle.lower()
    exact_spans: list[tuple[int, int]] = []
    pos = 0
    while True:
        idx = line_low.find(needle_low, pos)
        if idx == -1:
            break
        exact_spans.append((idx, idx + len(needle_low)))
        pos = idx + 1
    if exact_spans:
        best_s, best_e = _pick_closest(exact_spans)
        return _span_to_ratio(best_s, best_e)

    # 2. 去标点词级滑动匹配（兼容逗号、引号、细微符号差异）
    token_pattern = re.compile(r"[A-Za-z0-9']+|[\u4e00-\u9fff]+")
    line_tokens = [(m.group(0).lower(), m.start(), m.end()) for m in token_pattern.finditer(line)]
    needle_words = [m.group(0).lower() for m in token_pattern.finditer(needle)]
    if not line_tokens or not needle_words:
        return None

    nw_len = len(needle_words)
    # 2a. 优先找完整连续词序列匹配
    if len(line_tokens) >= nw_len:
        seq_spans: list[tuple[int, int]] = []
        for i in range(len(line_tokens) - nw_len + 1):
            window_words = [line_tokens[i + k][0] for k in range(nw_len)]
            if window_words == needle_words:
                seq_spans.append((line_tokens[i][1], line_tokens[i + nw_len - 1][2]))
        if seq_spans:
            best_s, best_e = _pick_closest(seq_spans)
            return _span_to_ratio(best_s, best_e)

    # 2b. 若模型漏抄/多抄了 1 个小词，使用宽松词窗滑移寻找最高命中率区间
    if nw_len >= 2:
        best_score = 0.0
        best_span: tuple[int, int] | None = None
        needle_set = set(needle_words)
        win_max = min(len(line_tokens), nw_len + 2)
        for win_len in range(max(1, nw_len - 1), win_max + 1):
            for i in range(len(line_tokens) - win_len + 1):
                sub_words = [line_tokens[i + k][0] for k in range(win_len)]
                hits = sum(1 for w in needle_words if w in sub_words)
                coverage = hits / float(nw_len)
                precision = sum(1 for w in sub_words if w in needle_set) / float(win_len)
                if coverage < 0.66:
                    continue
                s_idx = line_tokens[i][1]
                e_idx = line_tokens[i + win_len - 1][2]
                center_r = 0.5 * (prefix[s_idx] + prefix[e_idx]) / total_w
                dist_pen = 0.0 if prefer_ratio is None else abs(center_r - prefer_ratio) * 0.15
                score = coverage * 1.2 + precision * 0.4 - dist_pen
                if score > best_score:
                    best_score = score
                    best_span = (s_idx, e_idx)
        if best_span is not None:
            return _span_to_ratio(best_span[0], best_span[1])

    return None


def _decode_gray_for_calibration(image_bytes: bytes | None) -> tuple[np.ndarray, bool] | None:
    """一次性将原始图片做 EXIF 校正并降采样至宽约 960px 灰度图，同时判别深色/浅色底。"""
    if not image_bytes:
        return None
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img = ImageOps.exif_transpose(img).convert("L")
            w, h = img.size
            max_side = 960
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                img = img.resize(
                    (max(32, int(round(w * scale))), max(32, int(round(h * scale)))),
                    Image.Resampling.BILINEAR,
                )
            gray = np.asarray(img, dtype=np.float32)
    except Exception:
        return None
    is_dark_mode = float(np.median(gray)) < 95.0 and float(np.percentile(gray, 70)) < 118.0
    return gray, is_dark_mode


def _detect_line_horizontal_span(
    anchor: Rect,
    analysis: ImageAnalysis,
    gray_context: tuple[np.ndarray, bool] | None = None,
) -> tuple[float, float] | None:
    """在 anchor 对应水平行带内做列墨迹投影（去孤立噪点），返回该行真实起止 [line_x0, line_x1]。"""
    y0 = max(0.0, anchor.y - 0.008)
    y1 = min(1.0, anchor.y2 + 0.008)
    pb = analysis.paper_bounds

    # 优先用高分辨率原图灰度条带投影，精准捕捉每行首尾字符边界
    if gray_context is not None:
        gray, is_dark_mode = gray_context
        h, w = gray.shape
        r0 = max(0, min(h - 1, int(math.floor(y0 * h))))
        r1 = max(r0 + 1, min(h, int(math.ceil(y1 * h))))
        strip = gray[r0:r1, :]

        # 浅色纸面屏蔽纸外深黑桌面列，避免把黑桌面边缘算成行首/行尾
        c_min = 0
        c_max = w
        if (not is_dark_mode) and pb is not None:
            c_min = max(0, int(math.floor(pb.x * w)))
            c_max = min(w, int(math.ceil(pb.x2 * w)))
            if c_max - c_min < 8:
                c_min, c_max = 0, w

        valid_strip = strip[:, c_min:c_max]
        if valid_strip.size > 0:
            if is_dark_mode:
                bg = float(np.percentile(valid_strip, 35))
                diff = np.clip(valid_strip - bg, 0.0, 255.0)
            else:
                bg = float(np.percentile(valid_strip, 78))
                diff = np.clip(bg - valid_strip, 0.0, 255.0)

            p97 = float(np.percentile(diff, 97))
            if p97 >= 16.0:
                thresh = max(18.0, min(46.0, p97 * 0.40 + 12.0))
                ink_strip = (diff > thresh).astype(np.float32)
                col_counts = ink_strip.sum(axis=0)
                min_px = max(1.0, min(2.0, (r1 - r0) * 0.06))
                active_cols = np.where(col_counts >= min_px)[0]
                if active_cols.size >= 4:
                    # 去除孤立 1~2px 宽度且远离相邻字符的噪点段
                    filtered = _filter_isolated_1d_cols(active_cols, max_noise_width=2, neighbor_gap=20)
                    if filtered.size >= 4:
                        line_x0 = (c_min + int(filtered[0])) / float(w)
                        line_x1 = (c_min + int(filtered[-1]) + 1) / float(w)
                        return (max(0.0, line_x0), min(1.0, line_x1))

    # 无原图字节或条带无信号时，回退用 analysis.ink_grid 对应行投影
    if analysis.ink_grid and analysis.ink_grid[0]:
        grid = np.asarray(analysis.ink_grid, dtype=np.float32)
        if grid.ndim == 2 and grid.shape[0] >= 2 and grid.shape[1] >= 2:
            gh, gw = grid.shape
            gr0 = max(0, min(gh - 1, int(math.floor(y0 * gh))))
            gr1 = max(gr0 + 1, min(gh, int(math.ceil(y1 * gh))))
            col_proj = grid[gr0:gr1, :].mean(axis=0)
            active = np.where(col_proj > 0.02)[0]
            if active.size >= 2:
                return (float(active[0]) / gw, float(active[-1] + 1) / gw)

    return None


def _filter_isolated_1d_cols(
    active_cols: np.ndarray,
    *,
    max_noise_width: int = 2,
    neighbor_gap: int = 20,
) -> np.ndarray:
    """过滤 1D 活跃列索引中孤立 1~2px 噪点，保留正常字符笔画与单词。"""
    if active_cols.size <= 3:
        return active_cols

    # 将连续活跃列合并为段 (start, end)
    segments: list[tuple[int, int]] = []
    seg_start = int(active_cols[0])
    seg_end = seg_start
    for val in active_cols[1:]:
        v = int(val)
        if v <= seg_end + 1:
            seg_end = v
        else:
            segments.append((seg_start, seg_end))
            seg_start = seg_end = v
    segments.append((seg_start, seg_end))

    kept: list[int] = []
    for i, (s, e) in enumerate(segments):
        width = e - s + 1
        near_prev = i > 0 and (s - segments[i - 1][1]) <= neighbor_gap
        near_next = i + 1 < len(segments) and (segments[i + 1][0] - e) <= neighbor_gap
        if width > max_noise_width or near_prev or near_next:
            kept.extend(range(s, e + 1))

    return np.asarray(kept, dtype=int) if kept else active_cols


def calibrate_anchor_by_line_text(
    anchor: Rect,
    line_text: str,
    quote: str,
    analysis: ImageAnalysis,
    *,
    image_bytes: bytes | None = None,
    cloze_quote: str = "",
    cloze_box: Rect | None = None,
    gray_context: tuple[np.ndarray, bool] | None = None,
) -> tuple[Rect, Rect | None]:
    """V1.8.1 行内文字比例反推精准校准（宁宽勿偏，彻底根治长句偏左错圈）。

    原理：
    - Step A：在 anchor 对应纵坐标带内对真实像素（或 ink_grid）做列墨迹投影，得整行起止 [line_x0, line_x1]；
    - Step B：按字符视觉宽权重在 line_text 中定位 quote 的相对比例 [r0, r1]，反推整行内精准水平区间；
    - Step C：左右加宽裕安全余量（宁可略宽绝不偏漏）；未命中时保留原 anchor 并温和外扩 +0.014；
    - Step D：同步按 cloze_quote（或 quote）在校准后的行区间内计算词级精准 cloze_box。
    """
    cleaned_line = sanitize_line_text(line_text)
    cleaned_quote = sanitize_quote(quote)
    cleaned_cloze_q = sanitize_quote(cloze_quote, max_len=28)

    if gray_context is None and image_bytes:
        gray_context = _decode_gray_for_calibration(image_bytes)

    line_span = _detect_line_horizontal_span(anchor, analysis, gray_context=gray_context)
    calibrated_anchor = anchor
    calibrated_cloze = cloze_box
    anchor_was_calibrated = False

    if (
        line_span is not None
        and cleaned_line
        and cleaned_quote
        and len(cleaned_line) >= len(cleaned_quote) + 4
        and (line_span[1] - line_span[0]) >= 0.16
    ):
        line_x0, line_x1 = line_span
        line_w = line_x1 - line_x0
        prefer_r = max(0.0, min(1.0, (anchor.cx - line_x0) / max(1e-6, line_w)))
        ratio = _locate_substring_visual_ratio(cleaned_line, cleaned_quote, prefer_ratio=prefer_r)

        if ratio is not None:
            r0, r1 = ratio
            calc_x0 = line_x0 + r0 * line_w
            calc_x1 = line_x0 + r1 * line_w
            span_w = max(0.02, calc_x1 - calc_x0)
            # 宁宽勿偏：左右各留宽裕安全余量，确保红圈/下划线稳稳包住整个问题词组
            pad = max(0.015, min(0.030, span_w * 0.16))
            target_x0 = max(0.01, max(line_x0 - 0.012, calc_x0 - pad))
            target_x1 = min(0.99, min(line_x1 + 0.012, calc_x1 + pad))
            calibrated_anchor = Rect(
                target_x0,
                anchor.y,
                max(0.035, target_x1 - target_x0),
                anchor.h,
            ).clamped(0.01)
            anchor_was_calibrated = True

            # Step D：同步校准词级精准 cloze_box（优先 cloze_quote，否则从 quote 定位）
            cloze_target = cleaned_cloze_q or cleaned_quote
            cloze_ratio = _locate_substring_visual_ratio(
                cleaned_line,
                cloze_target,
                prefer_ratio=0.5 * (r0 + r1),
            )
            if cloze_ratio is not None:
                cr0, cr1 = cloze_ratio
                cx0 = max(0.01, line_x0 + cr0 * line_w - 0.008)
                cx1 = min(0.99, line_x0 + cr1 * line_w + 0.008)
                cw = max(0.035, min(0.22, cx1 - cx0))
                ch = min(calibrated_anchor.h, 0.048)
                cy = calibrated_anchor.y + max(0.0, (calibrated_anchor.h - ch) * 0.5)
                calibrated_cloze = Rect(cx0, cy, cw, ch).clamped(0.01)

    if not anchor_was_calibrated:
        # 未能从整行原文匹配时：保留原 anchor 并左右各温和放宽 +0.014（宁宽勿漏）
        calibrated_anchor = Rect(
            anchor.x - 0.014,
            anchor.y,
            anchor.w + 0.028,
            anchor.h,
        ).clamped(0.01)

    # 若原 cloze_box 与校准后 anchor 错位无交集（或缺失），从校准后 anchor 自动派生紧凑词框
    if calibrated_cloze is None:
        calibrated_cloze = derive_compact_cloze_box(calibrated_anchor)
    else:
        has_overlap = not (
            calibrated_cloze.x2 <= calibrated_anchor.x
            or calibrated_anchor.x2 <= calibrated_cloze.x
            or calibrated_cloze.y2 <= calibrated_anchor.y
            or calibrated_anchor.y2 <= calibrated_cloze.y
        )
        if not has_overlap:
            calibrated_cloze = derive_compact_cloze_box(calibrated_anchor)

    return calibrated_anchor, calibrated_cloze


_SINGLE_LINE_BRACKET_FALLBACK: dict[str, str] = {
    "correction": "circle",
    "supplement": "underline",
    "inspiration": "wavy",
    "encouragement": "underline",
}


def map_local_ocr_lines_to_page(
    local_lines: list[OcrLine],
    crop_box: Rect,
) -> list[OcrLine]:
    """将局部裁剪子图上提取的 OCR 行与词矩形精准映射回整页归一化坐标系。"""
    if not local_lines:
        return []
    norm_crop = normalize_crop_box(crop_box)
    mapped: list[OcrLine] = []
    for ln in local_lines:
        page_words: list[OcrWord] = []
        for w in ln.words:
            px = norm_crop.x + w.rect.x * norm_crop.w
            py = norm_crop.y + w.rect.y * norm_crop.h
            pw = max(0.002, w.rect.w * norm_crop.w)
            ph = max(0.004, w.rect.h * norm_crop.h)
            page_words.append(
                OcrWord(
                    text=w.text,
                    rect=Rect(round(px, 4), round(py, 4), round(pw, 4), round(ph, 4)),
                )
            )
        lx = norm_crop.x + ln.rect.x * norm_crop.w
        ly = norm_crop.y + ln.rect.y * norm_crop.h
        lw = max(0.004, ln.rect.w * norm_crop.w)
        lh = max(0.006, ln.rect.h * norm_crop.h)
        mapped.append(
            OcrLine(
                index=ln.index,
                text=ln.text,
                rect=Rect(round(lx, 4), round(ly, 4), round(lw, 4), round(lh, 4)),
                words=page_words,
            )
        )
    return mapped


def format_ocr_lines_prompt_block(ocr_lines: list[OcrLine] | None, max_lines: int = 45) -> str:
    """将本地高精度 OCR 行列表格式化为供多模态模型精准锁行的编号文本参考块。"""
    if not ocr_lines:
        return ""
    rows = [f"L{ln.index}: {ln.text}" for ln in ocr_lines[:max_lines] if ln.text.strip()]
    if not rows:
        return ""
    return (
        "\n【本地高精度 OCR 提取的页面文本行（行号精确对应图片从上到下）】\n"
        + "\n".join(rows)
        + "\n"
    )


def _normalize_ocr_token(raw: str) -> str:
    """将英文词或中文字符归一化为小写无首尾标点形式。"""
    return re.sub(r"^[^A-Za-z0-9\u4e00-\u9fff]+|[^A-Za-z0-9\u4e00-\u9fff]+$", "", (raw or "").strip().lower())


def _tokenize_quote_for_ocr(text: str) -> list[str]:
    """将待匹配短语拆为适合 OCR 匹配的词元列表（英文按单词，中文按单字）。"""
    tokens: list[str] = []
    for match in re.finditer(r"[A-Za-z0-9']+|\d+|[\u4e00-\u9fff]", (text or "").lower()):
        tok = match.group(0).strip("'")
        if tok:
            tokens.append(tok)
    return tokens


def _word_similarity(a: str, b: str) -> float:
    """计算两个归一化词元之间的相似度（容忍 OCR 偶发单字母误识）。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) <= 2 or len(b) <= 2:
        # 极短词（如 it / is / go / up / of）防止误把不同两字母词当同类
        if a in b or b in a:
            return 0.72 if abs(len(a) - len(b)) <= 1 else 0.35
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _expand_ocr_line_units(line: OcrLine) -> list[tuple[str, Rect]]:
    """把 OcrLine.words 展开为可逐词/逐字匹配的 (norm_token, rect) 序列，兼容中英混排。"""
    units: list[tuple[str, Rect]] = []
    for w in line.words:
        sub_tokens = _tokenize_quote_for_ocr(w.text)
        if not sub_tokens:
            continue
        if len(sub_tokens) == 1:
            units.append((sub_tokens[0], w.rect))
            continue
        # 若一个 OcrWord 包含多个汉字或标点黏连词，按视觉宽比例切分近似子框
        prefix = _build_visual_prefix_widths("".join(sub_tokens))
        total = max(1e-6, prefix[-1])
        pos = 0
        for st in sub_tokens:
            s_r = prefix[pos] / total
            e_r = prefix[pos + len(st)] / total
            pos += len(st)
            sub_rect = Rect(
                round(w.rect.x + s_r * w.rect.w, 4),
                w.rect.y,
                round(max(0.002, (e_r - s_r) * w.rect.w), 4),
                w.rect.h,
            )
            units.append((st, sub_rect))
    return units


def _match_quote_in_ocr_line(
    line: OcrLine,
    quote_tokens: list[str],
    prefer_cx: float | None = None,
) -> tuple[float, Rect] | None:
    """在单条 OcrLine 内搜索与 quote_tokens 最佳匹配的连续词窗口，返回 (score, union_rect)。"""
    if not quote_tokens or not line.words:
        return None
    units = _expand_ocr_line_units(line)
    if not units:
        return None

    m = len(quote_tokens)
    u_len = len(units)
    best_score = 0.0
    best_rect: Rect | None = None

    min_win = max(1, m - 1) if m >= 3 else m
    max_win = min(u_len, m + 1)

    for win in range(min_win, max_win + 1):
        for s in range(0, u_len - win + 1):
            window = units[s : s + win]
            win_tokens = [tok for tok, _ in window]

            # 1. 有序贪心对齐计算词元平均相似度 + 覆盖率
            matched_sims: list[float] = []
            used_j = -1
            for qt in quote_tokens:
                best_j = -1
                best_sim = 0.0
                for j in range(used_j + 1, win):
                    sim = _word_similarity(qt, win_tokens[j])
                    if sim > best_sim:
                        best_sim = sim
                        best_j = j
                if best_j != -1 and best_sim >= 0.60:
                    matched_sims.append(best_sim)
                    used_j = best_j
                else:
                    matched_sims.append(0.0)

            avg_sim = sum(matched_sims) / float(m)
            hit_ratio = sum(1 for v in matched_sims if v >= 0.65) / float(m)
            # 2. 拼接整体字符串相似度作为辅助校验，抑制跨词错拼
            seq_sim = difflib.SequenceMatcher(
                None, " ".join(quote_tokens), " ".join(win_tokens)
            ).ratio()
            length_pen = abs(win - m) * 0.06
            score = avg_sim * 0.55 + hit_ratio * 0.25 + seq_sim * 0.20 - length_pen

            # 若整词完全一致，确保满分
            if win_tokens == quote_tokens:
                score = 1.0

            if score < 0.55:
                continue

            rx0 = min(r.x for _, r in window)
            ry0 = min(r.y for _, r in window)
            rx1 = max(r.x2 for _, r in window)
            ry1 = max(r.y2 for _, r in window)
            rect = Rect(
                round(rx0, 4),
                round(ry0, 4),
                round(max(0.006, rx1 - rx0), 4),
                round(max(0.008, ry1 - ry0), 4),
            )
            # 同分时略偏好靠近原模型中心的位置（处理同一行重复出现的相同词）
            tie_bonus = 0.0
            if prefer_cx is not None:
                tie_bonus = max(0.0, 0.025 * (1.0 - min(1.0, abs(rect.cx - prefer_cx) * 2.0)))

            if score + tie_bonus > best_score:
                best_score = score + tie_bonus
                best_rect = rect

    if best_rect is None:
        return None
    return (min(1.0, best_score), best_rect)


def _extract_core_cloze_tokens(cloze_quote: str, quote: str) -> list[str]:
    """提取用于词级挖空的 1~2 个核心词元。"""
    cq_tokens = _tokenize_quote_for_ocr(cloze_quote)
    if cq_tokens:
        return cq_tokens[:3]
    q_tokens = _tokenize_quote_for_ocr(quote)
    if len(q_tokens) <= 2:
        return q_tokens
    # 去掉常见虚词保留最核心的 2 个实词
    stop_words = {"the", "a", "an", "of", "to", "in", "on", "at", "and", "or", "but", "for"}
    content = [t for t in q_tokens if t not in stop_words]
    return (content or q_tokens)[-2:]


def ground_annotation_anchor(
    anchor: Rect,
    line_text: str,
    quote: str,
    cloze_quote: str = "",
    line_index: int | None = None,
    ocr_lines: list[OcrLine] | None = None,
    image_bytes: bytes | None = None,
    ink_grid: list[list[float]] | None = None,
    paper_bounds: Rect | None = None,
    *,
    analysis: ImageAnalysis | None = None,
    cloze_box: Rect | None = None,
    gray_context: tuple[np.ndarray, bool] | None = None,
) -> tuple[Rect, Rect | None]:
    """V1.9.0 三层终极精准锚定引擎（Layer 1 词级 OCR -> Layer 2 行级 OCR -> Layer 3 像素投影兜底）。"""
    cleaned_line = sanitize_line_text(line_text)
    cleaned_quote = sanitize_quote(quote)
    cleaned_cloze_q = sanitize_quote(cloze_quote, max_len=28)

    parsed_line_idx: int | None = None
    if line_index is not None and not isinstance(line_index, bool):
        try:
            idx_val = int(line_index)
            if idx_val >= 0:
                parsed_line_idx = idx_val
        except (TypeError, ValueError):
            parsed_line_idx = None

    # ── Layer 1：词级 OCR 精准匹配（100% 锁行锁词，杜绝串行与偏词）──
    if ocr_lines and cleaned_quote:
        quote_tokens = _tokenize_quote_for_ocr(cleaned_quote)
        if quote_tokens:
            best_total = 0.0
            best_raw_score = 0.0
            best_line: OcrLine | None = None
            best_union: Rect | None = None

            for ln in ocr_lines:
                matched = _match_quote_in_ocr_line(ln, quote_tokens, prefer_cx=anchor.cx)
                if matched is None:
                    continue
                raw_score, union_rect = matched
                bonus = 0.0
                if parsed_line_idx is not None:
                    if ln.index == parsed_line_idx:
                        bonus += 0.14
                    elif abs(ln.index - parsed_line_idx) == 1:
                        bonus += 0.06
                # 若整行文本也与 line_text 吻合，额外给高置信加分（完美区分多行重复短语）
                if cleaned_line:
                    line_sim = difflib.SequenceMatcher(
                        None, cleaned_line.lower(), ln.text.lower()
                    ).ratio()
                    if line_sim >= 0.55:
                        bonus += 0.12 * line_sim
                # 轻度参考原模型纵坐标距离，打破完全同句重复的平局
                y_dist = abs(ln.rect.cy - anchor.cy)
                if y_dist <= 0.12:
                    bonus += 0.04 * (1.0 - y_dist / 0.12)

                total = raw_score + bonus
                if total > best_total:
                    best_total = total
                    best_raw_score = raw_score
                    best_line = ln
                    best_union = union_rect

            if best_line is not None and best_union is not None and best_raw_score >= 0.62:
                pad_x = max(0.008, min(0.018, best_union.w * 0.08))
                pad_y = max(0.004, best_union.h * 0.14)
                grounded_anchor = Rect(
                    best_union.x - pad_x,
                    best_union.y - pad_y,
                    best_union.w + 2.0 * pad_x,
                    best_union.h + 2.0 * pad_y,
                ).clamped(0.01)

                # 同步在命中行做词级 OCR 匹配直出精准紧凑 cloze_box
                grounded_cloze: Rect | None = None
                cloze_tokens = _extract_core_cloze_tokens(cleaned_cloze_q, cleaned_quote)
                if cloze_tokens:
                    c_match = _match_quote_in_ocr_line(
                        best_line, cloze_tokens, prefer_cx=best_union.cx
                    )
                    if c_match is not None and c_match[0] >= 0.62:
                        cr = c_match[1]
                        grounded_cloze = Rect(
                            cr.x - 0.004,
                            cr.y - 0.003,
                            min(0.22, cr.w + 0.008),
                            min(0.055, cr.h + 0.006),
                        ).clamped(0.01)
                if grounded_cloze is None:
                    grounded_cloze = derive_compact_cloze_box(grounded_anchor)
                return grounded_anchor, grounded_cloze

    # ── Layer 2：行级 OCR 精准锁行 + 字符视觉宽比例定 X ──
    if ocr_lines:
        target_ocr_line: OcrLine | None = None
        if cleaned_line:
            best_lsim = 0.0
            for ln in ocr_lines:
                lsim = difflib.SequenceMatcher(
                    None, cleaned_line.lower(), ln.text.lower()
                ).ratio()
                if parsed_line_idx is not None and ln.index == parsed_line_idx:
                    lsim += 0.10
                if lsim > best_lsim:
                    best_lsim = lsim
                    target_ocr_line = ln
            if best_lsim < 0.55:
                target_ocr_line = None

        if target_ocr_line is None and parsed_line_idx is not None:
            for ln in ocr_lines:
                if ln.index == parsed_line_idx:
                    target_ocr_line = ln
                    break

        if target_ocr_line is not None:
            line_r = target_ocr_line.rect
            ref_text = target_ocr_line.text or cleaned_line
            ratio = (
                _locate_substring_visual_ratio(
                    ref_text,
                    cleaned_quote,
                    prefer_ratio=max(0.0, min(1.0, (anchor.cx - line_r.x) / max(1e-6, line_r.w))),
                )
                if cleaned_quote
                else None
            )
            if ratio is not None:
                r0, r1 = ratio
                cx0 = line_r.x + r0 * line_r.w
                cx1 = line_r.x + r1 * line_r.w
                pad_x = max(0.012, min(0.024, (cx1 - cx0) * 0.14))
                pad_y = max(0.004, line_r.h * 0.14)
                grounded_anchor = Rect(
                    max(line_r.x - 0.01, cx0 - pad_x),
                    line_r.y - pad_y,
                    max(0.035, min(line_r.x2 + 0.01, cx1 + pad_x) - max(line_r.x - 0.01, cx0 - pad_x)),
                    line_r.h + 2.0 * pad_y,
                ).clamped(0.01)

                cloze_target = cleaned_cloze_q or cleaned_quote
                c_ratio = _locate_substring_visual_ratio(
                    ref_text, cloze_target, prefer_ratio=0.5 * (r0 + r1)
                )
                if c_ratio is not None:
                    ccx0 = max(0.01, line_r.x + c_ratio[0] * line_r.w - 0.006)
                    ccx1 = min(0.99, line_r.x + c_ratio[1] * line_r.w + 0.006)
                    grounded_cloze = Rect(
                        ccx0,
                        line_r.y,
                        max(0.035, min(0.22, ccx1 - ccx0)),
                        min(0.052, line_r.h),
                    ).clamped(0.01)
                else:
                    grounded_cloze = derive_compact_cloze_box(grounded_anchor)
                return grounded_anchor, grounded_cloze

            # 至少用精确 OCR 行锁死 y 坐标，避免上下串行
            anchor = Rect(anchor.x, line_r.y, anchor.w, max(anchor.h, line_r.h)).clamped(0.01)

    # ── Layer 3：无 OCR 命中时无缝回退 V1.8.1 像素投影校准 ──
    fallback_analysis = analysis or ImageAnalysis(
        image_id="ocr-fallback",
        width=1000,
        height=1000,
        ink_grid=ink_grid or [],
        content_regions=[],
        paper_bounds=paper_bounds,
    )
    return calibrate_anchor_by_line_text(
        anchor,
        cleaned_line,
        cleaned_quote,
        fallback_analysis,
        image_bytes=image_bytes,
        cloze_quote=cleaned_cloze_q,
        cloze_box=cloze_box,
        gray_context=gray_context,
    )


_DEFAULT_CLOZE_HINT_BY_CATEGORY: dict[str, str] = {
    "correction": "易错词",
    "supplement": "核心表达",
    "encouragement": "亮点词组",
    "inspiration": "关键概念",
}


def sanitize_cloze_hint(
    raw_hint: Any,
    *,
    category: str = "supplement",
    max_len: int = 8,
) -> str:
    """清洗词级挖空短提示（<=8 字），缺省时按批注类别给出贴切短提示。"""
    collapsed = re.sub(r"\s+", " ", str(raw_hint or "").strip()).strip("\"'“”[]【】")
    if not collapsed:
        collapsed = _DEFAULT_CLOZE_HINT_BY_CATEGORY.get(category, "点击揭晓")
    if len(collapsed) > max_len:
        collapsed = collapsed[:max_len].strip()
    return collapsed


def derive_compact_cloze_box(anchor: Rect) -> Rect:
    """当模型未提供 cloze_box_2d 时，从 anchor 内收紧派生一个词级紧凑挖空框（绝不盖整行）。"""
    cw = min(anchor.w, max(0.055, min(0.14, anchor.w * 0.52)))
    ch = min(anchor.h, max(0.024, min(0.040, anchor.h * 0.85)))
    cx = anchor.x + max(0.0, (anchor.w - cw) * 0.35)
    cy = anchor.y + max(0.0, (anchor.h - ch) * 0.5)
    return Rect(cx, cy, cw, ch).clamped(0.01)


def avoid_existing_outside_boxes(
    new_items: list[AnnotationItem],
    existing_annotations: list[AnnotationItem] | None,
    min_gap: float = 0.018,
) -> list[AnnotationItem]:
    """当局部精批的新批注排在图外右侧时，确保与画布上已有的图外批注框零重叠。"""
    if not new_items or not existing_annotations:
        return list(new_items)

    occupied = [
        item.box for item in existing_annotations if getattr(item, "visible", True)
    ]
    if not occupied:
        return list(new_items)

    def _overlaps(a: Rect, b: Rect, pad: float) -> bool:
        return not (
            a.x2 + pad <= b.x
            or b.x2 + pad <= a.x
            or a.y2 + pad <= b.y
            or b.y2 + pad <= a.y
        )

    from dataclasses import replace as _replace

    adjusted: list[AnnotationItem] = []
    for item in new_items:
        box = item.box
        is_outside = box.x >= 0.98 or box.x2 <= 0.02
        if (not is_outside) or not any(_overlaps(box, ob, min_gap * 0.5) for ob in occupied):
            occupied.append(box)
            adjusted.append(item)
            continue

        # 围绕原期望 y 上下交替寻找最近无重叠空位（支持左右双侧与底部自然延伸）
        placed_box = box
        found = False
        for step in range(1, 56):
            for sign in (1.0, -1.0):
                ny = box.y + sign * step * 0.030
                if ny < -0.18 or ny + box.h > 2.35:
                    continue
                cand = Rect(box.x, round(ny, 4), box.w, box.h)
                if not any(_overlaps(cand, ob, min_gap * 0.5) for ob in occupied):
                    placed_box = cand
                    found = True
                    break
            if found:
                break
        if not found:
            same_side = [
                ob for ob in occupied
                if (ob.x >= 0.95 if box.x >= 0.98 else ob.x2 <= 0.05)
            ]
            max_y2 = max((ob.y2 for ob in same_side), default=0.05)
            placed_box = Rect(
                box.x, round(min(2.35 - box.h, max_y2 + min_gap), 4), box.w, box.h
            )

        occupied.append(placed_box)
        adjusted.append(_replace(item, box=placed_box))
    return adjusted


def normalize_crop_box(crop_box: Rect) -> Rect:
    """规范化用户框选区域，确保坐标位于 [0, 1] 且宽高不小于安全下限。"""
    x = max(0.0, min(0.96, float(crop_box.x)))
    y = max(0.0, min(0.96, float(crop_box.y)))
    w = max(0.04, min(1.0 - x, float(crop_box.w)))
    h = max(0.04, min(1.0 - y, float(crop_box.h)))
    return Rect(round(x, 4), round(y, 4), round(w, 4), round(h, 4))


def prepare_full_image_base64(
    image_bytes: bytes,
    max_side: int = 1440,
    quality: int = 88,
) -> str:
    """按 EXIF 方向校正后等比缩放到长边 <= 1440px，转为高清清晰 JPEG 并编码 base64。"""
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        w, h = img.size
        longest = max(w, h)
        if longest > max_side:
            scale = max_side / float(longest)
            new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
            img = img.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def prepare_cropped_image_base64(
    image_bytes: bytes,
    crop_box: Rect,
    max_side: int = 1440,
    quality: int = 90,
) -> str:
    """按 EXIF 方向校正后精确裁剪局部高清子图，缩放长边 <= 1440px 并转高清 JPEG base64。"""
    norm_crop = normalize_crop_box(crop_box)
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        w, h = img.size
        left = max(0, min(w - 2, int(math.floor(norm_crop.x * w))))
        top = max(0, min(h - 2, int(math.floor(norm_crop.y * h))))
        right = max(left + 2, min(w, int(math.ceil(norm_crop.x2 * w))))
        bottom = max(top + 2, min(h, int(math.ceil(norm_crop.y2 * h))))

        cropped = img.crop((left, top, right, bottom))
        cw, ch = cropped.size
        longest = max(cw, ch)
        if longest > max_side:
            scale = max_side / float(longest)
            new_size = (max(1, int(round(cw * scale))), max(1, int(round(ch * scale))))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        cropped.save(buf, format="JPEG", quality=quality, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def build_ink_grid_with_occupied(
    ink_grid: list[list[float]],
    existing_annotations: list[AnnotationItem] | None,
    pad: float = 0.012,
) -> list[list[float]]:
    """复制 ink_grid 并将画布上已有批注框对应网格标记为 0.95 高占区，避免新精批压住旧框。"""
    if not ink_grid or not ink_grid[0]:
        grid = [[0.0] * 48 for _ in range(64)]
    else:
        grid = [list(row) for row in ink_grid]

    if not existing_annotations:
        return grid

    rows = len(grid)
    cols = len(grid[0])
    for item in existing_annotations:
        if not getattr(item, "visible", True):
            continue
        bx0 = max(0.0, item.box.x - pad)
        by0 = max(0.0, item.box.y - pad)
        bx1 = min(1.0, item.box.x2 + pad)
        by1 = min(1.0, item.box.y2 + pad)
        c0 = max(0, min(cols - 1, int(math.floor(bx0 * cols))))
        c1 = max(c0 + 1, min(cols, int(math.ceil(bx1 * cols))))
        r0 = max(0, min(rows - 1, int(math.floor(by0 * rows))))
        r1 = max(r0 + 1, min(rows, int(math.ceil(by1 * rows))))
        for r in range(r0, r1):
            row_ref = grid[r]
            for c in range(c0, c1):
                if row_ref[c] < 0.95:
                    row_ref[c] = 0.95
    return grid


def parse_vision_payload(raw_text: str) -> tuple[str, list[dict[str, Any]]]:
    """容错清洗并解析视觉模型返回的 JSON，同时提取顶层 page_summary 与 annotations 数组。"""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise RuntimeError("模型返回了空响应，无法解析批注内容。")

    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    if fenced:
        cleaned = fenced.group(1).strip()

    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        obj_match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if not obj_match:
            raise RuntimeError("模型返回内容不是合法 JSON 格式，请重试。")
        try:
            payload = json.loads(obj_match.group(1))
        except json.JSONDecodeError as exc:
            raise RuntimeError("模型返回的 JSON 格式解析失败，请重试。") from exc

    page_summary = ""
    if isinstance(payload, dict):
        page_summary = sanitize_page_summary(payload.get("page_summary"))
        items = payload.get("annotations")
    elif isinstance(payload, list):
        items = payload
    else:
        items = None

    if not isinstance(items, list):
        raise RuntimeError("模型返回 JSON 缺少 annotations 列表。")

    return page_summary, [item for item in items if isinstance(item, dict)]


def parse_annotations_json(raw_text: str) -> list[dict[str, Any]]:
    """容错清洗并解析视觉模型返回的 JSON 批注数组（向后兼容旧接口）。"""
    _, items = parse_vision_payload(raw_text)
    return items


def box2d_to_page_rect(box_2d: Any, paper_bounds: Rect | None) -> Rect | None:
    """将整页坐标 [ymin, xmin, ymax, xmax]（0~1000）安全转换为归一化 Rect 并裁剪进纸面。"""
    if not isinstance(box_2d, (list, tuple)) or len(box_2d) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = (float(v) for v in box_2d)
    except (TypeError, ValueError):
        return None

    scale = 1.0 if max(abs(ymin), abs(xmin), abs(ymax), abs(xmax)) <= 1.0 else 1000.0
    y0 = max(0.0, min(1.0, ymin / scale))
    x0 = max(0.0, min(1.0, xmin / scale))
    y1 = max(0.0, min(1.0, ymax / scale))
    x1 = max(0.0, min(1.0, xmax / scale))
    if y1 <= y0 + 0.002 or x1 <= x0 + 0.002:
        return None

    if paper_bounds is not None:
        pb = paper_bounds.clamped(0.01)
        ix0 = max(x0, pb.x)
        iy0 = max(y0, pb.y)
        ix1 = min(x1, pb.x2)
        iy1 = min(y1, pb.y2)
        orig_area = max(1e-6, (x1 - x0) * (y1 - y0))
        inter_area = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
        if inter_area / orig_area < 0.25:
            return None
        x0, y0, x1, y1 = ix0, iy0, ix1, iy1

    w = max(0.03, min(0.65, x1 - x0))
    h = max(0.022, min(0.35, y1 - y0))
    return Rect(x0, y0, w, h).clamped(0.02)


def map_local_box2d_to_page_rect(
    box_2d: Any,
    crop_box: Rect,
    paper_bounds: Rect | None = None,
) -> Rect | None:
    """将局部子图坐标 [ymin, xmin, ymax, xmax]（0~1000）精准逆映射回整页归一化坐标系。"""
    if not isinstance(box_2d, (list, tuple)) or len(box_2d) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = (float(v) for v in box_2d)
    except (TypeError, ValueError):
        return None

    scale = 1.0 if max(abs(ymin), abs(xmin), abs(ymax), abs(xmax)) <= 1.0 else 1000.0
    ly0 = max(0.0, min(1.0, ymin / scale))
    lx0 = max(0.0, min(1.0, xmin / scale))
    ly1 = max(0.0, min(1.0, ymax / scale))
    lx1 = max(0.0, min(1.0, xmax / scale))
    if ly1 <= ly0 + 0.002 or lx1 <= lx0 + 0.002:
        return None

    norm_crop = normalize_crop_box(crop_box)
    page_x = norm_crop.x + lx0 * norm_crop.w
    page_y = norm_crop.y + ly0 * norm_crop.h
    page_w = max(0.025, (lx1 - lx0) * norm_crop.w)
    page_h = max(0.02, (ly1 - ly0) * norm_crop.h)

    rect = Rect(page_x, page_y, page_w, page_h).clamped(0.015)
    if paper_bounds is not None:
        pb = paper_bounds.clamped(0.01)
        x = max(pb.x, min(rect.x, pb.x2 - min(rect.w, pb.w)))
        y = max(pb.y, min(rect.y, pb.y2 - min(rect.h, pb.h)))
        w = min(rect.w, pb.x2 - x)
        h = min(rect.h, pb.y2 - y)
        rect = Rect(round(x, 4), round(y, 4), round(max(0.02, w), 4), round(max(0.02, h), 4))
    return rect


def build_draft_annotations_from_raw(
    raw_items: list[dict[str, Any]],
    analysis: ImageAnalysis,
    *,
    source: str,
    crop_box: Rect | None = None,
    max_items: int = 6,
    id_prefix: str = "ann",
    image_bytes: bytes | None = None,
    ocr_lines: list[OcrLine] | None = None,
) -> list[AnnotationItem]:
    """将模型返回的原始批注列表规范化为 AnnotationItem 草稿列表，并执行三层 OCR 精准锚定与去丑规则。"""
    seed_src = f"{analysis.image_id or 'inkmate'}:{source}:{id_prefix}"
    seed_int = int.from_bytes(hashlib.sha256(seed_src.encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed_int)
    paper = analysis.paper_bounds
    gray_context = _decode_gray_for_calibration(image_bytes) if image_bytes else None

    draft_items: list[AnnotationItem] = []
    for raw in raw_items[:max_items]:
        text = str(raw.get("text", "")).strip()
        if not text:
            continue

        if crop_box is not None:
            anchor = map_local_box2d_to_page_rect(raw.get("box_2d"), crop_box, paper_bounds=paper)
        else:
            anchor = box2d_to_page_rect(raw.get("box_2d"), paper_bounds=paper)
        if anchor is None:
            continue

        # 解析词级精准挖空框（优先用模型给出的 cloze_box_2d，缺省时后续由校准器从 anchor 派生）
        raw_cloze_box2d = raw.get("cloze_box_2d")
        if raw_cloze_box2d is not None:
            if crop_box is not None:
                cloze_rect = map_local_box2d_to_page_rect(raw_cloze_box2d, crop_box, paper_bounds=paper)
            else:
                cloze_rect = box2d_to_page_rect(raw_cloze_box2d, paper_bounds=paper)
        else:
            cloze_rect = None
        if cloze_rect is not None and (cloze_rect.w > 0.24 or cloze_rect.h > 0.065):
            cloze_rect = Rect(
                cloze_rect.x,
                cloze_rect.y,
                min(cloze_rect.w, 0.22),
                min(cloze_rect.h, 0.055),
            ).clamped(0.01)

        line_text = sanitize_line_text(raw.get("line_text"))
        quote = sanitize_quote(raw.get("quote"))
        cloze_quote = sanitize_quote(raw.get("cloze_quote"), max_len=28)
        raw_line_index = raw.get("line_index")

        # V1.9.0 三层终极精准锚定（词级 OCR -> 行级 OCR -> 像素投影兜底）
        anchor, cloze_rect = ground_annotation_anchor(
            anchor=anchor,
            line_text=line_text,
            quote=quote,
            cloze_quote=cloze_quote,
            line_index=raw_line_index,
            ocr_lines=ocr_lines,
            image_bytes=image_bytes,
            ink_grid=analysis.ink_grid,
            paper_bounds=analysis.paper_bounds,
            analysis=analysis,
            cloze_box=cloze_rect,
            gray_context=gray_context,
        )

        category = str(raw.get("category", "supplement")).strip().lower()
        if category not in CATEGORY_META:
            category = "supplement"
        meta = CATEGORY_META[category]

        mark_type = str(raw.get("mark_type", "")).strip().lower()
        if mark_type not in VALID_MARK_TYPES:
            mark_type = str(meta["default_mark"])
        # 视觉去丑规则：单行短语（anchor.h < 0.075）禁用竖向 bracket 括号，自动替换为最自然单行标记
        if mark_type == "bracket" and anchor.h < 0.075:
            mark_type = _SINGLE_LINE_BRACKET_FALLBACK.get(category, "underline")

        rotation = round(rng.uniform(-2.0, 2.0), 2)
        if id_prefix == "reg":
            item_id = f"reg_{uuid.uuid4().hex[:6]}"
        else:
            item_id = f"{id_prefix}-{len(draft_items) + 1}"

        init_box = Rect(
            x=1.032,
            y=anchor.y,
            w=0.345,
            h=0.068,
        ).clamped_canvas()

        draft_items.append(
            AnnotationItem(
                id=item_id,
                category=category,
                color=meta["color"],
                text=text,
                anchor=anchor,
                box=init_box,
                visible=True,
                mark_type=mark_type,
                font_size=22,
                rotation=rotation,
                strokes=[],
                source=source,
                tags=sanitize_tags(raw.get("tags")),
                mastery="new",
                line_text=line_text,
                quote=quote,
                cloze_box=cloze_rect,
                cloze_hint=sanitize_cloze_hint(raw.get("cloze_hint"), category=category),
            )
        )
    return draft_items


def build_vision_prompt(
    paper_bounds: Rect | None,
    subject: str = "general",
    style: str = "gentle",
    custom_hint: str = "",
    ocr_lines: list[OcrLine] | None = None,
) -> str:
    """构造结合学科预设、批注风格、本地高精度 OCR 行号与学生特别关注的整页视觉批注提示词。"""
    _, subject_meta = get_subject_preset(subject)
    _, style_meta = get_style_preset(style)
    cleaned_hint = sanitize_custom_hint(custom_hint)
    ocr_block = format_ocr_lines_prompt_block(ocr_lines)

    paper_hint = ""
    if paper_bounds is not None:
        ymin = int(round(paper_bounds.y * 1000))
        xmin = int(round(paper_bounds.x * 1000))
        ymax = int(round(paper_bounds.y2 * 1000))
        xmax = int(round(paper_bounds.x2 * 1000))
        paper_hint = (
            f"\n- 参考有效纸面区域大约在 [ymin={ymin}, xmin={xmin}, ymax={ymax}, xmax={xmax}] 内部，"
            "所有 box_2d 请严格落在此纸面文字上。"
        )

    custom_hint_block = ""
    if cleaned_hint:
        custom_hint_block = (
            f"\n【学生本次特别关注要求】\n"
            f"- {cleaned_hint}\n"
            f"- 请在生成的四色批注中优先回应上述特别要求。"
        )

    return (
        "你是「墨伴 InkMate」学习批注助手。请结合高清图片和下方 OCR 行号（支持白纸黑字与黑底白字截图），输出 4~6 条精炼中文批注 JSON。\n"
        f"【学科（{subject_meta['label']}）】{subject_meta['prompt_focus']}\n"
        f"【风格（{style_meta['label']}）】{style_meta['prompt_tone']}"
        f"{custom_hint_block}"
        f"{ocr_block}\n"
        "【核心规范】\n"
        "1. 尽量覆盖四色：correction(红纠错)/supplement(蓝补充)/encouragement(绿鼓励)/inspiration(紫启发)，text 限 12~32 汉字。\n"
        "2. 精准锁行锁词（必填 line_index、line_text、quote 与 box_2d）：\n"
        "   - 若目标文字在上方 OCR 行中，必填对应行号整数 line_index（如 0、1、2；非 OCR 行填 -1）；\n"
        "   - 完整抄录整行原文 line_text（绝不省略前后词）；\n"
        "   - 从该行精准摘出要圈画的问题短语 quote（如 \"was most popular museum\" / \"it go up\" / \"stay same\" / \"It is increase\" / \"what was similar\"）；\n"
        "   - 再输出紧贴该 quote 的 box_2d [ymin,xmin,ymax,xmax]（0~1000 整数，宁可略宽绝不偏漏，严禁框选桌面或打孔）。\n"
        "3. 词级精准挖空：填写核心挖空词 cloze_quote（1~2 词）、词级 cloze_box_2d（仅框住核心词，绝不盖整行！）与 cloze_hint（<=8 字）。\n"
        "4. mark_type 仅限 circle/underline/wavy/check/bracket（单行短语请优先用 circle/underline/wavy，仅跨多行整段才用 bracket）；附 1~2 个简短标签 tags（<=10 字）与顶层 page_summary（<=18 字）。\n"
        "5. 仅输出纯 JSON：{\"page_summary\":\"...\",\"annotations\":[...]}，无额外文字。"
        f"{paper_hint}"
    )


def build_region_vision_prompt(
    subject: str = "general",
    style: str = "gentle",
    custom_hint: str = "",
    ocr_lines: list[OcrLine] | None = None,
) -> str:
    """构造面向局部放大裁剪子图的精简高准「框选精批」提示词（2~3 条深度批注）。"""
    _, subject_meta = get_subject_preset(subject)
    _, style_meta = get_style_preset(style)
    cleaned_hint = sanitize_custom_hint(custom_hint)
    ocr_block = format_ocr_lines_prompt_block(ocr_lines, max_lines=25)

    custom_hint_block = ""
    if cleaned_hint:
        custom_hint_block = f"\n【学生特别关注】{cleaned_hint}"

    return (
        "你是「墨伴 InkMate」。这是学生框选放大的笔记局部图，请结合图片与下方局部 OCR 行号输出 2~3 条深度中文精批 JSON。\n"
        f"【学科（{subject_meta['label']}）】{subject_meta['prompt_focus']}\n"
        f"【风格（{style_meta['label']}）】{style_meta['prompt_tone']}"
        f"{custom_hint_block}"
        f"{ocr_block}\n"
        "【规范】\n"
        "1. 优先给出 correction(红纠错) 与 supplement(蓝补充)/inspiration(紫启发)，text 限 14~34 汉字。\n"
        "2. 每条必填 line_index（对应上方局部 OCR 行号，无则填 -1）、整行原文 line_text、精确问题短语 quote 与当前局部图坐标系下的 box_2d [ymin,xmin,ymax,xmax]（0~1000 整数）。\n"
        "3. 填写核心挖空词 cloze_quote、词级挖空 cloze_box_2d（仅框核心 1~2 词）与 cloze_hint（<=8 字）、mark_type 与 tags。\n"
        "4. 仅输出纯 JSON：{\"annotations\":[...]}，无额外文字。"
    )


def build_followup_prompt(
    annotation_text: str,
    category: str,
    question: str,
    *,
    subject: str = "general",
    style: str = "gentle",
    history: list[dict[str, str]] | None = None,
) -> str:
    """构造单条批注「追问 AI」的教学解答提示词（融合最近最多 6 轮对话历史）。"""
    _, subject_meta = get_subject_preset(subject)
    _, style_meta = get_style_preset(style)
    cat_label = CATEGORY_META.get(category, {}).get("label", category or "批注")

    history_lines: list[str] = []
    if history:
        for turn in history[-MAX_FOLLOWUP_HISTORY:]:
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role", "user")).strip().lower()
            content = str(turn.get("text") or turn.get("content") or "").strip()
            if not content:
                continue
            speaker = "学生" if role == "user" else "墨伴"
            history_lines.append(f"- {speaker}：{content[:260]}")

    history_block = ""
    if history_lines:
        history_block = "\n【此前追问对话（最近轮次）】\n" + "\n".join(history_lines)

    return (
        "你是学习伴侣「墨伴 InkMate」，正在针对笔记上的一条批注为学生做一对一答疑。\n"
        f"【学科背景】{subject_meta['label']}（{subject_meta['prompt_focus']}）\n"
        f"【回复风格】{style_meta['label']}（{style_meta['prompt_tone']}）\n"
        f"【原批注类型】{cat_label}\n"
        f"【原批注内容】{annotation_text.strip()}"
        f"{history_block}\n"
        f"【学生最新追问】{question.strip()}\n"
        "【回答要求】\n"
        "1. 用清晰自然的中文直接作答，篇幅控制在 120~260 字，不要输出 JSON 或冗长套话。\n"
        "2. 先直击核心原因或结论，再给出 1 个具体例子/对比或解题步骤，帮助学生立刻搞懂。\n"
        "3. 如适合，末尾可附带 1 句简短自测小提示。"
    )
