"""墨伴 InkMate 后端配置模块（支持热读取项目根目录 .env）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# 项目根目录、前端静态目录与本地磁盘备份保险箱目录
BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
ENV_FILE = PROJECT_ROOT / ".env"
BACKUP_DIR = PROJECT_ROOT / ".inkmate_backups"
MAX_BACKUP_COUNT = 20

# 默认离线兜底模式与默认模型配置
ANNOTATOR_MODE = "mock"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_DEEP_MODEL = "gemini-3.8-flash"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"

# 支持的 .env 默认模式值
_VALID_ENV_MODES = {"gemini", "gemini_deep", "openai", "mock"}

# 常见占位符集合：避免把示例文本误判为已配置的真实密钥
_PLACEHOLDER_KEY_TOKENS = {
    "your_api_key",
    "your_gemini_api_key",
    "your-api-key",
    "your-gemini-api-key",
    "replace_me",
    "replace_with_your_key",
    "changeme",
    "placeholder",
    "none",
    "null",
    "xxx",
    "test",
    "todo",
}

# 图片上传限制（20MB）
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
}

# 四色批注预设（高对比深墨水色：朱砂深红 / 钢笔深蓝 / 墨翠深绿 / 深丁香紫）
CATEGORY_META = {
    "correction": {
        "label": "红纠错",
        "color": "#C81E24",
        "bg": "rgba(200, 30, 36, 0.08)",
        "default_mark": "circle",
    },
    "supplement": {
        "label": "蓝补充",
        "color": "#1D4ED8",
        "bg": "rgba(29, 78, 216, 0.08)",
        "default_mark": "underline",
    },
    "encouragement": {
        "label": "绿鼓励",
        "color": "#15803D",
        "bg": "rgba(21, 128, 61, 0.08)",
        "default_mark": "check",
    },
    "inspiration": {
        "label": "紫启发",
        "color": "#6D28D9",
        "bg": "rgba(109, 40, 217, 0.08)",
        "default_mark": "wavy",
    },
}

# 学科预设（供后端 API、Gemini 提示词引擎与离线 Mock 语料共用）
SUBJECT_PRESETS = {
    "general": {
        "label": "自动识别",
        "desc": "按笔记内容自动匹配学科",
        "prompt_focus": "自动识别笔记所属学科，重点关注概念准确性、逻辑连贯性与核心考点。",
    },
    "english": {
        "label": "英语作文/阅读",
        "desc": "语法搭配、高级替换词与解题策略",
        "prompt_focus": "这是英语学习/写作/阅读笔记。红纠错重点查拼写、时态、冠词、固定搭配与中式英语；蓝补充提供地道高级替换词、模板连接词或阅读定位技巧；紫启发引导举一反三造句或迁移到四六级/考研真题。",
    },
    "math": {
        "label": "高数/线代/概率",
        "desc": "符号、边界条件与定理前提",
        "prompt_focus": "这是数学推导笔记。红纠错重点查正负号、移项、边界条件、定义域与定理使用前提；蓝补充补全关键跳步、几何直观或常用二级结论；紫启发引导思考条件放宽/变式情形。",
    },
    "cs": {
        "label": "计算机/代码笔记",
        "desc": "复杂度、边界用例与底层原理",
        "prompt_focus": "这是计算机/算法/编程笔记。红纠错重点查边界条件、空指针/越界、时间空间复杂度误判或概念混淆；蓝补充补充实战场景、数据结构对比或工程最佳实践；紫启发引导思考更优解法或系统瓶颈。",
    },
    "humanities": {
        "label": "思政/文科背诵",
        "desc": "关键词精准度、答题框架与辨析",
        "prompt_focus": "这是文科/思政/专业背诵笔记。红纠错重点查专有名词表述偏差、易混概念张冠李戴；蓝补充提炼记忆口诀、逻辑层次或常考材料结合点；紫启发引导联系热点案例或对比相近知识点。",
    },
}

# 批注风格预设（供后端 API 与批注引擎共用）
STYLE_PRESETS = {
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


def _parse_env_file(env_path: Path) -> dict[str, str]:
    """
    使用纯 Python 解析 .env 文件：
    - 兼容 UTF-8 BOM、空行与 # 注释行
    - 支持可选的 export 前缀
    - 兼容单引号/双引号包裹值及未加引号时的行尾 # 注释
    """
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values

    try:
        raw_text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return values

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue

        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            # 去除成对引号包裹，保留引号内原始内容
            val = val[1:-1]
        else:
            # 未加引号时支持行尾 " # 注释" 剥离
            comment_idx = val.find(" #")
            if comment_idx != -1:
                val = val[:comment_idx].strip()

        values[key] = val.strip()
    return values


def _is_valid_api_key(value: str) -> bool:
    """判断 API Key 是否为非空且非占位符的有效字符串。"""
    cleaned = value.strip()
    if not cleaned:
        return False
    lower = cleaned.lower()
    if lower in _PLACEHOLDER_KEY_TOKENS:
        return False
    if cleaned.startswith("<") and cleaned.endswith(">"):
        return False
    if "your_api_key" in lower or "your_gemini" in lower or "在这里填" in cleaned or "你的" in cleaned:
        return False
    return True


def _is_local_base_url(url: str) -> bool:
    """判断 OpenAI 兼容接口地址是否指向本机（如本地 Ollama，可免 API Key 调用）。"""
    cleaned = (url or "").strip()
    if not cleaned:
        return False
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _pick_value(env_values: dict[str, str], key: str, default: str = "") -> str:
    """按优先级提取配置项：.env 中非空值 > os.environ 中非空值 > 默认值。"""
    file_val = env_values.get(key, "").strip()
    if file_val:
        return file_val
    os_val = os.environ.get(key, "").strip()
    if os_val:
        return os_val
    return default


def load_runtime_config(env_path: Path | None = None) -> dict[str, Any]:
    """
    实时热读取项目根目录 .env 与系统环境变量，返回当前运行时配置。
    用户保存 .env 后无需重启后端服务即可立即生效。
    注意：返回的 gemini_api_key / openai_api_key 仅供后端内部调用，严禁写入任何 HTTP 响应或日志。
    """
    target_env = env_path if env_path is not None else ENV_FILE
    env_values = _parse_env_file(target_env)

    raw_mode = _pick_value(env_values, "INKMATE_ANNOTATOR_MODE", ANNOTATOR_MODE).lower()
    configured_mode = raw_mode if raw_mode in _VALID_ENV_MODES else ANNOTATOR_MODE

    gemini_api_key = _pick_value(env_values, "GEMINI_API_KEY", "")
    gemini_configured = _is_valid_api_key(gemini_api_key)
    gemini_model = _pick_value(env_values, "GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    gemini_deep_model = _pick_value(env_values, "GEMINI_DEEP_MODEL", DEFAULT_GEMINI_DEEP_MODEL)

    openai_api_key = _pick_value(env_values, "OPENAI_API_KEY", "")
    raw_openai_base_url = _pick_value(env_values, "OPENAI_BASE_URL", "")
    openai_base_url = raw_openai_base_url or DEFAULT_OPENAI_BASE_URL
    openai_model = _pick_value(env_values, "OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
    openai_configured = _is_valid_api_key(openai_api_key) or _is_local_base_url(raw_openai_base_url)

    if configured_mode == "gemini" and gemini_configured:
        effective_mode = "gemini"
    elif configured_mode == "gemini_deep" and gemini_configured:
        effective_mode = "gemini_deep"
    elif configured_mode == "openai" and openai_configured:
        effective_mode = "openai"
    else:
        effective_mode = "mock"

    return {
        "configured_mode": configured_mode,
        "gemini_api_key": gemini_api_key,
        "gemini_configured": gemini_configured,
        "gemini_model": gemini_model,
        "gemini_deep_model": gemini_deep_model,
        "openai_api_key": openai_api_key,
        "openai_base_url": openai_base_url,
        "openai_model": openai_model,
        "openai_configured": openai_configured,
        "effective_mode": effective_mode,
    }
