"""墨伴 InkMate 离线 Mock 批注生成器（支持 V1.5 整页批注、局部框选精批与单条追问）。

用于在离线模式或未配置真实大模型 Key 时，基于真实笔记图像的纸面边界、去阴影墨迹网格
与文字内容块，按所选学科与批注风格生成覆盖四色语义（红纠错 / 蓝补充 / 绿鼓励 / 紫启发）
与 5 种手绘标记的逼真学习批注，并完整演示框选精批与单条追问闭环。
"""

from __future__ import annotations

import hashlib
import random
import re
import uuid
from dataclasses import replace

from app.config import CATEGORY_META
from app.core.ink.strokes import build_strokes_for_annotation
from app.core.layout.placement import layout_annotations
from app.core.models import AnnotationItem, ImageAnalysis, Rect
from app.services.annotator.base import (
    BaseAnnotator,
    avoid_existing_outside_boxes,
    build_ink_grid_with_occupied,
    derive_compact_cloze_box,
    get_style_preset,
    get_subject_preset,
    make_empty_usage,
    normalize_crop_box,
    sanitize_cloze_hint,
    sanitize_custom_hint,
    sanitize_line_text,
    sanitize_page_summary,
    sanitize_quote,
    sanitize_tags,
)

# 空白图或文字区域较少时的合理默认锚点（按页面阅读顺序均匀分布）
DEFAULT_ANCHORS: list[Rect] = [
    Rect(0.16, 0.14, 0.28, 0.060),
    Rect(0.20, 0.30, 0.30, 0.065),
    Rect(0.18, 0.47, 0.28, 0.060),
    Rect(0.22, 0.64, 0.30, 0.068),
    Rect(0.18, 0.80, 0.26, 0.060),
]

# 分学科页面一句话智能摘要（<=18 字，供左侧缩略图页卡显示）
SUBJECT_PAGE_SUMMARIES: dict[str, str] = {
    "general": "核心概念整理与边界条件复盘笔记",
    "english": "英语作文同义替换与阅读定位笔记",
    "math": "微积分符号核对与定理前提推导",
    "cs": "数据结构复杂度与边界防护笔记",
    "humanities": "核心术语辨析与三层答题框架",
}

# 分学科四色语义批注语料库（V1.8.1 补齐整行原文 line_text、原文 quote 与词级挖空 cloze_hint）
SUBJECT_MOCK_TEMPLATES: dict[str, list[dict[str, object]]] = {
    "general": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "这里前提条件写得偏略，代入结论前再核对一下边界条件",
            "font_size": 22,
            "tags": ["边界条件", "前提核对"],
            "line_text": "在套用该核心公式时，应先核对前提条件与适用范围。",
            "quote": "前提条件",
            "cloze_hint": "易漏前提",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "补充：这一核心概念可结合反例记忆，避免和相近定义混用",
            "font_size": 22,
            "tags": ["核心概念", "反例辨析"],
            "line_text": "本节重点梳理核心概念的内涵及其与相近定义的区分。",
            "quote": "核心概念",
            "cloze_hint": "核心定义",
        },
        {
            "category": "encouragement",
            "mark_type": "check",
            "text": "这段层次拆解非常清晰，重点词标注得很醒目，继续保持！",
            "font_size": 22,
            "tags": ["结构清晰"],
            "line_text": "通过层次拆解把复杂推导过程分为三步清晰呈现。",
            "quote": "层次拆解",
            "cloze_hint": "逻辑主线",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "想想看：如果把这里的前提放宽一档，原结论还成立吗？",
            "font_size": 22,
            "tags": ["举一反三", "条件放宽"],
            "line_text": "若将限制条件适当放宽，原结论是否仍然保持成立。",
            "quote": "原结论",
            "cloze_hint": "思考要点",
        },
        {
            "category": "supplement",
            "mark_type": "bracket",
            "text": "这段主干结论常出综合变式，建议和上一节例题放一起复盘",
            "font_size": 21,
            "tags": ["综合变式", "复盘重点"],
            "line_text": "综上可得本节主干结论，常与综合变式题联合考查。",
            "quote": "主干结论",
            "cloze_hint": "常考变式",
        },
    ],
    "english": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "主谓一致与时态需核对，这里改为过去分词或加三单 s 更地道",
            "font_size": 22,
            "tags": ["主谓一致", "时态"],
            "line_text": "The percentage of microwave and dishwasher also go up, what was similar.",
            "quote": "also go up",
            "cloze_hint": "易错时态",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "高级替换：very important 可换为 crucial / pivotal 提亮作文",
            "font_size": 22,
            "tags": ["同义替换", "高频词"],
            "line_text": "Modern technology plays a very important role in daily learning.",
            "quote": "very important",
            "cloze_hint": "可替换词",
        },
        {
            "category": "encouragement",
            "mark_type": "check",
            "text": "这段英语固定搭配与例句对照整理得很工整，阅读复习效率高！",
            "font_size": 22,
            "tags": ["固定搭配"],
            "line_text": "The experimental results should be consistent with the hypothesis.",
            "quote": "be consistent with",
            "cloze_hint": "固定搭配",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "试着把这句改写成倒装或强调句，迁移到四六级/考研作文开头？",
            "font_size": 22,
            "tags": ["高级句式", "议论文"],
            "line_text": "On the flip side, excessive screen time may reduce focus.",
            "quote": "On the flip side",
            "cloze_hint": "亮点句式",
        },
        {
            "category": "supplement",
            "mark_type": "bracket",
            "text": "阅读定位技巧：圈出转折词 however 后的主句，常藏选项同义替换",
            "font_size": 21,
            "tags": ["阅读定位", "同义替换"],
            "line_text": "However, subsequent studies challenged this conventional assumption.",
            "quote": "However",
            "cloze_hint": "转折信号",
        },
    ],
    "math": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "这里移项漏了负号，代入积分上下限和定义域前务必复核符号",
            "font_size": 22,
            "tags": ["符号易错", "定义域"],
            "line_text": "移项整理可得 F(x) = -f(x) + C，代入积分上下限求解。",
            "quote": "-f(x)",
            "cloze_hint": "易错符号",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "定理前提：须满足闭区间连续、开区间可导，画草图更好记",
            "font_size": 22,
            "tags": ["中值定理", "定理前提"],
            "line_text": "拉格朗日中值定理要求函数在闭区间连续且在开区间可导。",
            "quote": "闭区间连续",
            "cloze_hint": "定理前提",
        },
        {
            "category": "encouragement",
            "mark_type": "check",
            "text": "这一步等价代换与变量拆解非常稳，推导节奏很清晰！",
            "font_size": 22,
            "tags": ["等价代换"],
            "line_text": "当 x 趋近于 0 时，利用等价代换 sin(x) ~ x 快速化简极限。",
            "quote": "等价代换",
            "cloze_hint": "核心步骤",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "想想看：若矩阵不可逆或极限改为双侧趋近，这里的解法怎么变？",
            "font_size": 22,
            "tags": ["极限变式", "线性代数"],
            "line_text": "考察函数在间断点处双侧趋近时的左右极限是否相等。",
            "quote": "双侧趋近",
            "cloze_hint": "关键变式",
        },
        {
            "category": "supplement",
            "mark_type": "bracket",
            "text": "此处二级结论在证明大题高频出现，建议补写中间跳步防扣步骤分",
            "font_size": 21,
            "tags": ["二级结论", "证明题"],
            "line_text": "由上述对称性可直接推出定积分二级结论用于快速验算。",
            "quote": "二级结论",
            "cloze_hint": "核心公式",
        },
    ],
    "cs": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "循环边界易越界，空数组和单元素边界用例要单独判空防护",
            "font_size": 22,
            "tags": ["边界用例", "越界防护"],
            "line_text": "for (int i = 0; i <= n; i++) sum += nums[i];",
            "quote": "i <= n",
            "cloze_hint": "越界边界",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "复杂度对比：哈希表均摊 O(1) 查找，但最坏冲突退化为 O(n)",
            "font_size": 22,
            "tags": ["时间复杂度", "哈希表"],
            "line_text": "HashMap 平均查找复杂度为 O(1) / O(n) 取决于哈希冲突分布。",
            "quote": "O(1) / O(n)",
            "cloze_hint": "复杂度",
        },
        {
            "category": "encouragement",
            "mark_type": "check",
            "text": "数据结构状态转移图画得很直观，指针指向一目了然！",
            "font_size": 22,
            "tags": ["指针图解"],
            "line_text": "反转链表时先暂存 next pointer 再修改当前节点指向。",
            "quote": "next pointer",
            "cloze_hint": "状态转移",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "如果数据规模扩大到千万级、内存受限，能否改成流式或原地算法？",
            "font_size": 22,
            "tags": ["空间优化", "原地算法"],
            "line_text": "在海量数据场景下可考虑将额外空间优化为 in-place 方案。",
            "quote": "in-place",
            "cloze_hint": "优化思路",
        },
        {
            "category": "supplement",
            "mark_type": "bracket",
            "text": "工程实战建议：并发读写此结构时需考虑锁粒度或读写分离瓶颈",
            "font_size": 21,
            "tags": ["并发控制", "工程实践"],
            "line_text": "高并发缓存更新需要权衡锁粒度与读写分离吞吐量。",
            "quote": "锁粒度",
            "cloze_hint": "并发考点",
        },
    ],
    "humanities": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "专有名词表述要精准，注意区分相近核心概念切忌张冠李戴",
            "font_size": 22,
            "tags": ["术语规范", "概念辨析"],
            "line_text": "论述题作答须准确使用教材规范的核心术语与标准表述。",
            "quote": "核心术语",
            "cloze_hint": "易混术语",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "记忆口诀：按“背景—本质—意义”三层框架背诵，大题不漏点",
            "font_size": 22,
            "tags": ["答题框架", "记忆口诀"],
            "line_text": "按背景、本质与意义三层框架组织论述题答案要点。",
            "quote": "三层框架",
            "cloze_hint": "答题框架",
        },
        {
            "category": "encouragement",
            "mark_type": "check",
            "text": "这一段知识框架提炼得很系统，时间轴与关键词抓得很准！",
            "font_size": 22,
            "tags": ["脉络清晰"],
            "line_text": "沿历史时间轴串联重要会议及其标志性理论成果。",
            "quote": "时间轴",
            "cloze_hint": "脉络要点",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "试着联系近期社会热点材料，想想这条原理可以怎么切入分析题？",
            "font_size": 22,
            "tags": ["材料分析", "热点结合"],
            "line_text": "运用唯物辩证法基本原理剖析现实社会治理典型案例。",
            "quote": "基本原理",
            "cloze_hint": "原理迁移",
        },
        {
            "category": "supplement",
            "mark_type": "bracket",
            "text": "常考辨析模块：建议把这一组易混命题做成左右对比表强化记忆",
            "font_size": 21,
            "tags": ["易混辨析", "对比记忆"],
            "line_text": "考前重点梳理高频易混命题的适用边界与关键词差异。",
            "quote": "易混命题",
            "cloze_hint": "辨析关键词",
        },
    ],
}

# 局部「框选精批」分学科深度语料（每学科 2 条：1 红纠错 + 1 蓝补充/紫启发）
REGION_MOCK_TEMPLATES: dict[str, list[dict[str, object]]] = {
    "general": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "精批纠错：选区内这一步因果衔接偏跳，建议补全前提再下结论",
            "font_size": 22,
            "tags": ["逻辑跳步"],
            "line_text": "由前文条件直接推导此处因果衔接尚缺中间过渡步骤。",
            "quote": "因果衔接",
            "cloze_hint": "易跳前提",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "精批补充：此处关键词是整段题眼，建议用双色标出方便考前速览",
            "font_size": 22,
            "tags": ["题眼关键词"],
            "line_text": "该句中的限定词正是整段题眼所在，决定结论边界。",
            "quote": "整段题眼",
            "cloze_hint": "题眼词",
        },
    ],
    "english": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "精批语法：选区短语存在介词搭配偏差，建议核对动词及物性与时态",
            "font_size": 22,
            "tags": ["介词搭配", "时态"],
            "line_text": "Check the verb tense and preposition collocation carefully.",
            "quote": "preposition collocation",
            "cloze_hint": "易错介词",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "精批提亮：试着用分词状语或倒装句重写这句，作文句式立马升级",
            "font_size": 22,
            "tags": ["句式升级"],
            "line_text": "Rewrite this clause with a participle phrase for higher fluency.",
            "quote": "participle phrase",
            "cloze_hint": "升级句式",
        },
    ],
    "math": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "精批验算：选区化简处需检验分母非零与开闭区间端点收敛性",
            "font_size": 22,
            "tags": ["端点收敛"],
            "line_text": "求幂级数收敛域时必须单独检验两端点的端点收敛性。",
            "quote": "端点收敛性",
            "cloze_hint": "端点条件",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "精批补步：此处可引入辅助函数构造中值定理，阅卷步骤分更稳",
            "font_size": 22,
            "tags": ["辅助函数"],
            "line_text": "令辅助函数 g(x) = f(x)e^x 并验证区间端点取值。",
            "quote": "辅助函数",
            "cloze_hint": "构造技巧",
        },
    ],
    "cs": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "精批排坑：选区索引更新顺序容易造成漏判或死循环，建议画状态表",
            "font_size": 22,
            "tags": ["循环不变量"],
            "line_text": "while (left < right) 中需确认索引更新方向防止死循环。",
            "quote": "索引更新",
            "cloze_hint": "循环边界",
        },
        {
            "category": "inspiration",
            "mark_type": "wavy",
            "text": "精批优化：想想看能否用双指针或单调栈把这里从 O(n^2) 降到 O(n)？",
            "font_size": 22,
            "tags": ["算法优化"],
            "line_text": "考虑使用双指针扫描替代嵌套循环降低时间复杂度。",
            "quote": "双指针",
            "cloze_hint": "降维算法",
        },
    ],
    "humanities": [
        {
            "category": "correction",
            "mark_type": "circle",
            "text": "精批辨析：选区概念表述略偏口语，背诵时务必换成教材标准术语",
            "font_size": 22,
            "tags": ["标准术语"],
            "line_text": "背诵简答题时须将口语化解释替换为标准术语表达。",
            "quote": "标准术语",
            "cloze_hint": "规范表述",
        },
        {
            "category": "supplement",
            "mark_type": "underline",
            "text": "精批模板：此处最易考材料分析题，记住“原理+方法论+结合材料”三段式",
            "font_size": 22,
            "tags": ["答题模板"],
            "line_text": "材料分析大题建议严格按照原理方法论结合材料三段式作答。",
            "quote": "三段式",
            "cloze_hint": "采分模板",
        },
    ],
}

# 保留默认引用名，向后兼容外部旧引用
MOCK_TEMPLATES = SUBJECT_MOCK_TEMPLATES["general"]

# 风格语气前缀映射（用于离线 Mock 直观呈现 gentle / strict / exam 差异）
STYLE_PREFIX_MAP: dict[str, dict[str, str]] = {
    "gentle": {},
    "strict": {
        "correction": "硬伤：",
        "supplement": "缺漏：",
        "encouragement": "合格：",
        "inspiration": "追问：",
    },
    "exam": {
        "correction": "失分坑：",
        "supplement": "得分点：",
        "encouragement": "加分项：",
        "inspiration": "高频考点：",
    },
}


class MockAnnotator(BaseAnnotator):
    """离线演示用四色手写批注生成器（支持整页批注、局部框选精批与单条追问）。"""

    def __init__(self) -> None:
        super().__init__()
        self.last_usage = make_empty_usage()

    def generate(
        self,
        analysis: ImageAnalysis,
        image_bytes: bytes | None = None,
        subject: str = "general",
        style: str = "gentle",
        custom_hint: str = "",
    ) -> list[AnnotationItem]:
        """根据图像分析结果、学科预设、风格预设与自定义要求产出 5 条完整四色手绘批注。"""
        _ = image_bytes
        self.last_usage = make_empty_usage()
        subject_key = (subject or "general").strip().lower()
        if subject_key not in SUBJECT_MOCK_TEMPLATES:
            subject_key = "general"

        style_key = (style or "gentle").strip().lower()
        if style_key not in STYLE_PREFIX_MAP:
            style_key = "gentle"

        cleaned_hint = sanitize_custom_hint(custom_hint)
        templates = SUBJECT_MOCK_TEMPLATES[subject_key]
        self.last_page_summary = sanitize_page_summary(
            SUBJECT_PAGE_SUMMARIES.get(subject_key, SUBJECT_PAGE_SUMMARIES["general"])
        )

        seed_src = f"{analysis.image_id or 'inkmate-mock'}:{subject_key}:{style_key}"
        seed_int = int.from_bytes(hashlib.sha256(seed_src.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed_int)

        anchors = _select_anchors(
            analysis.content_regions,
            paper_bounds=analysis.paper_bounds,
            target_count=len(templates),
        )

        draft_items: list[AnnotationItem] = []
        hint_applied = False
        for idx, (tpl, anchor) in enumerate(zip(templates, anchors)):
            category = str(tpl["category"])
            meta = CATEGORY_META[category]
            mark_type = str(tpl.get("mark_type") or meta["default_mark"])
            rotation = round(rng.uniform(-2.0, 2.0), 2)

            text = _apply_style_and_hint(
                base_text=str(tpl["text"]),
                category=category,
                style_key=style_key,
                custom_hint=cleaned_hint if (not hint_applied and category == "supplement") else "",
            )
            if cleaned_hint and not hint_applied and category == "supplement":
                hint_applied = True

            init_box = Rect(
                x=min(0.70, anchor.x2 + 0.04),
                y=anchor.y,
                w=0.24,
                h=0.085,
            ).clamped(0.02)

            draft_items.append(
                AnnotationItem(
                    id=f"ann-{idx + 1}",
                    category=category,
                    color=meta["color"],
                    text=text,
                    anchor=anchor,
                    box=init_box,
                    visible=True,
                    mark_type=mark_type,
                    font_size=int(tpl["font_size"]),
                    rotation=rotation,
                    strokes=[],
                    source="mock",
                    tags=sanitize_tags(tpl.get("tags")),
                    mastery="new",
                    line_text=sanitize_line_text(tpl.get("line_text")),
                    quote=sanitize_quote(tpl.get("quote")),
                    cloze_box=derive_compact_cloze_box(anchor),
                    cloze_hint=sanitize_cloze_hint(tpl.get("cloze_hint"), category=category),
                )
            )

        laid_out = layout_annotations(
            draft_items,
            analysis.ink_grid,
            paper_bounds=analysis.paper_bounds,
            image_width=analysis.width,
            image_height=analysis.height,
        )
        return [
            replace(
                item,
                cloze_box=derive_compact_cloze_box(item.anchor),
                strokes=build_strokes_for_annotation(item),
            )
            for item in laid_out
        ]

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
        """在框选区域 crop_box 内生成 2 条深度学科精批，自动避开画布上已有批注框。"""
        _ = image_bytes
        self.last_usage = make_empty_usage()
        subject_key = (subject or "general").strip().lower()
        if subject_key not in REGION_MOCK_TEMPLATES:
            subject_key = "general"
        style_key = (style or "gentle").strip().lower()
        if style_key not in STYLE_PREFIX_MAP:
            style_key = "gentle"

        norm_crop = normalize_crop_box(crop_box)
        cleaned_hint = sanitize_custom_hint(custom_hint)
        templates = REGION_MOCK_TEMPLATES[subject_key]

        seed_src = (
            f"{analysis.image_id or 'inkmate-region'}:{norm_crop.x:.3f}:{norm_crop.y:.3f}:"
            f"{subject_key}:{style_key}"
        )
        seed_int = int.from_bytes(hashlib.sha256(seed_src.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed_int)

        # 在选区内构造上下错落的两个紧凑局部锚点，精准落在 crop_box 内部
        sub_anchors = [
            Rect(
                x=norm_crop.x + norm_crop.w * 0.08,
                y=norm_crop.y + norm_crop.h * 0.12,
                w=max(0.03, norm_crop.w * 0.72),
                h=max(0.022, norm_crop.h * 0.30),
            ).clamped(0.015),
            Rect(
                x=norm_crop.x + norm_crop.w * 0.14,
                y=norm_crop.y + norm_crop.h * 0.54,
                w=max(0.03, norm_crop.w * 0.72),
                h=max(0.022, norm_crop.h * 0.30),
            ).clamped(0.015),
        ]

        draft_items: list[AnnotationItem] = []
        for idx, (tpl, anchor) in enumerate(zip(templates, sub_anchors)):
            category = str(tpl["category"])
            meta = CATEGORY_META[category]
            mark_type = str(tpl.get("mark_type") or meta["default_mark"])
            rotation = round(rng.uniform(-1.8, 1.8), 2)

            text = _apply_style_and_hint(
                base_text=str(tpl["text"]),
                category=category,
                style_key=style_key,
                custom_hint=cleaned_hint if idx == 1 else "",
            )
            init_box = Rect(
                x=min(0.70, anchor.x2 + 0.04),
                y=anchor.y,
                w=0.24,
                h=0.085,
            ).clamped(0.02)

            draft_items.append(
                AnnotationItem(
                    id=f"reg_{uuid.uuid4().hex[:6]}",
                    category=category,
                    color=meta["color"],
                    text=text,
                    anchor=anchor,
                    box=init_box,
                    visible=True,
                    mark_type=mark_type,
                    font_size=int(tpl["font_size"]),
                    rotation=rotation,
                    strokes=[],
                    source="mock",
                    tags=sanitize_tags(tpl.get("tags")),
                    mastery="new",
                    line_text=sanitize_line_text(tpl.get("line_text")),
                    quote=sanitize_quote(tpl.get("quote")),
                    cloze_box=derive_compact_cloze_box(anchor),
                    cloze_hint=sanitize_cloze_hint(tpl.get("cloze_hint"), category=category),
                )
            )

        occupied_grid = build_ink_grid_with_occupied(analysis.ink_grid, existing_annotations)
        laid_out = layout_annotations(
            draft_items,
            occupied_grid,
            paper_bounds=analysis.paper_bounds,
            image_width=analysis.width,
            image_height=analysis.height,
        )
        laid_out = avoid_existing_outside_boxes(laid_out, existing_annotations)
        return [
            replace(
                item,
                cloze_box=derive_compact_cloze_box(item.anchor),
                strokes=build_strokes_for_annotation(item),
            )
            for item in laid_out
        ]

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
        """离线返回结构化中文教学解析与 1 道巩固小练习，支持完整无网体验。"""
        self.last_usage = make_empty_usage()
        cleaned_q = (question or "").strip()
        if not cleaned_q:
            raise ValueError("请输入你想追问的具体问题。")

        subj_key, subj_meta = get_subject_preset(subject)
        style_key, style_meta = get_style_preset(style)
        cat_label = CATEGORY_META.get(category, {}).get("label", "批注")
        rounds = len(history) if history else 0

        drill_map = {
            "english": "试着用 crucial 或 pivotal 改写一句包含 important 的英语句子，并检查主谓一致与时态。",
            "math": "请把原式中的负号或边界端点反过来代入一次，看看中间结论与最终符号是否仍然成立。",
            "cs": "请手写 2 组极端测试用例（空输入、单元素输入），逐行跟踪循环下标是否会越界。",
            "humanities": "试着合上笔记，用“背景—核心概念—现实意义”三句话口述一遍这条知识点。",
            "general": "试着遮住原推导，自己重新用 2 句话写出该条批注对应的前提条件和核心结论。",
        }
        example_map = {
            "english": "例如：把 'This rule is very important for us' 升级为 'This principle plays a pivotal role in our analysis'，既精准又提分。",
            "math": "例如：做定积分换元或不等式移项时，把“变号”与“换上下限”单独标在草稿纸右侧，能减少 80% 粗心丢分。",
            "cs": "例如：遍历长度为 n 的数组比较相邻元素时，外层下标应停在 n - 2 而非 n - 1，否则 arr[i + 1] 必然越界。",
            "humanities": "例如：答题时先亮出教材规范术语，再紧跟一句“结合材料可见……”，阅卷采分点一眼就能看到。",
            "general": "例如：把易错点单独抄成“错因 → 正解”对照两列，考前扫一眼比反复通读整页高效得多。",
        }

        lead = (
            "先直击核心："
            if style_key == "strict"
            else ("按阅卷采分思路拆解：" if style_key == "exam" else "咱们一步步把这个问题讲透：")
        )
        round_note = f"（结合前 {rounds} 轮讨论继续深入）" if rounds > 0 else ""

        return (
            f"【{subj_meta['label']} · {style_meta['label']} · 离线精讲】{round_note}\n"
            f"1. 核心拆解：{lead}针对你在「{cat_label}」批注“{annotation_text.strip()[:38]}”下追问的“{cleaned_q[:32]}”，"
            "关键在于把隐含前提与易混边界单独拎出来核对，不要凭第一直觉跳步。\n"
            f"2. 具体例证：{example_map[subj_key]}\n"
            f"3. 巩固小练：{drill_map[subj_key]}"
        )


def _apply_style_and_hint(
    base_text: str,
    category: str,
    style_key: str,
    custom_hint: str = "",
) -> str:
    """按批注风格微调文案语气，并在指定条目自然呼应学生自定义关注点。"""
    text = base_text.strip()
    prefix = STYLE_PREFIX_MAP.get(style_key, {}).get(category, "")

    if style_key == "strict" and category == "encouragement":
        text = text.rstrip("！!").replace("继续保持", "保持水准")

    if prefix and not text.startswith(prefix):
        stripped = re.sub(
            r"^(补充|高级替换|定理前提|复杂度对比|记忆口诀|精批纠错|精批补充|精批语法|精批提亮|精批验算|精批补步|精批排坑|精批优化|精批辨析|精批模板)：",
            "",
            text,
        )
        text = f"{prefix}{stripped}"

    if custom_hint:
        brief_hint = custom_hint[:20] + ("…" if len(custom_hint) > 20 else "")
        text = f"针对「{brief_hint}」：{text}"

    return text


def _map_default_anchor_to_paper(anchor: Rect, paper_bounds: Rect | None) -> Rect:
    """将标准页面上的默认锚点映射到当前检测到的有效纸面内。"""
    if paper_bounds is None:
        return anchor.clamped(0.02)
    pb = paper_bounds.clamped(0.015)
    return Rect(
        x=pb.x + anchor.x * pb.w,
        y=pb.y + anchor.y * pb.h,
        w=anchor.w * pb.w,
        h=anchor.h * pb.h,
    ).clamped(0.02)


def _select_anchors(
    content_regions: list[Rect],
    paper_bounds: Rect | None = None,
    target_count: int = 5,
) -> list[Rect]:
    """从检测到的纸面内文字内容块中挑选均匀分布的锚点，不足时用纸面内默认锚点补齐。"""
    selected: list[Rect] = []

    if content_regions:
        ordered = sorted(content_regions, key=lambda r: (r.cy, r.cx))
        if len(ordered) >= target_count:
            step = (len(ordered) - 1) / max(1, target_count - 1)
            picked_indices = [int(round(i * step)) for i in range(target_count)]
            return [ordered[i].clamped(0.02) for i in picked_indices]
        selected = [r.clamped(0.02) for r in ordered]

    mapped_defaults = [_map_default_anchor_to_paper(r, paper_bounds) for r in DEFAULT_ANCHORS]
    for fallback in mapped_defaults:
        if len(selected) >= target_count:
            break
        if all(abs(fallback.cy - existing.cy) > 0.085 for existing in selected):
            selected.append(fallback)

    fallback_idx = 0
    while len(selected) < target_count:
        selected.append(mapped_defaults[fallback_idx % len(mapped_defaults)])
        fallback_idx += 1

    selected.sort(key=lambda r: (r.cy, r.cx))
    return selected[:target_count]
