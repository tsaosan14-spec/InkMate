/**
 * 墨伴 InkMate V2.0 多页笔记本状态管理与独立页撤销/重做历史栈模块
 *
 * 特点：
 * 1. 支持多页笔记本 `pages[]` 与 `activePageIndex`，每页保留独立撤销/重做历史栈，彻底隔离防串页；
 * 2. 100% 向后兼容所有单页属性（state.image / state.annotations / state.freehandStrokes /
 *    state.visibleLayers / state.layerVisibility / state.imageUrl / state.imageId /
 *    state.imageWidth / state.imageHeight / state.imageFilename）始终镜像当前激活页；
 * 3. 支持 IndexedDB / .inkmate.json 工程快照导出与整本恢复。
 */

export const CATEGORY_ORDER = [
  "correction",
  "supplement",
  "encouragement",
  "inspiration",
];

// 与后端 backend/app/config.py 保持一致的高对比深墨水四色配置
export const DEFAULT_CATEGORIES = {
  correction: {
    label: "红纠错",
    color: "#C81E24",
    bg: "rgba(200, 30, 36, 0.08)",
    default_mark: "circle",
  },
  supplement: {
    label: "蓝补充",
    color: "#1D4ED8",
    bg: "rgba(29, 78, 216, 0.08)",
    default_mark: "underline",
  },
  encouragement: {
    label: "绿鼓励",
    color: "#15803D",
    bg: "rgba(21, 128, 61, 0.08)",
    default_mark: "check",
  },
  inspiration: {
    label: "紫启发",
    color: "#6D28D9",
    bg: "rgba(109, 40, 217, 0.08)",
    default_mark: "wavy",
  },
};

export const DEFAULT_FONT_SIZE = 22;
export const MIN_FONT_SIZE = 14;
export const MAX_FONT_SIZE = 36;

// V1.6.0 / V1.9.0 自由手绘笔 3 档粗细配置（钢笔 2.0/3.0/4.6；荧光马克笔 18/24/32 饱满罩整行）
export const DRAW_WIDTH_LEVELS = {
  thin: { label: "细", pen: 2.0, highlighter: 18 },
  medium: { label: "中", pen: 3.0, highlighter: 24 },
  thick: { label: "粗", pen: 4.6, highlighter: 32 },
};

// V1.9.0 双模式荧光笔与暗底亮墨统一配色引擎（SVG 与 Canvas 导出 100% 一致）
const LIGHT_HIGHLIGHTER_PALETTE = {
  correction: "#FB7185",
  supplement: "#38BDF8",
  encouragement: "#4ADE80",
  inspiration: "#C084FC",
  yellow: "#FDE047",
};

const DARK_HIGHLIGHTER_PALETTE = {
  correction: "#FF4D79",
  supplement: "#38BDF8",
  encouragement: "#4ADE80",
  inspiration: "#C084FC",
  yellow: "#FACC15",
};

const DARK_MARK_STROKE_PALETTE = {
  correction: "#FF5C63",
  supplement: "#60A5FA",
  encouragement: "#4ADE80",
  inspiration: "#C084FC",
  yellow: "#FDE047",
};

function detectPaletteKey(baseColor, category, colorKey = null) {
  if (colorKey === "yellow") return "yellow";
  const c = String(baseColor || "").trim().toUpperCase();
  if (c === "#EAB308" || c === "#FACC15" || c === "#FDE047" || c === "#CA8A04") {
    return "yellow";
  }
  if (category && LIGHT_HIGHLIGHTER_PALETTE[category]) return category;
  return "supplement";
}

/**
 * V1.9.0 统一解析荧光笔渲染样式：
 * - 白纸亮底：multiply 正片叠底 + 清爽水彩荧光色 + opacity 0.42
 * - 黑底深色图：screen 滤色 + 高饱和霓虹荧光色 + opacity 0.52 + 柔和霓虹发光
 */
export function resolveHighlighterStyle(baseColor, category, isDarkBg = false, colorKey = null) {
  const key = detectPaletteKey(baseColor, category, colorKey);
  if (isDarkBg) {
    return {
      color: DARK_HIGHLIGHTER_PALETTE[key] || DARK_HIGHLIGHTER_PALETTE.yellow,
      opacity: 0.56,
      blendMode: "screen",
      glow: true,
    };
  }
  return {
    color: LIGHT_HIGHLIGHTER_PALETTE[key] || LIGHT_HIGHLIGHTER_PALETTE.yellow,
    opacity: 0.42,
    blendMode: "multiply",
    glow: false,
  };
}

/**
 * V1.9.0 统一解析落在原图上的标记笔迹/钢笔颜色：
 * - 黑底深色图自动提亮为高对比亮墨色，确保黑底清晰锐利
 * - 白纸亮底保持沉稳深墨水色
 */
export function resolveMarkStrokeColor(baseColor, category, isDarkBg = false, colorKey = null) {
  const key = detectPaletteKey(baseColor, category, colorKey);
  if (isDarkBg) {
    return DARK_MARK_STROKE_PALETTE[key] || baseColor || "#60A5FA";
  }
  if (key === "yellow") {
    return "#EAB308";
  }
  return baseColor || (DEFAULT_CATEGORIES[category]?.color ?? "#1D4ED8");
}

// 纯本地系统字体预设（零外链，SVG 预览与高清 Canvas 导出共用）
export const FONT_PRESETS = {
  kaiti: {
    label: "学霸楷体",
    family: '"KaiTi", "STKaiti", "Kaiti SC", "BiauKai", serif',
  },
  fangsong: {
    label: "仿宋手写",
    family: '"FangSong", "STFangsong", "Segoe Print", serif',
  },
  sans: {
    label: "清晰印刷体",
    family: '"Microsoft YaHei", "PingFang SC", "Noto Sans SC", sans-serif',
  },
};

export function getFontFamilyByPreset(presetKey) {
  return (FONT_PRESETS[presetKey] || FONT_PRESETS.kaiti).family;
}

export const MARK_TYPE_LABELS = {
  circle: "手绘圈选",
  underline: "下划线",
  wavy: "波浪线",
  check: "对勾",
  bracket: "侧边括号",
};

const MAX_HISTORY_STEPS = 60;

/** 深拷贝辅助函数 */
export function deepClone(value) {
  if (typeof structuredClone === "function") {
    return structuredClone(value);
  }
  return JSON.parse(JSON.stringify(value));
}

/** 限制数值在安全区间 */
export function clamp(val, min, max) {
  return Math.max(min, Math.min(max, val));
}

/** V1.8.0 / V1.9.0 判断批注文字框是否位于原图画布外侧（同时识别左侧图外、右侧图外与上下图外） */
export function isAnnotationOutsideImage(box) {
  if (!box || typeof box !== "object") return false;
  const x = Number(box.x ?? 0);
  const y = Number(box.y ?? 0);
  const w = Number(box.w ?? 0);
  const h = Number(box.h ?? 0);
  return x >= 0.98 || x < -0.02 || x + w <= 0.02 || y + h <= 0.02 || y >= 0.98;
}

function defaultLayerVisibility() {
  return {
    correction: true,
    supplement: true,
    encouragement: true,
    inspiration: true,
  };
}

const VALID_MASTERY = new Set(["new", "fuzzy", "mastered"]);

/** 规范化单条批注的考点标签（去空、去 # 前缀、去重、每条 <= 10 字、最多 3 个） */
export function normalizeTags(rawTags) {
  let list = [];
  if (Array.isArray(rawTags)) {
    list = rawTags;
  } else if (typeof rawTags === "string") {
    list = rawTags.split(/[,，、;\s]+/);
  }
  const seen = new Set();
  const result = [];
  for (const item of list) {
    const clean = String(item ?? "")
      .trim()
      .replace(/^#+/, "")
      .trim()
      .slice(0, 10);
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    result.push(clean);
    if (result.length >= 3) break;
  }
  return result;
}

/**
 * 规范化单条批注数据，防止缺失字段导致渲染或导出异常
 */
export function normalizeAnnotation(raw, categories = DEFAULT_CATEGORIES) {
  const category = categories[raw?.category] ? raw.category : "supplement";
  const catMeta = categories[category] || DEFAULT_CATEGORIES.supplement;

  const anchor = {
    x: clamp(Number(raw?.anchor?.x ?? 0.2), 0.01, 0.95),
    y: clamp(Number(raw?.anchor?.y ?? 0.2), 0.01, 0.95),
    w: clamp(Number(raw?.anchor?.w ?? 0.16), 0.02, 0.95),
    h: clamp(Number(raw?.anchor?.h ?? 0.05), 0.02, 0.95),
  };

  // V1.9.0 放开文字框与引导线支持左/右双侧图外画布及底部自然延伸
  const box = {
    x: clamp(Number(raw?.box?.x ?? 1.045), -0.72, 1.75),
    y: clamp(Number(raw?.box?.y ?? 0.2), -0.25, 2.45),
    w: clamp(Number(raw?.box?.w ?? 0.36), 0.08, 0.95),
    h: clamp(Number(raw?.box?.h ?? 0.09), 0.04, 1.4),
  };

  let clozeBox = null;
  if (raw?.cloze_box && typeof raw.cloze_box === "object") {
    clozeBox = {
      x: clamp(Number(raw.cloze_box.x ?? anchor.x), 0.005, 0.97),
      y: clamp(Number(raw.cloze_box.y ?? anchor.y), 0.005, 0.97),
      w: clamp(Number(raw.cloze_box.w ?? Math.min(anchor.w, 0.14)), 0.02, 0.45),
      h: clamp(Number(raw.cloze_box.h ?? Math.min(anchor.h, 0.042)), 0.015, 0.22),
    };
  }

  const strokes = Array.isArray(raw?.strokes)
    ? raw.strokes
        .filter((s) => s && Array.isArray(s.points) && s.points.length >= 2)
        .map((s) => ({
          kind: String(s.kind || "line"),
          points: s.points.map((pt) => [
            clamp(Number(pt[0] ?? 0), -0.8, 1.88),
            clamp(Number(pt[1] ?? 0), -0.32, 2.55),
          ]),
          width: Number(s.width ?? 2.2),
          opacity: clamp(Number(s.opacity ?? 0.9), 0.1, 1),
          taper: s.taper !== false,
        }))
    : [];

  const followups = Array.isArray(raw?.followups)
    ? raw.followups
        .filter((item) => item && typeof item.text === "string")
        .map((item) => ({
          role: item.role === "user" ? "user" : "assistant",
          text: String(item.text),
        }))
    : [];

  const rawMastery = String(raw?.mastery || "new").trim().toLowerCase();
  const mastery = VALID_MASTERY.has(rawMastery) ? rawMastery : "new";

  return {
    id: String(raw?.id || `ann_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
    category,
    color: String(raw?.color || catMeta.color),
    text: String(raw?.text ?? ""),
    line_text: String(raw?.line_text ?? "").trim().slice(0, 180),
    quote: String(raw?.quote ?? "").trim().slice(0, 80),
    cloze_box: clozeBox,
    cloze_hint: String(raw?.cloze_hint ?? "").trim().slice(0, 12),
    visible: raw?.visible !== false,
    mark_type: MARK_TYPE_LABELS[raw?.mark_type] ? raw.mark_type : catMeta.default_mark || "circle",
    font_size: clamp(Math.round(Number(raw?.font_size ?? DEFAULT_FONT_SIZE)), MIN_FONT_SIZE, MAX_FONT_SIZE),
    rotation: clamp(Number(raw?.rotation ?? 0), -8, 8),
    anchor,
    box,
    strokes,
    followups,
    tags: normalizeTags(raw?.tags),
    mastery,
    source: String(raw?.source || "mock"),
  };
}

/** 规范化单条自由手绘笔迹（V1.9.0 支持经典荧光黄 colorKey="yellow"） */
export function normalizeFreehandStroke(raw, categories = DEFAULT_CATEGORIES) {
  const isYellow =
    raw?.colorKey === "yellow" ||
    raw?.category === "yellow" ||
    String(raw?.color || "").toUpperCase() === "#EAB308" ||
    String(raw?.color || "").toUpperCase() === "#FACC15" ||
    String(raw?.color || "").toUpperCase() === "#FDE047";
  const category = categories[raw?.category]
    ? raw.category
    : isYellow
      ? "supplement"
      : "correction";
  const catMeta = categories[category] || DEFAULT_CATEGORIES.correction;
  const tool = raw?.tool === "highlighter" ? "highlighter" : "pen";
  const points = Array.isArray(raw?.points)
    ? raw.points.map((pt) => [
        clamp(Number(pt[0] ?? 0), -0.8, 1.88),
        clamp(Number(pt[1] ?? 0), -0.32, 2.55),
      ])
    : [];

  return {
    id: String(raw?.id || `fh_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
    category,
    colorKey: isYellow ? "yellow" : category,
    color: String(raw?.color || (isYellow ? "#EAB308" : catMeta.color)),
    tool,
    width: Number(raw?.width ?? (tool === "highlighter" ? 24 : 3.0)),
    opacity: clamp(Number(raw?.opacity ?? (tool === "highlighter" ? 0.42 : 0.94)), 0.1, 1),
    points,
  };
}

/** V1.8.1 / V1.9.0 规范化引导线三态（缺失、"auto" 或未知值统一归为默认 "selected" 点选单箭头） */
export function normalizeArrowMode(rawMode, _fallbackShowArrows = false) {
  if (rawMode === "all") return "all";
  if (rawMode === "none") return "none";
  return "selected";
}

/** 提取单页图片元信息快照（复用字符串引用，供裁剪/旋转撤回重做栈轻盈保存） */
function buildImageMetaFromPage(pageLike) {
  if (!pageLike) return null;
  return {
    imageUrl: String(pageLike.imageUrl || pageLike.imageDataUrl || ""),
    imageDataUrl: String(pageLike.imageDataUrl || ""),
    imageId: String(pageLike.imageId || ""),
    imageWidth: Math.max(100, Number(pageLike.imageWidth) || 1200),
    imageHeight: Math.max(100, Number(pageLike.imageHeight) || 1600),
    isDarkBg: Boolean(pageLike.isDarkBg || pageLike.is_dark_bg),
    pageSummary: String(pageLike.pageSummary || ""),
  };
}

/** 规范化单页笔记本对象 */
function createNormalizedPage(raw, categories = DEFAULT_CATEGORIES) {
  const annotations = Array.isArray(raw?.annotations)
    ? raw.annotations.map((a) => normalizeAnnotation(a, categories))
    : [];
  const freehandStrokes = Array.isArray(raw?.freehandStrokes)
    ? raw.freehandStrokes
        .map((s) => normalizeFreehandStroke(s, categories))
        .filter((s) => s.points.length >= 2)
    : [];

  const lv = raw?.layerVisibility || raw?.visibleLayers;
  const layerVisibility = {
    correction: lv?.correction !== false,
    supplement: lv?.supplement !== false,
    encouragement: lv?.encouragement !== false,
    inspiration: lv?.inspiration !== false,
  };

  const imageDataUrl = String(raw?.imageDataUrl || "");
  const imageUrl = String(raw?.imageUrl || raw?.objectUrl || imageDataUrl);
  const pageSummary = String(raw?.pageSummary || raw?.page_summary || "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 18);
  const imageId = String(raw?.imageId || raw?.image_id || "");
  const imageWidth = Math.max(100, Number(raw?.imageWidth || raw?.width) || 1200);
  const imageHeight = Math.max(100, Number(raw?.imageHeight || raw?.height) || 1600);
  const isDarkBg = Boolean(raw?.isDarkBg || raw?.is_dark_bg);
  const baseImageMeta = buildImageMetaFromPage({
    imageUrl,
    imageDataUrl,
    imageId,
    imageWidth,
    imageHeight,
    isDarkBg,
    pageSummary,
  });

  const initialHistory =
    Array.isArray(raw?.history) && raw.history.length > 0
      ? deepClone(raw.history).map((snap) => ({
          annotations: Array.isArray(snap?.annotations) ? snap.annotations : [],
          freehandStrokes: Array.isArray(snap?.freehandStrokes) ? snap.freehandStrokes : [],
          imageMeta: snap?.imageMeta ? { ...snap.imageMeta } : { ...baseImageMeta },
        }))
      : [
          {
            annotations: deepClone(annotations),
            freehandStrokes: deepClone(freehandStrokes),
            imageMeta: { ...baseImageMeta },
          },
        ];

  const historyIndex =
    typeof raw?.historyIndex === "number"
      ? clamp(raw.historyIndex, 0, initialHistory.length - 1)
      : initialHistory.length - 1;

  return {
    id: String(raw?.id || `page_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`),
    filename: String(raw?.filename || raw?.fileName || "未命名笔记.png"),
    pageSummary,
    imageDataUrl,
    imageUrl,
    imageId,
    imageWidth,
    imageHeight,
    isDarkBg,
    gridRows: Number(raw?.gridRows || raw?.grid_rows) || 64,
    gridCols: Number(raw?.gridCols || raw?.grid_cols) || 48,
    annotations,
    freehandStrokes,
    layerVisibility,
    subject: String(raw?.subject || "general"),
    style: String(raw?.style || "gentle"),
    customHint: String(raw?.customHint || "").slice(0, 120),
    lastRunMode: String(raw?.lastRunMode || "mock"),
    lastRunModel: String(raw?.lastRunModel || ""),
    history: initialHistory,
    historyIndex,
    createdAt: Number(raw?.createdAt) || Date.now(),
  };
}

class AppStore {
  constructor() {
    this.listeners = new Set();
    this.state = {
      mode: "mock",
      configuredMode: "gemini",
      geminiConfigured: false,
      geminiModel: "gemini-3.5-flash-lite",
      geminiDeepModel: "gemini-3.8-flash",
      openaiConfigured: false,
      openaiModel: "gpt-4o-mini",
      analyzeMode: "auto", // auto | gemini | gemini_deep | openai | mock
      subject: "general",
      style: "gentle",
      customHint: "",
      fontPreset: "kaiti",
      showArrows: false, // 兼容旧契约：默认关闭常驻满屏引导线
      arrowMode: "selected", // V1.8.1 三态引导线：selected（默认仅点选某条时显示该条）| all（全显）| none（全隐）
      activeTool: "select", // select | region | crop | pen | highlighter | eraser
      drawCategory: "correction",
      drawColorKey: "correction", // V1.9.0 支持 correction | supplement | encouragement | inspiration | yellow
      drawWidthLevel: "medium", // V1.6.0 自由手绘笔 3 档粗细：thin | medium | thick
      subjects: {},
      styles: {},
      lastRunModel: "",
      backendConnected: false,
      categories: deepClone(DEFAULT_CATEGORIES),

      // V1.6.0 左侧学科多笔记本列表与当前激活本 ID
      notebooks: [
        {
          id: "nb_default",
          name: "默认笔记本",
          updatedAt: Date.now(),
          pageCount: 0,
        },
      ],
      activeNotebookId: "nb_default",

      // V2.3 AI 调用耗时与 Token 透明统计
      usageStats: {
        calls: 0,
        totalElapsedMs: 0,
        inputTokens: 0,
        outputTokens: 0,
        totalTokens: 0,
        hasEstimated: false,
      },

      // V2.0 多页笔记本核心数组与当前激活页索引
      pages: [],
      activePageIndex: -1,

      // 当前激活页的向后兼容镜像字段
      image: null, // { image_id, width, height, grid_rows, grid_cols, objectUrl, fileName }
      imageUrl: "",
      imageId: "",
      imageWidth: 0,
      imageHeight: 0,
      imageFilename: "",
      annotations: [],
      freehandStrokes: [],
      selectedId: null,
      selectedIds: [], // V1.5.0 多选批注 ID 列表（始终与 selectedId 同步）
      visibleLayers: defaultLayerVisibility(),
      layerVisibility: defaultLayerVisibility(),

      compareOriginal: false,
      clozeMode: false, // V3.0 挖空遮罩自测模式
      revealedClozeIds: [], // 当前页已揭晓的批注 ID 列表
      zoom: 1,
      isLoading: false,
      loadingText: "",
    };

    // 当前激活页的撤销/重做历史栈引用（随切页独立切换，绝不串页）
    this.history = [];
    this.historyIndex = -1;
  }

  /** 订阅状态变更 */
  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** 通知全部订阅者 */
  notify(reason = "update") {
    for (const fn of this.listeners) {
      fn(this.state, reason);
    }
  }

  /** 获取当前激活页对象 */
  getActivePage() {
    const idx = this.state.activePageIndex;
    if (idx < 0 || idx >= this.state.pages.length) return null;
    return this.state.pages[idx];
  }

  /** 按 pageId 查找页对象及其索引 */
  findPageById(pageId) {
    if (!pageId) return null;
    const idx = this.state.pages.findIndex((p) => p.id === pageId);
    if (idx === -1) return null;
    return { page: this.state.pages[idx], index: idx };
  }

  /** 把当前顶层镜像状态写回 pages[activePageIndex]，保证切页/导出前数据 100% 同步 */
  _flushActivePageFromState() {
    const page = this.getActivePage();
    if (!page) return;
    page.annotations = this.state.annotations;
    page.freehandStrokes = this.state.freehandStrokes;
    page.layerVisibility = { ...this.state.visibleLayers };
    page.subject = this.state.subject;
    page.style = this.state.style;
    page.customHint = this.state.customHint;
    page.lastRunMode = this.state.mode;
    page.lastRunModel = this.state.lastRunModel;
    page.history = this.history;
    page.historyIndex = this.historyIndex;

    if (this.state.image) {
      page.imageId = this.state.image.image_id || page.imageId;
      page.imageWidth = this.state.image.width || page.imageWidth;
      page.imageHeight = this.state.image.height || page.imageHeight;
      page.gridRows = this.state.image.grid_rows || page.gridRows;
      page.gridCols = this.state.image.grid_cols || page.gridCols;
      page.filename = this.state.image.fileName || page.filename;
      page.imageUrl = this.state.image.objectUrl || page.imageUrl;
    }
  }

  /** 将当前 pages[activePageIndex] 完整镜像到顶层 state 字段 */
  _loadActivePageIntoState() {
    const page = this.getActivePage();
    if (!page) {
      this.state.image = null;
      this.state.imageUrl = "";
      this.state.imageId = "";
      this.state.imageWidth = 0;
      this.state.imageHeight = 0;
      this.state.imageFilename = "";
      this.state.annotations = [];
      this.state.freehandStrokes = [];
      this.state.selectedId = null;
      this.state.selectedIds = [];
      const lv = defaultLayerVisibility();
      this.state.visibleLayers = lv;
      this.state.layerVisibility = lv;
      this.state.compareOriginal = false;
      this.state.activeTool = "select";
      this.history = [];
      this.historyIndex = -1;
      return;
    }

    const displayUrl = page.imageUrl || page.imageDataUrl;
    this.state.image = {
      image_id: page.imageId,
      width: page.imageWidth,
      height: page.imageHeight,
      isDarkBg: Boolean(page.isDarkBg),
      grid_rows: page.gridRows,
      grid_cols: page.gridCols,
      objectUrl: displayUrl,
      fileName: page.filename,
    };
    this.state.imageUrl = displayUrl;
    this.state.imageId = page.imageId;
    this.state.imageWidth = page.imageWidth;
    this.state.imageHeight = page.imageHeight;
    this.state.imageFilename = page.filename;

    this.state.annotations = page.annotations;
    this.state.freehandStrokes = page.freehandStrokes;
    this.state.selectedId = null;
    this.state.selectedIds = [];

    const lv = { ...defaultLayerVisibility(), ...page.layerVisibility };
    this.state.visibleLayers = lv;
    this.state.layerVisibility = lv;

    this.state.subject = page.subject || this.state.subject;
    this.state.style = page.style || this.state.style;
    this.state.customHint = page.customHint || "";
    this.state.lastRunModel = page.lastRunModel || this.state.lastRunModel;
    this.state.compareOriginal = false;
    this.state.revealedClozeIds = [];

    this.history = page.history;
    this.historyIndex = page.historyIndex;
  }

  /** 释放单个页面及其历史栈持有的独立 blob: ObjectURL（仅删页/清空整本时彻底释放） */
  _revokePageBlobUrl(page, { includeHistory = false } = {}) {
    if (!page) return;
    const candidates = new Set();
    if (page.imageUrl && page.imageUrl.startsWith("blob:")) {
      candidates.add(page.imageUrl);
    }
    if (includeHistory && Array.isArray(page.history)) {
      for (const snap of page.history) {
        const u = snap?.imageMeta?.imageUrl;
        if (u && u.startsWith("blob:")) {
          candidates.add(u);
        }
      }
    }

    for (const url of candidates) {
      const usedByOtherPage = this.state.pages.some(
        (p) =>
          p !== page &&
          (p.imageUrl === url ||
            (Array.isArray(p.history) && p.history.some((s) => s?.imageMeta?.imageUrl === url)))
      );
      const usedInOwnHistory =
        !includeHistory &&
        Array.isArray(page.history) &&
        page.history.some((s) => s?.imageMeta?.imageUrl === url);
      if (!usedByOtherPage && !usedInOwnHistory) {
        try {
          URL.revokeObjectURL(url);
        } catch {
          // 忽略释放异常
        }
      }
    }
  }

  /** 更新健康检查信息与四色/学科/风格/多模型元数据 */
  setHealthInfo({
    connected,
    mode,
    configuredMode,
    geminiConfigured,
    geminiModel,
    geminiDeepModel,
    openaiConfigured,
    openaiModel,
    categories,
    subjects,
    styles,
  }) {
    this.state.backendConnected = Boolean(connected);
    if (mode) this.state.mode = mode;
    if (configuredMode) this.state.configuredMode = configuredMode;
    if (typeof geminiConfigured === "boolean") {
      this.state.geminiConfigured = geminiConfigured;
    }
    if (geminiModel) this.state.geminiModel = geminiModel;
    if (geminiDeepModel) this.state.geminiDeepModel = geminiDeepModel;
    if (typeof openaiConfigured === "boolean") {
      this.state.openaiConfigured = openaiConfigured;
    }
    if (openaiModel) this.state.openaiModel = openaiModel;
    if (categories && typeof categories === "object") {
      const merged = deepClone(DEFAULT_CATEGORIES);
      for (const key of CATEGORY_ORDER) {
        if (categories[key]) {
          merged[key] = { ...merged[key], ...categories[key] };
        }
      }
      this.state.categories = merged;
    }
    if (subjects && typeof subjects === "object") {
      this.state.subjects = deepClone(subjects);
    }
    if (styles && typeof styles === "object") {
      this.state.styles = deepClone(styles);
    }
    this.notify("health");
  }

  /** 设置用户在顶部下拉框选中的分析模式 */
  setAnalyzeMode(mode) {
    const allowed = new Set(["auto", "gemini", "gemini_deep", "openai", "mock"]);
    if (!allowed.has(mode)) return;
    this.state.analyzeMode = mode;
    this.notify("health");
  }

  /** 切换当前画布 6 模式互斥工具：select | region | crop | pen | highlighter | eraser */
  setActiveTool(tool) {
    const allowed = new Set(["select", "region", "crop", "pen", "highlighter", "eraser"]);
    if (!allowed.has(tool)) return;
    if (this.state.activeTool === tool) return;
    this.state.activeTool = tool;
    if (tool !== "select" && (this.state.selectedId || this.state.selectedIds.length > 0)) {
      this.state.selectedId = null;
      this.state.selectedIds = [];
    }
    this.notify("tool");
  }

  /** V2.3 累加一次 AI 调用耗时与 Token 用量统计 */
  recordUsage(usage, elapsedMs = 0) {
    const u = usage && typeof usage === "object" ? usage : {};
    const inTok = Math.max(0, Number(u.input_tokens) || 0);
    const outTok = Math.max(0, Number(u.output_tokens) || 0);
    const totalTok = Math.max(inTok + outTok, Number(u.total_tokens) || 0);
    const ms = Math.max(0, Number(elapsedMs) || 0);

    this.state.usageStats.calls += 1;
    this.state.usageStats.totalElapsedMs += ms;
    this.state.usageStats.inputTokens += inTok;
    this.state.usageStats.outputTokens += outTok;
    this.state.usageStats.totalTokens += totalTok;
    if (u.estimated) {
      this.state.usageStats.hasEstimated = true;
    }
    this.notify("usage");
  }

  /** V1.8.1 捕获当前激活页的图片元信息快照（供裁剪/旋转撤销重做栈复用） */
  captureCurrentPageImageMeta() {
    const page = this.getActivePage();
    if (!page) return null;
    this._flushActivePageFromState();
    return buildImageMetaFromPage(page);
  }

  /** V2.2 / V1.8.1 替换指定页的原图（支持 preserveHistory=true 完整保留裁剪/旋转前原图历史，一键可撤回可重做！） */
  replacePageImage(
    pageId,
    { imageUrl, imageDataUrl = "", width, height, filename },
    { preserveHistory = true } = {}
  ) {
    const found = this.findPageById(pageId);
    if (!found) return false;
    const { page } = found;
    this._flushActivePageFromState();

    // 保留历史前，先确保当前修改前原图状态已完整带有 imageMeta 存入当前历史步
    if (preserveHistory) {
      const prevMeta = buildImageMetaFromPage(page);
      if (!Array.isArray(page.history) || page.history.length === 0) {
        page.history = [
          {
            annotations: deepClone(page.annotations),
            freehandStrokes: deepClone(page.freehandStrokes),
            imageMeta: prevMeta,
          },
        ];
        page.historyIndex = 0;
      } else {
        const curIdx = clamp(page.historyIndex, 0, page.history.length - 1);
        page.history[curIdx] = {
          annotations: deepClone(page.annotations),
          freehandStrokes: deepClone(page.freehandStrokes),
          imageMeta: prevMeta,
        };
        page.historyIndex = curIdx;
      }
    } else {
      this._revokePageBlobUrl(page, { includeHistory: true });
    }

    page.imageUrl = imageUrl || imageDataUrl;
    page.imageDataUrl = imageDataUrl || "";
    page.imageId = "";
    page.imageWidth = Math.max(100, Number(width) || page.imageWidth);
    page.imageHeight = Math.max(100, Number(height) || page.imageHeight);
    if (filename) page.filename = filename;

    // 旋转/裁边后旧坐标不再对齐，清空当前页批注与手绘并作为新历史步压入撤销栈
    page.annotations = [];
    page.freehandStrokes = [];
    const nextMeta = buildImageMetaFromPage(page);

    if (preserveHistory) {
      if (page.historyIndex < page.history.length - 1) {
        page.history = page.history.slice(0, page.historyIndex + 1);
      }
      page.history.push({
        annotations: [],
        freehandStrokes: [],
        imageMeta: nextMeta,
      });
      if (page.history.length > MAX_HISTORY_STEPS) {
        page.history.shift();
      }
      page.historyIndex = page.history.length - 1;
    } else {
      page.history = [{ annotations: [], freehandStrokes: [], imageMeta: nextMeta }];
      page.historyIndex = 0;
    }

    if (this.getActivePage()?.id === page.id) {
      this._loadActivePageIntoState();
      this.notify("page");
    } else {
      this.notify("pages-meta");
    }
    return true;
  }

  /** 切换自由手绘笔归属的四色图层或 V1.9.0 经典荧光黄 */
  setDrawCategory(categoryOrYellow) {
    if (categoryOrYellow === "yellow") {
      this.state.drawCategory = "supplement";
      this.state.drawColorKey = "yellow";
      this.notify("tool");
      return;
    }
    if (!this.state.categories[categoryOrYellow]) return;
    this.state.drawCategory = categoryOrYellow;
    this.state.drawColorKey = categoryOrYellow;
    this.notify("tool");
  }

  /** V1.9.0 更新指定页的暗底（黑底深色图）标记并驱动画布重绘霓虹荧光/亮墨色 */
  setPageDarkBg(pageId, isDarkBg) {
    const found = this.findPageById(pageId);
    if (!found) return false;
    const next = Boolean(isDarkBg);
    if (found.page.isDarkBg === next) return false;
    found.page.isDarkBg = next;
    if (Array.isArray(found.page.history)) {
      const curSnap = found.page.history[found.page.historyIndex];
      if (curSnap?.imageMeta) {
        curSnap.imageMeta.isDarkBg = next;
      }
    }
    if (this.getActivePage()?.id === found.page.id && this.state.image) {
      this.state.image.isDarkBg = next;
      this.notify("annotations");
    } else {
      this.notify("persist-only");
    }
    return true;
  }

  /** V1.6.0 切换自由手绘笔 3 档粗细：thin | medium | thick */
  setDrawWidthLevel(level) {
    if (!DRAW_WIDTH_LEVELS[level]) return;
    if (this.state.drawWidthLevel === level) return;
    this.state.drawWidthLevel = level;
    this.notify("tool");
  }

  /** V1.6.0 同步多笔记本元数据列表与当前激活笔记本 ID */
  setNotebooksMeta(notebooks, activeNotebookId) {
    if (Array.isArray(notebooks) && notebooks.length > 0) {
      this.state.notebooks = notebooks.map((item) => ({
        id: String(item.id),
        name: String(item.name || "未命名笔记本").trim().slice(0, 24) || "未命名笔记本",
        updatedAt: Number(item.updatedAt) || Date.now(),
        pageCount: Math.max(0, Number(item.pageCount) || 0),
      }));
    }
    if (activeNotebookId && this.state.notebooks.some((n) => n.id === activeNotebookId)) {
      this.state.activeNotebookId = activeNotebookId;
    } else if (this.state.notebooks.length > 0) {
      this.state.activeNotebookId = this.state.notebooks[0].id;
    }
    this.notify("notebooks");
  }

  /** V1.6.0 更新指定笔记本的名称/页数/时间戳元数据 */
  setActiveNotebookMeta(notebookId, patch = {}) {
    const id = String(notebookId || this.state.activeNotebookId || "nb_default");
    const idx = this.state.notebooks.findIndex((n) => n.id === id);
    if (idx === -1) return false;
    const prev = this.state.notebooks[idx];
    this.state.notebooks[idx] = {
      ...prev,
      ...patch,
      name:
        patch.name !== undefined
          ? String(patch.name).trim().slice(0, 24) || prev.name
          : prev.name,
      pageCount:
        patch.pageCount !== undefined
          ? Math.max(0, Number(patch.pageCount) || 0)
          : prev.pageCount,
      updatedAt: Number(patch.updatedAt) || Date.now(),
    };
    this.notify("notebooks");
    return true;
  }

  /** 设置学科预设 */
  setSubject(subject) {
    this.state.subject = subject || "general";
    this._flushActivePageFromState();
    this.notify("prefs");
  }

  /** 设置风格预设 */
  setStyle(style) {
    this.state.style = style || "gentle";
    this._flushActivePageFromState();
    this.notify("prefs");
  }

  /** 设置自定义补充要求 */
  setCustomHint(customHint) {
    this.state.customHint = String(customHint || "").slice(0, 120);
    this._flushActivePageFromState();
  }

  /** 切换本地手写/印刷字体预设，实时驱动画布重绘 */
  setFontPreset(presetKey) {
    if (!FONT_PRESETS[presetKey]) return;
    if (this.state.fontPreset === presetKey) return;
    this.state.fontPreset = presetKey;
    this.notify("font");
  }

  /** V1.8.1 循环切换三态引导线：selected（点选）-> all（全显）-> none（隐藏）-> selected */
  cycleArrowMode() {
    const order = ["selected", "all", "none"];
    const curMode = normalizeArrowMode(this.state.arrowMode, this.state.showArrows);
    const curIdx = order.indexOf(curMode);
    const nextMode = order[(curIdx + 1) % order.length];
    this.state.arrowMode = nextMode;
    this.state.showArrows = nextMode === "all";
    this.notify("arrows");
    return nextMode;
  }

  /** 设置三态引导线模式（兼容旧 "auto" 自动迁为 "selected"） */
  setArrowMode(mode) {
    const nextMode = normalizeArrowMode(mode, this.state.showArrows);
    if (this.state.arrowMode === nextMode && this.state.showArrows === (nextMode === "all")) {
      return;
    }
    this.state.arrowMode = nextMode;
    this.state.showArrows = nextMode === "all";
    this.notify("arrows");
  }

  /** 兼容旧切换接口（切到三态循环） */
  toggleShowArrows() {
    return this.cycleArrowMode();
  }

  /** 设置是否显示引导箭头 */
  setShowArrows(flag) {
    const nextMode = flag ? "all" : "none";
    this.setArrowMode(nextMode);
  }

  // ==================== V3.0 挖空遮罩自测与跨页掌握度打卡 ====================

  setClozeMode(enabled) {
    const next = Boolean(enabled) && Boolean(this.state.image);
    if (this.state.clozeMode === next) return;
    this.state.clozeMode = next;
    this.state.revealedClozeIds = [];
    if (next) {
      this.state.activeTool = "select";
      this.state.compareOriginal = false;
      this.state.selectedId = null;
      this.state.selectedIds = [];
    }
    this.notify("cloze");
  }

  toggleClozeReveal(id) {
    if (!id) return;
    const set = new Set(this.state.revealedClozeIds);
    if (set.has(id)) {
      set.delete(id);
    } else {
      set.add(id);
    }
    this.state.revealedClozeIds = Array.from(set);
    this.notify("cloze");
  }

  revealAllCloze() {
    const visibleIds = this.getVisibleAnnotations().map((a) => a.id);
    this.state.revealedClozeIds = visibleIds;
    this.notify("cloze");
  }

  hideAllCloze() {
    this.state.revealedClozeIds = [];
    this.notify("cloze");
  }

  /** 支持跨页实时更新单条批注掌握度（new / fuzzy / mastered） */
  updateAnnotationMastery(pageIndex, annId, nextMastery) {
    const mastery = VALID_MASTERY.has(nextMastery) ? nextMastery : "new";
    const page = this.state.pages[pageIndex];
    if (!page) return false;
    const target = (page.annotations || []).find((a) => a.id === annId);
    if (!target) return false;
    target.mastery = mastery;

    const snap = page.history?.[page.historyIndex];
    const snapAnn = snap?.annotations?.find((a) => a.id === annId);
    if (snapAnn) snapAnn.mastery = mastery;

    if (pageIndex === this.state.activePageIndex) {
      const liveAnn = this.getAnnotationById(annId);
      if (liveAnn) liveAnn.mastery = mastery;
    }
    this.notify("mastery");
    return true;
  }

  /** 汇总整本所有不重复考点标签（按出现频次降序） */
  getAllNotebookTags() {
    const counter = new Map();
    for (const page of this.state.pages) {
      for (const ann of page.annotations || []) {
        for (const tag of ann.tags || []) {
          counter.set(tag, (counter.get(tag) || 0) + 1);
        }
      }
    }
    return Array.from(counter.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"))
      .map(([tag, count]) => ({ tag, count }));
  }

  /** V1.8.0 按四色类别分组汇总整本不重复考点标签（供右侧分类折叠标签栏使用） */
  getAllNotebookTagsByCategory() {
    const groups = {};
    for (const cat of CATEGORY_ORDER) {
      groups[cat] = new Map();
    }
    for (const page of this.state.pages) {
      for (const ann of page.annotations || []) {
        const cat = groups[ann.category] ? ann.category : "supplement";
        for (const tag of ann.tags || []) {
          groups[cat].set(tag, (groups[cat].get(tag) || 0) + 1);
        }
      }
    }
    const result = {};
    for (const cat of CATEGORY_ORDER) {
      result[cat] = Array.from(groups[cat].entries())
        .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"))
        .map(([tag, count]) => ({ tag, count }));
    }
    return result;
  }

  /** 设置加载中状态 */
  setLoading(isLoading, loadingText = "正在处理中…") {
    this.state.isLoading = isLoading;
    this.state.loadingText = loadingText;
    this.notify("loading");
  }

  // ==================== V2.0 多页笔记本核心操作 ====================

  /**
   * 新增一页笔记（默认追加到末尾并切换激活）
   */
  addPage(pageData, { switchTo = true } = {}) {
    this._flushActivePageFromState();
    const page = createNormalizedPage(
      {
        subject: this.state.subject,
        style: this.state.style,
        customHint: this.state.customHint,
        ...pageData,
      },
      this.state.categories
    );
    this.state.pages.push(page);
    if (switchTo || this.state.activePageIndex < 0) {
      this.state.activePageIndex = this.state.pages.length - 1;
      this._loadActivePageIntoState();
      this.notify("page");
    } else {
      this.notify("pages-meta");
    }
    return page;
  }

  /** 切换到指定索引的笔记页（每页保留独立撤销栈） */
  switchPage(index) {
    const targetIdx = Number(index);
    if (
      !Number.isInteger(targetIdx) ||
      targetIdx < 0 ||
      targetIdx >= this.state.pages.length ||
      targetIdx === this.state.activePageIndex
    ) {
      return false;
    }
    this._flushActivePageFromState();
    this.state.activePageIndex = targetIdx;
    this._loadActivePageIntoState();
    this.notify("page");
    return true;
  }

  /** 上下调整页面顺序（delta = -1 上移，+1 下移） */
  movePage(index, delta) {
    return this.reorderPage(index, index + delta);
  }

  /** V1.5.0 拖拽或按钮调整任意两页顺序，保持当前激活页跟着移动不跳页 */
  reorderPage(fromIndex, toIndex) {
    const len = this.state.pages.length;
    if (
      !Number.isInteger(fromIndex) ||
      !Number.isInteger(toIndex) ||
      fromIndex < 0 ||
      fromIndex >= len ||
      toIndex < 0 ||
      toIndex >= len ||
      fromIndex === toIndex
    ) {
      return false;
    }
    this._flushActivePageFromState();
    const activePageId = this.getActivePage()?.id;
    const [moved] = this.state.pages.splice(fromIndex, 1);
    this.state.pages.splice(toIndex, 0, moved);
    if (activePageId) {
      const nextActiveIdx = this.state.pages.findIndex((p) => p.id === activePageId);
      if (nextActiveIdx !== -1) {
        this.state.activePageIndex = nextActiveIdx;
      }
    }
    this.notify("pages-meta");
    return true;
  }

  /** 删除指定页，自动清理该页 ObjectURL 并安全切换邻近页 */
  deletePage(index) {
    if (index < 0 || index >= this.state.pages.length) return false;
    this._flushActivePageFromState();
    const [removed] = this.state.pages.splice(index, 1);
    this._revokePageBlobUrl(removed, { includeHistory: true });

    if (this.state.pages.length === 0) {
      this.state.activePageIndex = -1;
      this._loadActivePageIntoState();
      this.notify("notebook");
      return true;
    }

    if (this.state.activePageIndex === index) {
      this.state.activePageIndex = Math.min(index, this.state.pages.length - 1);
      this._loadActivePageIntoState();
      this.notify("page");
    } else {
      if (this.state.activePageIndex > index) {
        this.state.activePageIndex -= 1;
      }
      this.notify("pages-meta");
    }
    return true;
  }

  /** 后台压缩完成后静默回填页面持久化的 imageDataUrl（同步补齐同 URL 历史快照） */
  updatePageImageDataUrl(pageId, dataUrl, forImageUrl = null) {
    const found = this.findPageById(pageId);
    if (!found || !dataUrl) return;
    const { page } = found;
    if (!forImageUrl || page.imageUrl === forImageUrl) {
      page.imageDataUrl = dataUrl;
    }
    if (Array.isArray(page.history)) {
      for (const snap of page.history) {
        if (snap?.imageMeta && (!forImageUrl || snap.imageMeta.imageUrl === forImageUrl)) {
          snap.imageMeta.imageDataUrl = dataUrl;
        }
      }
    }
    this.notify("persist-only");
  }

  /** 从 IndexedDB 或 .inkmate.json 工程数据整本恢复多页笔记本 */
  hydrateNotebook(notebookData) {
    if (!notebookData || !Array.isArray(notebookData.pages) || notebookData.pages.length === 0) {
      return false;
    }
    // 释放旧页面持有的全部 blob URL
    for (const oldPage of this.state.pages) {
      this._revokePageBlobUrl(oldPage, { includeHistory: true });
    }

    if (notebookData.fontPreset && FONT_PRESETS[notebookData.fontPreset]) {
      this.state.fontPreset = notebookData.fontPreset;
    }
    const normalizedArrow = normalizeArrowMode(notebookData.arrowMode, notebookData.showArrows);
    this.state.arrowMode = normalizedArrow;
    this.state.showArrows = normalizedArrow === "all";
    if (notebookData.usageStats && typeof notebookData.usageStats === "object") {
      this.state.usageStats = {
        calls: Math.max(0, Number(notebookData.usageStats.calls) || 0),
        totalElapsedMs: Math.max(0, Number(notebookData.usageStats.totalElapsedMs) || 0),
        inputTokens: Math.max(0, Number(notebookData.usageStats.inputTokens) || 0),
        outputTokens: Math.max(0, Number(notebookData.usageStats.outputTokens) || 0),
        totalTokens: Math.max(0, Number(notebookData.usageStats.totalTokens) || 0),
        hasEstimated: Boolean(notebookData.usageStats.hasEstimated),
      };
    }

    this.state.pages = notebookData.pages.map((p) =>
      createNormalizedPage(p, this.state.categories)
    );
    this.state.activePageIndex = clamp(
      Number(notebookData.activePageIndex ?? 0),
      0,
      this.state.pages.length - 1
    );
    this._loadActivePageIntoState();
    this.notify("notebook");
    return true;
  }

  /** 导出可供 IndexedDB、.inkmate.json 与本地磁盘保险箱持久化的干净多页快照 */
  exportNotebookSnapshot() {
    this._flushActivePageFromState();
    const serializablePages = this.state.pages.map((page) => ({
      id: page.id,
      filename: page.filename,
      pageSummary: page.pageSummary || "",
      imageDataUrl: page.imageDataUrl || (page.imageUrl.startsWith("data:image/") ? page.imageUrl : ""),
      imageUrl: page.imageDataUrl || (page.imageUrl.startsWith("data:image/") ? page.imageUrl : ""),
      imageId: page.imageId,
      imageWidth: page.imageWidth,
      imageHeight: page.imageHeight,
      isDarkBg: Boolean(page.isDarkBg),
      gridRows: page.gridRows,
      gridCols: page.gridCols,
      annotations: deepClone(page.annotations),
      freehandStrokes: deepClone(page.freehandStrokes),
      layerVisibility: { ...page.layerVisibility },
      subject: page.subject,
      style: page.style,
      customHint: page.customHint,
      lastRunMode: page.lastRunMode,
      lastRunModel: page.lastRunModel,
      createdAt: page.createdAt,
    }));

    return {
      version: "3.0",
      app: "InkMate",
      activePageIndex: this.state.activePageIndex,
      fontPreset: this.state.fontPreset,
      showArrows: Boolean(this.state.showArrows),
      arrowMode: normalizeArrowMode(this.state.arrowMode, this.state.showArrows),
      usageStats: { ...this.state.usageStats },
      pages: serializablePages,
    };
  }

  /** 清空整本笔记，释放所有资源回到空态 */
  clearNotebook() {
    for (const oldPage of this.state.pages) {
      this._revokePageBlobUrl(oldPage, { includeHistory: true });
    }
    this.state.pages = [];
    this.state.activePageIndex = -1;
    this.state.usageStats = {
      calls: 0,
      totalElapsedMs: 0,
      inputTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      hasEstimated: false,
    };
    this._loadActivePageIntoState();
    this.notify("notebook");
  }

  /** 向后兼容旧单页接口：添加为新页并切换激活 */
  setImageSource({ objectUrl, fileName, width, height, image_id = "", grid_rows = 64, grid_cols = 48, imageDataUrl = "" }) {
    return this.addPage(
      {
        filename: fileName,
        imageUrl: objectUrl,
        imageDataUrl,
        imageId: image_id,
        imageWidth: width,
        imageHeight: height,
        gridRows: grid_rows,
        gridCols: grid_cols,
      },
      { switchTo: true }
    );
  }

  /**
   * 填充后端分析返回的元数据与初始批注
   * 支持 targetPageId 防串页；支持 preserveHistory=true 与裁剪/旋转合并为单步历史，1 键直退原图+原批注！
   */
  applyAnalysisResult(payload, targetPageId = null, { preserveHistory = false } = {}) {
    if (payload?.categories) {
      this.setHealthInfo({
        connected: true,
        mode: payload.mode || this.state.mode,
        categories: payload.categories,
      });
    } else if (payload?.mode) {
      this.state.mode = payload.mode;
    }

    const found = targetPageId ? this.findPageById(targetPageId) : null;
    const targetPage = found ? found.page : this.getActivePage();
    if (!targetPage) return;

    if (payload?.image) {
      targetPage.imageId = payload.image.image_id || targetPage.imageId;
      targetPage.imageWidth = payload.image.width || targetPage.imageWidth;
      targetPage.imageHeight = payload.image.height || targetPage.imageHeight;
      if (typeof payload.image.is_dark_bg === "boolean") {
        targetPage.isDarkBg = payload.image.is_dark_bg;
      }
      targetPage.gridRows = payload.image.grid_rows || 64;
      targetPage.gridCols = payload.image.grid_cols || 48;
    }

    const list = Array.isArray(payload?.annotations)
      ? payload.annotations.map((item) => normalizeAnnotation(item, this.state.categories))
      : [];

    targetPage.annotations = list;
    const summaryText = String(payload?.page_summary || "").replace(/\s+/g, " ").trim().slice(0, 18);
    if (summaryText) {
      targetPage.pageSummary = summaryText;
    }
    targetPage.lastRunMode = payload?.mode || this.state.mode;
    targetPage.lastRunModel = String(payload?.model || "");
    const nextMeta = buildImageMetaFromPage(targetPage);

    if (preserveHistory && Array.isArray(targetPage.history) && targetPage.history.length > 0) {
      // 合并到裁剪/旋转刚刚创建的最新历史步中，实现 1 步撤回退回原图+原批注
      const idx = clamp(targetPage.historyIndex, 0, targetPage.history.length - 1);
      targetPage.history[idx] = {
        annotations: deepClone(list),
        freehandStrokes: deepClone(targetPage.freehandStrokes),
        imageMeta: nextMeta,
      };
      targetPage.historyIndex = idx;
    } else {
      targetPage.history = [
        {
          annotations: deepClone(list),
          freehandStrokes: deepClone(targetPage.freehandStrokes),
          imageMeta: nextMeta,
        },
      ];
      targetPage.historyIndex = 0;
    }

    // 仅当目标页仍是当前激活页时才更新当前画布镜像
    const isCurrentActive = this.getActivePage()?.id === targetPage.id;
    if (isCurrentActive) {
      if (payload?.model) {
        this.state.lastRunModel = String(payload.model);
      }
      this._loadActivePageIntoState();
      this.notify("annotations");
    } else {
      this.notify("pages-meta");
    }
  }

  // ==================== 当前页独立快照撤销/重做栈（含裁剪/旋转图片恢复） ====================

  resetHistory(annotationsSnapshot, freehandSnapshot = []) {
    const page = this.getActivePage();
    this.history = [
      {
        annotations: deepClone(annotationsSnapshot),
        freehandStrokes: deepClone(freehandSnapshot),
        imageMeta: page ? buildImageMetaFromPage(page) : null,
      },
    ];
    this.historyIndex = 0;
    this._flushActivePageFromState();
  }

  commitSnapshot() {
    const page = this.getActivePage();
    if (!page) return;
    this._flushActivePageFromState();
    const snap = {
      annotations: deepClone(this.state.annotations),
      freehandStrokes: deepClone(this.state.freehandStrokes),
      imageMeta: buildImageMetaFromPage(page),
    };
    if (this.historyIndex < this.history.length - 1) {
      this.history = this.history.slice(0, this.historyIndex + 1);
    }
    this.history.push(snap);
    if (this.history.length > MAX_HISTORY_STEPS) {
      this.history.shift();
    }
    this.historyIndex = this.history.length - 1;
    this._flushActivePageFromState();
  }

  canUndo() {
    return this.historyIndex > 0;
  }

  canRedo() {
    return this.historyIndex >= 0 && this.historyIndex < this.history.length - 1;
  }

  /** 同步裁剪当前选中 ID 集合，过滤掉已不存在的批注 ID */
  _pruneSelection() {
    const existing = new Set(this.state.annotations.map((a) => a.id));
    this.state.selectedIds = (this.state.selectedIds || []).filter((id) => existing.has(id));
    if (this.state.selectedId && !existing.has(this.state.selectedId)) {
      this.state.selectedId = this.state.selectedIds[this.state.selectedIds.length - 1] || null;
    }
    if (!this.state.selectedId && this.state.selectedIds.length > 0) {
      this.state.selectedId = this.state.selectedIds[this.state.selectedIds.length - 1];
    }
  }

  /** 应用历史快照（若 imageMeta 发生变化则一并还原裁剪/旋转前的原图或新图） */
  _applyHistorySnapshot(snap) {
    const page = this.getActivePage();
    let imageChanged = false;
    if (page && snap?.imageMeta) {
      const m = snap.imageMeta;
      const nextUrl = m.imageUrl || m.imageDataUrl || "";
      const curUrl = page.imageUrl || page.imageDataUrl || "";
      if (
        (nextUrl && nextUrl !== curUrl) ||
        (m.imageWidth && m.imageWidth !== page.imageWidth) ||
        (m.imageHeight && m.imageHeight !== page.imageHeight)
      ) {
        imageChanged = true;
        page.imageUrl = nextUrl || page.imageUrl;
        page.imageDataUrl = m.imageDataUrl || "";
        page.imageId = m.imageId || "";
        page.imageWidth = Math.max(100, Number(m.imageWidth) || page.imageWidth);
        page.imageHeight = Math.max(100, Number(m.imageHeight) || page.imageHeight);
        if (typeof m.isDarkBg === "boolean") {
          page.isDarkBg = m.isDarkBg;
        }
        if (m.pageSummary !== undefined) {
          page.pageSummary = String(m.pageSummary || "");
        }
        const displayUrl = page.imageUrl || page.imageDataUrl;
        this.state.image = {
          image_id: page.imageId,
          width: page.imageWidth,
          height: page.imageHeight,
          isDarkBg: Boolean(page.isDarkBg),
          grid_rows: page.gridRows,
          grid_cols: page.gridCols,
          objectUrl: displayUrl,
          fileName: page.filename,
        };
        this.state.imageUrl = displayUrl;
        this.state.imageId = page.imageId;
        this.state.imageWidth = page.imageWidth;
        this.state.imageHeight = page.imageHeight;
      }
    }

    this.state.annotations = deepClone(snap.annotations || []);
    this.state.freehandStrokes = deepClone(snap.freehandStrokes || []);
    this._pruneSelection();
    this._flushActivePageFromState();
    this.notify(imageChanged ? "history-image" : "history");
    return { ok: true, imageChanged };
  }

  undo() {
    if (!this.canUndo()) return false;
    this.historyIndex -= 1;
    const snap = this.history[this.historyIndex];
    return this._applyHistorySnapshot(snap);
  }

  redo() {
    if (!this.canRedo()) return false;
    this.historyIndex += 1;
    const snap = this.history[this.historyIndex];
    return this._applyHistorySnapshot(snap);
  }

  // ==================== 单页批注与自由笔迹增删改 ====================

  getAnnotationById(id) {
    return this.state.annotations.find((item) => item.id === id) || null;
  }

  getSelectedAnnotation() {
    return this.state.selectedId ? this.getAnnotationById(this.state.selectedId) : null;
  }

  /** V1.5.0 获取当前所有选中的批注对象数组 */
  getSelectedAnnotations() {
    const idSet = new Set(this.state.selectedIds || []);
    if (idSet.size === 0 && this.state.selectedId) {
      idSet.add(this.state.selectedId);
    }
    return this.state.annotations.filter((item) => idSet.has(item.id));
  }

  /** 单选批注（100% 向后兼容，自动同步 selectedIds） */
  selectAnnotation(id) {
    const nextId = id || null;
    const nextIds = nextId ? [nextId] : [];
    const sameSingle =
      this.state.selectedId === nextId &&
      this.state.selectedIds.length === nextIds.length &&
      this.state.selectedIds[0] === nextIds[0];
    if (sameSingle) return;
    this.state.selectedId = nextId;
    this.state.selectedIds = nextIds;
    this.notify("selection");
  }

  /** V1.5.0 Shift + 点击增减多选，同步更新 selectedId 为最后选中的项 */
  toggleSelectAnnotation(id) {
    if (!id || !this.getAnnotationById(id)) return;
    const current = Array.isArray(this.state.selectedIds) ? [...this.state.selectedIds] : [];
    const idx = current.indexOf(id);
    if (idx !== -1) {
      current.splice(idx, 1);
    } else {
      current.push(id);
    }
    this.state.selectedIds = current;
    this.state.selectedId = current.length > 0 ? current[current.length - 1] : null;
    this.notify("selection");
  }

  /** V1.5.0 直接设置多选批注 ID 列表 */
  setSelectedIds(ids) {
    const existing = new Set(this.state.annotations.map((a) => a.id));
    const unique = [];
    const seen = new Set();
    for (const id of ids || []) {
      if (id && existing.has(id) && !seen.has(id)) {
        seen.add(id);
        unique.push(id);
      }
    }
    this.state.selectedIds = unique;
    this.state.selectedId = unique.length > 0 ? unique[unique.length - 1] : null;
    this.notify("selection");
  }

  /** V1.5.0 批量更新多条批注并单步写入撤销栈（一次 Ctrl+Z 整组撤回） */
  batchUpdateAnnotations(ids, updaterFn, { recordHistory = true, reason = "annotations" } = {}) {
    const idSet = new Set(ids || []);
    if (idSet.size === 0 || typeof updaterFn !== "function") return [];

    const updatedList = [];
    for (let i = 0; i < this.state.annotations.length; i += 1) {
      const current = this.state.annotations[i];
      if (!idSet.has(current.id)) continue;

      const patch = updaterFn(current);
      if (!patch || typeof patch !== "object") continue;

      const next = {
        ...current,
        ...patch,
        anchor: patch.anchor ? { ...current.anchor, ...patch.anchor } : current.anchor,
        box: patch.box ? { ...current.box, ...patch.box } : current.box,
      };
      if (patch.category && !patch.color && this.state.categories[patch.category]) {
        next.color = this.state.categories[patch.category].color;
      }
      if (typeof next.font_size === "number") {
        next.font_size = clamp(Math.round(next.font_size), MIN_FONT_SIZE, MAX_FONT_SIZE);
      }
      if (typeof next.rotation === "number") {
        next.rotation = clamp(next.rotation, -8, 8);
      }
      this.state.annotations[i] = next;
      updatedList.push(next);
    }

    if (updatedList.length === 0) return [];
    this._flushActivePageFromState();
    if (recordHistory) {
      this.commitSnapshot();
    }
    this.notify(reason);
    return updatedList;
  }

  /** V1.5.0 批量删除多条批注并单步写入撤销栈（一次 Ctrl+Z 整组恢复） */
  batchDeleteAnnotations(ids) {
    const idSet = new Set(ids || []);
    if (idSet.size === 0) return 0;
    const before = this.state.annotations.length;
    this.state.annotations = this.state.annotations.filter((item) => !idSet.has(item.id));
    const removedCount = before - this.state.annotations.length;
    if (removedCount === 0) return 0;

    this._pruneSelection();
    this.commitSnapshot();
    this.notify("annotations");
    return removedCount;
  }

  updateAnnotation(id, patch, { recordHistory = true, reason = "annotations" } = {}) {
    const idx = this.state.annotations.findIndex((item) => item.id === id);
    if (idx === -1) return null;

    const current = this.state.annotations[idx];
    const next = {
      ...current,
      ...patch,
      anchor: patch.anchor ? { ...current.anchor, ...patch.anchor } : current.anchor,
      box: patch.box ? { ...current.box, ...patch.box } : current.box,
    };

    if (patch.category && !patch.color && this.state.categories[patch.category]) {
      next.color = this.state.categories[patch.category].color;
    }

    this.state.annotations[idx] = next;
    this._flushActivePageFromState();
    if (recordHistory) {
      this.commitSnapshot();
    }
    this.notify(reason);
    return next;
  }

  addAnnotation(rawAnnotation) {
    const normalized = normalizeAnnotation(rawAnnotation, this.state.categories);
    this.state.annotations.push(normalized);
    this.state.visibleLayers[normalized.category] = true;
    this.state.layerVisibility[normalized.category] = true;
    this.state.compareOriginal = false;
    this.state.selectedId = normalized.id;
    this.state.selectedIds = [normalized.id];
    this.commitSnapshot();
    this.notify("annotations");
    return normalized;
  }

  appendAnnotations(rawAnnotations, targetPageId = null) {
    if (!Array.isArray(rawAnnotations) || rawAnnotations.length === 0) return [];
    const added = rawAnnotations.map((item) =>
      normalizeAnnotation(item, this.state.categories)
    );

    const found = targetPageId ? this.findPageById(targetPageId) : null;
    const activePage = this.getActivePage();
    if (found && activePage && found.page.id !== activePage.id) {
      // 用户在局部精批等待期间切走了页面，精准追加到原页不串页
      found.page.annotations.push(...added);
      found.page.history.push({
        annotations: deepClone(found.page.annotations),
        freehandStrokes: deepClone(found.page.freehandStrokes),
      });
      found.page.historyIndex = found.page.history.length - 1;
      this.notify("pages-meta");
      return added;
    }

    for (const item of added) {
      this.state.annotations.push(item);
      this.state.visibleLayers[item.category] = true;
      this.state.layerVisibility[item.category] = true;
    }
    this.state.compareOriginal = false;
    this.state.selectedId = added[0].id;
    this.state.selectedIds = [added[0].id];
    this.commitSnapshot();
    this.notify("annotations");
    return added;
  }

  appendFollowupMessage(annId, { role, text }) {
    const ann = this.getAnnotationById(annId);
    if (!ann) return null;
    if (!Array.isArray(ann.followups)) {
      ann.followups = [];
    }
    const entry = {
      role: role === "user" ? "user" : "assistant",
      text: String(text || ""),
    };
    ann.followups.push(entry);
    if (this.historyIndex >= 0 && this.history[this.historyIndex]) {
      const snapAnn = this.history[this.historyIndex].annotations.find((a) => a.id === annId);
      if (snapAnn) {
        if (!Array.isArray(snapAnn.followups)) snapAnn.followups = [];
        snapAnn.followups.push({ ...entry });
      }
    }
    this._flushActivePageFromState();
    this.notify("followup");
    return entry;
  }

  addFreehandStroke(rawStroke) {
    const stroke = normalizeFreehandStroke(rawStroke, this.state.categories);
    if (stroke.points.length < 2) return null;
    this.state.freehandStrokes.push(stroke);
    this.state.visibleLayers[stroke.category] = true;
    this.state.layerVisibility[stroke.category] = true;
    this.state.compareOriginal = false;
    this.commitSnapshot();
    this.notify("freehand");
    return stroke;
  }

  removeFreehandStrokes(idSetOrArray) {
    const ids = new Set(idSetOrArray || []);
    if (ids.size === 0) return 0;
    const before = this.state.freehandStrokes.length;
    this.state.freehandStrokes = this.state.freehandStrokes.filter((s) => !ids.has(s.id));
    const removed = before - this.state.freehandStrokes.length;
    if (removed > 0) {
      this.commitSnapshot();
      this.notify("freehand");
    }
    return removed;
  }

  setCompareOriginal(flag) {
    const next = Boolean(flag);
    if (this.state.compareOriginal === next) return;
    this.state.compareOriginal = next;
    this.notify("layers");
  }

  deleteAnnotation(id) {
    const idx = this.state.annotations.findIndex((item) => item.id === id);
    if (idx === -1) return false;
    this.state.annotations.splice(idx, 1);
    this._pruneSelection();
    this.commitSnapshot();
    this.notify("annotations");
    return true;
  }

  replaceAnnotations(newAnnotations) {
    const normalized = newAnnotations.map((item) =>
      normalizeAnnotation(item, this.state.categories)
    );
    this.state.annotations = normalized;
    this._pruneSelection();
    this.commitSnapshot();
    this.notify("annotations");
  }

  toggleLayer(category) {
    if (!(category in this.state.visibleLayers)) return;
    const nextVal = !this.state.visibleLayers[category];
    this.state.visibleLayers[category] = nextVal;
    this.state.layerVisibility[category] = nextVal;
    if (this.state.compareOriginal) {
      this.state.compareOriginal = false;
    }
    this._flushActivePageFromState();
    this.notify("layers");
  }

  toggleCompareOriginal() {
    this.state.compareOriginal = !this.state.compareOriginal;
    this.notify("layers");
  }

  setZoom(nextZoom) {
    const clamped = Math.round(clamp(nextZoom, 0.25, 4.0) * 1000) / 1000;
    if (clamped === this.state.zoom) return;
    this.state.zoom = clamped;
    this.notify("zoom");
  }

  getVisibleAnnotations() {
    if (this.state.compareOriginal) return [];
    return this.state.annotations.filter(
      (ann) => ann.visible !== false && this.state.visibleLayers[ann.category] !== false
    );
  }

  getCategoryCounts() {
    const counts = {
      correction: 0,
      supplement: 0,
      encouragement: 0,
      inspiration: 0,
    };
    for (const ann of this.state.annotations) {
      if (ann.category in counts) {
        counts[ann.category] += 1;
      }
    }
    return counts;
  }

  /** 获取整本所有页的复习项总数（错题 + 紫启发 + 蓝补充），用于顶部复习中心徽标 */
  getNotebookReviewCount() {
    let total = 0;
    for (const page of this.state.pages) {
      const anns = Array.isArray(page.annotations) ? page.annotations : [];
      for (const ann of anns) {
        if (
          ann.category === "correction" ||
          ann.category === "inspiration" ||
          ann.category === "supplement"
        ) {
          total += 1;
        }
      }
    }
    return total;
  }

  suggestManualPlacement() {
    // V1.8.0 手动新增批注默认也整齐排在右侧图外画布（x = 1.045），不压原图字迹，用户可自由拖入图内
    const boxW = 0.34;
    const boxH = 0.09;
    const boxX = 1.045;
    let targetY = 0.12;
    const rightSideAnns = this.state.annotations
      .filter((a) => a.box && a.box.x >= 0.95)
      .sort((a, b) => a.box.y - b.box.y);

    if (rightSideAnns.length > 0) {
      const last = rightSideAnns[rightSideAnns.length - 1];
      targetY = clamp(last.box.y + Math.max(0.08, last.box.h) + 0.024, 0.04, 0.92);
    }

    const anchorY = clamp(targetY + 0.015, 0.06, 0.88);
    return {
      anchor: {
        x: 0.48,
        y: anchorY,
        w: 0.16,
        h: 0.042,
      },
      box: {
        x: boxX,
        y: targetY,
        w: boxW,
        h: boxH,
      },
    };
  }
}

export const store = new AppStore();
