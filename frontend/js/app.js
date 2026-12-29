/**
 * 墨伴 InkMate V2.0 主控应用模块
 * 负责多页笔记本管理、IndexedDB 防抖自动持久化与 .inkmate.json 工程导入导出、
 * 整本多页 PDF 导出、三合一复习中心（错题本/Anki 自测/成长墙）、
 * 多模型 API 通信、局部框选精批、单条追问 AI、自由手绘/橡皮擦、高频手势与手机扫码秒传。
 */

import {
  CATEGORY_ORDER,
  DEFAULT_FONT_SIZE,
  MARK_TYPE_LABELS,
  MAX_FONT_SIZE,
  MIN_FONT_SIZE,
  clamp,
  getFontFamilyByPreset,
  isAnnotationOutsideImage,
  normalizeArrowMode,
  normalizeTags,
  store,
} from "./state.js";
import {
  AnnotationRenderer,
  buildLocalFullStrokes,
  getRenderScale,
  rebuildArrowStrokes,
} from "./renderer.js";
import {
  copyMergedPngToClipboard,
  copyOverlayPngToClipboard,
  exportMergedPng,
  exportNotebookToPdf,
  exportOverlayPng,
  renderPageToBlob,
  triggerBlobDownload,
} from "./exporter.js";
import {
  clearNotebookDB,
  compressImageUrlToDataUrl,
  deleteNotebookById,
  exportProjectFile,
  listNotebooksMeta,
  loadNotebookById,
  parseProjectFile,
  saveNotebookById,
  saveNotebooksIndex,
} from "./storage.js";
import {
  ReviewCenterController,
  exportNotebookMarkdownFile,
  stopSpeechPlayback,
  toggleSpeakText,
} from "./review.js";

// ==================== DOM 引用收集 ====================
const dom = {
  appShell: document.querySelector(".app-shell"),
  modeBadge: document.getElementById("mode-badge"),
  btnUpload: document.getElementById("btn-upload"),
  selectAnalyzeMode: document.getElementById("select-analyze-mode"),
  btnMobileSync: document.getElementById("btn-mobile-sync"),
  btnDropzoneUpload: document.getElementById("btn-dropzone-upload"),
  fileInput: document.getElementById("file-input"),

  selectSubject: document.getElementById("select-subject"),
  selectStyle: document.getElementById("select-style"),
  inputCustomHint: document.getElementById("input-custom-hint"),
  btnReanalyze: document.getElementById("btn-reanalyze"),
  btnToolSelect: document.getElementById("btn-tool-select"),
  btnToolPen: document.getElementById("btn-tool-pen"),
  btnToolHighlighter: document.getElementById("btn-tool-highlighter"),
  btnToolEraser: document.getElementById("btn-tool-eraser"),
  selectDrawCategory: document.getElementById("select-draw-category"),
  btnStrokeThin: document.getElementById("btn-stroke-thin"),
  btnStrokeMedium: document.getElementById("btn-stroke-medium"),
  btnStrokeThick: document.getElementById("btn-stroke-thick"),
  selectFontPreset: document.getElementById("select-font-preset"),
  btnToggleArrows: document.getElementById("btn-toggle-arrows"),
  btnRotatePage: document.getElementById("btn-rotate-page"),
  btnCropPage: document.getElementById("btn-crop-page"),
  btnExportMenu: document.getElementById("btn-export-menu"),
  menuExport: document.getElementById("menu-export"),
  btnProjectMenu: document.getElementById("btn-project-menu"),
  menuProject: document.getElementById("menu-project"),
  btnExportProject: document.getElementById("btn-export-project"),
  btnImportProject: document.getElementById("btn-import-project"),
  btnBackupSave: document.getElementById("btn-backup-save"),
  btnBackupOpen: document.getElementById("btn-backup-open"),
  inputImportProject: document.getElementById("input-import-project"),

  layerToggles: document.getElementById("layer-toggles"),
  btnSplitCompare: document.getElementById("btn-split-compare"),
  btnClozeMode: document.getElementById("btn-cloze-mode"),
  btnUndo: document.getElementById("btn-undo"),
  btnRedo: document.getElementById("btn-redo"),
  btnRegionMode: document.getElementById("btn-region-mode"),
  btnAddAnnotation: document.getElementById("btn-add-annotation"),
  btnRelayout: document.getElementById("btn-relayout"),
  btnCopyMerged: document.getElementById("btn-copy-merged"),
  btnExportPreview: document.getElementById("btn-export-preview"),
  btnExportMerged: document.getElementById("btn-export-merged"),
  btnExportOverlay: document.getElementById("btn-export-overlay"),
  btnCopyTransparent: document.getElementById("btn-copy-transparent"),
  btnExportPdf: document.getElementById("btn-export-pdf"),
  btnExportMarkdown: document.getElementById("btn-export-markdown"),
  btnReviewCenter: document.getElementById("btn-review-center"),
  reviewBadge: document.getElementById("review-badge"),
  btnFocusMode: document.getElementById("btn-focus-mode"),
  btnExitFocus: document.getElementById("btn-exit-focus"),

  // V2.0 左侧多页笔记栏 & V1.6.0 学科多笔记本切换条
  pagesSidebar: document.getElementById("pages-sidebar"),
  btnTogglePages: document.getElementById("btn-toggle-pages"),
  notebookSwitcher: document.getElementById("notebook-switcher"),
  selectNotebook: document.getElementById("select-notebook"),
  btnNotebookAdd: document.getElementById("btn-notebook-add"),
  btnNotebookRename: document.getElementById("btn-notebook-rename"),
  btnNotebookDelete: document.getElementById("btn-notebook-delete"),
  btnAddPages: document.getElementById("btn-add-pages"),
  inputAddPages: document.getElementById("input-add-pages"),
  pagesList: document.getElementById("pages-list"),
  btnClearNotebook: document.getElementById("btn-clear-notebook"),

  canvasViewport: document.getElementById("canvas-viewport"),
  dragOverlay: document.getElementById("drag-overlay"),
  emptyDropzone: document.getElementById("empty-dropzone"),
  splitOriginalPane: document.getElementById("split-original-pane"),
  splitOriginalScroll: document.getElementById("split-original-scroll"),
  splitOriginalCanvas: document.getElementById("split-original-canvas"),
  splitOriginalImg: document.getElementById("split-original-img"),
  stageScroll: document.getElementById("stage-scroll"),
  stageWrapper: document.getElementById("stage-wrapper"),
  stageCanvas: document.getElementById("stage-canvas"),
  noteImage: document.getElementById("note-image"),
  annotationSvg: document.getElementById("annotation-svg"),
  inlineEditorOverlay: document.getElementById("inline-editor-overlay"),
  inlineEditorTextarea: document.getElementById("inline-editor-textarea"),
  // V1.4.0 选中批注就地悬浮微工具条（V1.5.0 扩展多选批量模式）
  floatingAnnBar: document.getElementById("floating-ann-bar"),
  fabMultiCount: document.getElementById("fab-multi-count"),
  fabFontDec: document.getElementById("fab-font-dec"),
  fabFontInc: document.getElementById("fab-font-inc"),
  fabMarkType: document.getElementById("fab-mark-type"),
  fabFollowup: document.getElementById("fab-followup"),
  fabSpeak: document.getElementById("fab-speak"),
  fabCopy: document.getElementById("fab-copy"),
  fabToggleVisible: document.getElementById("fab-toggle-visible"),
  fabDelete: document.getElementById("fab-delete"),
  compareBanner: document.getElementById("compare-banner"),
  clozeBanner: document.getElementById("cloze-banner"),
  clozeProgressText: document.getElementById("cloze-progress-text"),
  btnClozeHideAll: document.getElementById("btn-cloze-hide-all"),
  btnClozeRevealAll: document.getElementById("btn-cloze-reveal-all"),
  btnClozeExit: document.getElementById("btn-cloze-exit"),
  loadingOverlay: document.getElementById("loading-overlay"),
  loadingText: document.getElementById("loading-text"),
  loadingElapsed: document.getElementById("loading-elapsed"),
  loadingSteps: document.getElementById("loading-steps"),
  btnCancelAnalyze: document.getElementById("btn-cancel-analyze"),

  zoomControls: document.getElementById("zoom-controls"),
  btnZoomOut: document.getElementById("btn-zoom-out"),
  zoomLabel: document.getElementById("zoom-label"),
  btnZoomIn: document.getElementById("btn-zoom-in"),
  btnZoomFit: document.getElementById("btn-zoom-fit"),
  usagePill: document.getElementById("usage-pill"),
  btnShortcutsHelp: document.getElementById("btn-shortcuts-help"),

  // V1.4.0 放大迷你导航小地图与快捷键速查弹窗
  canvasMinimap: document.getElementById("canvas-minimap"),
  btnMinimapToggle: document.getElementById("btn-minimap-toggle"),
  minimapBody: document.getElementById("minimap-body"),
  minimapImg: document.getElementById("minimap-img"),
  minimapViewportBox: document.getElementById("minimap-viewport-box"),
  shortcutsModal: document.getElementById("shortcuts-modal"),
  btnCloseShortcuts: document.getElementById("btn-close-shortcuts"),

  // V1.6.0 导出预览与画质弹窗
  exportPreviewModal: document.getElementById("export-preview-modal"),
  btnCloseExportPreview: document.getElementById("btn-close-export-preview"),
  exportPreviewImg: document.getElementById("export-preview-img"),
  exportPreviewMeta: document.getElementById("export-preview-meta"),
  selectExportQuality: document.getElementById("select-export-quality"),
  selectExportContent: document.getElementById("select-export-content"),
  chkExportArrows: document.getElementById("chk-export-arrows"),
  btnPreviewCopy: document.getElementById("btn-preview-copy"),
  btnPreviewDownload: document.getElementById("btn-preview-download"),

  inspectorResizer: document.getElementById("inspector-resizer"),
  inspectorPanel: document.getElementById("inspector-panel"),
  btnPageFontDec: document.getElementById("btn-page-font-dec"),
  btnPageFontInc: document.getElementById("btn-page-font-inc"),
  totalCountBadge: document.getElementById("total-count-badge"),
  noteMetaInfo: document.getElementById("note-meta-info"),
  editorSection: document.getElementById("editor-section"),
  selectedBadge: document.getElementById("selected-badge"),
  btnSpeakAnnotation: document.getElementById("btn-speak-annotation"),
  btnDeselect: document.getElementById("btn-deselect"),
  propText: document.getElementById("prop-text"),
  quickStickerBar: document.getElementById("quick-sticker-bar"),
  propMasteryGroup: document.getElementById("prop-mastery-group"),
  propTags: document.getElementById("prop-tags"),
  propCategoryGroup: document.getElementById("prop-category-group"),
  propMarkType: document.getElementById("prop-mark-type"),
  propFontSize: document.getElementById("prop-font-size"),
  propFontSizeVal: document.getElementById("prop-font-size-val"),
  propRotation: document.getElementById("prop-rotation"),
  propRotationVal: document.getElementById("prop-rotation-val"),
  btnToggleItemVisible: document.getElementById("btn-toggle-item-visible"),
  btnDeleteAnnotation: document.getElementById("btn-delete-annotation"),
  followupSection: document.getElementById("followup-section"),
  followupCount: document.getElementById("followup-count"),
  followupChips: document.getElementById("followup-chips"),
  followupThread: document.getElementById("followup-thread"),
  inputFollowup: document.getElementById("input-followup"),
  btnSendFollowup: document.getElementById("btn-send-followup"),
  inputGlobalSearch: document.getElementById("input-global-search"),
  btnClearSearch: document.getElementById("btn-clear-search"),
  tagFilterWrap: document.getElementById("tag-filter-wrap"),
  tagFilterBar: document.getElementById("tag-filter-bar"),
  btnToggleTags: document.getElementById("btn-toggle-tags"),
  listSectionTitle: document.getElementById("list-section-title"),
  annotationList: document.getElementById("annotation-list"),

  // V3.0 画布右键快捷菜单与本地磁盘备份保险箱弹窗
  contextMenu: document.getElementById("context-menu"),
  ctxItemMastery: document.getElementById("ctx-item-mastery"),
  ctxItemVisible: document.getElementById("ctx-item-visible"),
  backupModal: document.getElementById("backup-modal"),
  btnCloseBackupModal: document.getElementById("btn-close-backup-modal"),
  backupList: document.getElementById("backup-list"),
  btnBackupRefresh: document.getElementById("btn-backup-refresh"),
  btnBackupSaveNow: document.getElementById("btn-backup-save-now"),

  mobileSyncModal: document.getElementById("mobile-sync-modal"),
  btnCloseMobileModal: document.getElementById("btn-close-mobile-modal"),
  mobileQrBox: document.getElementById("mobile-qr-box"),
  mobileUploadUrl: document.getElementById("mobile-upload-url"),
  mobileSyncStatus: document.getElementById("mobile-sync-status"),
  btnRefreshMobileQr: document.getElementById("btn-refresh-mobile-qr"),

  // V2.0 三合一复习中心弹窗引用
  reviewModal: document.getElementById("review-modal"),
  btnCloseReviewModal: document.getElementById("btn-close-review-modal"),
  chkOnlyUnmastered: document.getElementById("chk-only-unmastered"),
  tabBtnMistakes: document.getElementById("tab-btn-mistakes"),
  tabBtnFlashcards: document.getElementById("tab-btn-flashcards"),
  tabBtnGrowth: document.getElementById("tab-btn-growth"),
  tabPanelMistakes: document.getElementById("tab-panel-mistakes"),
  tabPanelFlashcards: document.getElementById("tab-panel-flashcards"),
  tabPanelGrowth: document.getElementById("tab-panel-growth"),
  mistakesSummary: document.getElementById("mistakes-summary"),
  mistakesList: document.getElementById("mistakes-list"),
  btnExportMistakesMd: document.getElementById("btn-export-mistakes-md"),
  btnPrintMistakes: document.getElementById("btn-print-mistakes"),
  flashcardFront: document.getElementById("flashcard-front"),
  flashcardBack: document.getElementById("flashcard-back"),
  btnPrevCard: document.getElementById("btn-prev-card"),
  btnFlipCard: document.getElementById("btn-flip-card"),
  btnSpeakCard: document.getElementById("btn-speak-card"),
  btnNextCard: document.getElementById("btn-next-card"),
  flashcardCounter: document.getElementById("flashcard-counter"),
  btnExportAnki: document.getElementById("btn-export-anki"),
  growthMasteryProgress: document.getElementById("growth-mastery-progress"),
  growthStatsGrid: document.getElementById("growth-stats-grid"),
  growthDistribution: document.getElementById("growth-distribution"),
  encouragementWall: document.getElementById("encouragement-wall"),

  toastContainer: document.getElementById("toast-container"),

  countBadges: {
    correction: document.getElementById("count-correction"),
    supplement: document.getElementById("count-supplement"),
    encouragement: document.getElementById("count-encouragement"),
    inspiration: document.getElementById("count-inspiration"),
  },
};

// ==================== 后端 API 接口契约 ====================
async function parseErrorDetail(res, fallbackPrefix) {
  let detail = `${fallbackPrefix}（HTTP ${res.status}）`;
  try {
    const errJson = await res.json();
    if (errJson?.detail) detail = errJson.detail;
  } catch {
    // 忽略非 JSON 错误体
  }
  return detail;
}

async function apiGetHealth() {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error(await parseErrorDetail(res, "健康检查失败"));
  return res.json();
}

async function apiAnalyzeNote(
  file,
  { mode = "auto", subject = "general", style = "gentle", customHint = "", signal } = {}
) {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("mode", mode || "auto");
  formData.append("subject", subject || "general");
  formData.append("style", style || "gentle");
  formData.append("custom_hint", String(customHint || "").trim().slice(0, 120));
  const res = await fetch("/api/notes/analyze", {
    method: "POST",
    body: formData,
    signal,
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "分析失败"));
  return res.json();
}

async function apiAnalyzeRegion(payload, signal) {
  const res = await fetch("/api/notes/analyze_region", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "局部框选精批失败"));
  return res.json();
}

async function apiFollowup(payload) {
  const res = await fetch("/api/notes/followup", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "追问请求失败"));
  return res.json();
}

async function apiRelayoutNotes(
  imageId,
  annotations,
  { preferMarginOutside = true, imageWidth = null, imageHeight = null } = {}
) {
  const payload = {
    image_id: imageId,
    annotations,
    prefer_margin_outside: Boolean(preferMarginOutside),
  };
  if (Number.isFinite(imageWidth) && imageWidth > 0) {
    payload.image_width = Math.round(imageWidth);
  }
  if (Number.isFinite(imageHeight) && imageHeight > 0) {
    payload.image_height = Math.round(imageHeight);
  }
  const res = await fetch("/api/notes/relayout", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "智能重排失败"));
  return res.json();
}

async function apiPreviewInk(ann) {
  const res = await fetch("/api/ink/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      annotation_id: ann.id,
      category: ann.category,
      mark_type: ann.mark_type,
      anchor: ann.anchor,
      box: ann.box,
    }),
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "笔迹预览失败"));
  return res.json();
}

async function apiGetMobileSession() {
  const res = await fetch("/api/mobile/session");
  if (!res.ok) throw new Error(await parseErrorDetail(res, "获取扫码会话失败"));
  return res.json();
}

async function apiPollMobileSession(sid) {
  const res = await fetch(`/api/mobile/poll/${encodeURIComponent(sid)}`);
  if (!res.ok) throw new Error(await parseErrorDetail(res, "轮询手机状态失败"));
  return res.json();
}

async function apiListBackups() {
  const res = await fetch("/api/backups");
  if (!res.ok) throw new Error(await parseErrorDetail(res, "读取本地备份列表失败"));
  return res.json();
}

async function apiSaveBackup(title, project) {
  const res = await fetch("/api/backups", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, project }),
  });
  if (!res.ok) throw new Error(await parseErrorDetail(res, "保存到本地保险箱失败"));
  return res.json();
}

async function apiLoadBackup(name) {
  const res = await fetch(`/api/backups/${encodeURIComponent(name)}`);
  if (!res.ok) throw new Error(await parseErrorDetail(res, "从本地保险箱恢复失败"));
  return res.json();
}

// ==================== 轻提示工具（V1.9.0 防刷屏堆叠：同类合并 + 最多同时显示 2 条） ====================
function deriveToastMergeKey(message) {
  const text = String(message || "");
  if (text.startsWith("已同步放大本页") || text.startsWith("已同步缩小本页") || text.startsWith("本页全部批注已达")) {
    return "page-font-adjust";
  }
  if (text.startsWith("引导线已切")) {
    return "arrow-mode-switch";
  }
  return text;
}

function showToast(message, type = "info", durationMs = 3200) {
  const container = dom.toastContainer;
  if (!container) return;

  const mergeKey = deriveToastMergeKey(message);
  const cls = `toast${type === "error" ? " is-error" : type === "success" ? " is-success" : ""}`;
  const lastEl = container.lastElementChild;

  // 若最新一条与本次完全相同或属同类高频操作，原地复用并重置定时器，绝不叠罗汉
  if (lastEl && lastEl.dataset.toastKey === mergeKey) {
    lastEl.className = cls;
    lastEl.textContent = message;
    if (lastEl._toastTimer) clearTimeout(lastEl._toastTimer);
    lastEl._toastTimer = setTimeout(() => {
      lastEl.remove();
    }, durationMs);
    return;
  }

  // 严格限制最多同时显示 2 条轻提示，超出自动移除最旧一条
  while (container.children.length >= 2) {
    const oldest = container.firstElementChild;
    if (!oldest) break;
    if (oldest._toastTimer) clearTimeout(oldest._toastTimer);
    oldest.remove();
  }

  const el = document.createElement("div");
  el.className = cls;
  el.dataset.toastKey = mergeKey;
  el.textContent = message;
  container.appendChild(el);
  el._toastTimer = setTimeout(() => {
    el.remove();
  }, durationMs);
}

function formatDurationSeconds(elapsedMs, fallbackStartMs) {
  const ms = typeof elapsedMs === "number" && elapsedMs > 0 ? elapsedMs : Date.now() - fallbackStartMs;
  return `${Math.max(0.1, ms / 1000).toFixed(1)}s`;
}

// ==================== 渲染器、复习中心与运行会话状态 ====================
let inlineEditingId = null;
let textCommitTimer = null;
let textDirtyBeforeCommit = false;
let nudgeCommitTimer = null;
let nudgeDirty = false;
let dragFileCounter = 0;

// 按页 ID 与 imageUrl 缓存原图 File 对象（支持撤回裁剪/旋转后秒还原原图 File 继续重析或再裁剪）
const pageFileMap = new Map();
const pageFileByImageUrl = new Map();

// IndexedDB 自动防抖持久化定时器
let autoSaveTimer = null;

// 三阶段分析进度与取消控制
let activeAnalyzeController = null;
let progressTimer = null;
let progressStartMs = 0;
let isAnalyzeProgressActive = false;

// 追问请求状态
let isFollowupBusy = false;

// 手机扫码传图轮询状态
let mobileSessionId = null;
let mobilePollTimer = null;
let isMobileFetchingImage = false;

// 高频手势与 V1.8.0 专注/并排分屏/搜索/分类标签状态
let isSpaceDown = false;
let panDragState = null;
let splitOrigPanState = null;
let isFocusMode = false;
let isSplitCompareActive = false;
let isSyncingSplitScroll = false;
let globalSearchQuery = "";
let activeTagFilter = ""; // V3.0 跨页考点标签筛选
const expandedTagCategories = new Set(); // V1.8.1 纯上下垂直手风琴已展开的颜色分类（默认全收起）
let contextMenuTargetId = null;
// V1.4.0 / V1.5.0 悬浮微工具条、迷你小地图、页卡拖拽排序与布局记忆状态
const PAGE_DRAG_MIME = "application/x-inkmate-page-index";
const LAYOUT_PREFS_KEY = "inkmate_layout_prefs";
let isRendererDragging = false;
let isDraggingMinimap = false;
let isMinimapCollapsed = false;
let stageOverlaySyncRaf = null;
let draggingPageIndex = null;
let isResizingInspector = false;
// V1.6.0 导出预览弹窗状态（释放旧预览 URL 防内存泄漏）
let exportPreviewObjectUrl = "";
let exportPreviewLastResult = null;
let exportPreviewSeq = 0;

/** V1.5.0 读取本地记住的右侧栏宽度与左侧页栏折叠态 */
function loadLayoutPrefs() {
  try {
    const raw = window.localStorage.getItem(LAYOUT_PREFS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

/** V1.5.0 持久化右侧栏宽度与左侧页栏折叠态 */
function saveLayoutPrefs(patch) {
  try {
    const prev = loadLayoutPrefs();
    window.localStorage.setItem(LAYOUT_PREFS_KEY, JSON.stringify({ ...prev, ...patch }));
  } catch {
    // 隐私模式或存储配额受限时静默忽略
  }
}

function applyInspectorWidthPx(widthPx) {
  const clamped = Math.round(clamp(Number(widthPx) || 304, 260, 480));
  document.documentElement.style.setProperty("--inspector-width", `${clamped}px`);
  return clamped;
}

function restoreLayoutPrefs() {
  const prefs = loadLayoutPrefs();
  if (typeof prefs.inspectorWidth === "number" && Number.isFinite(prefs.inspectorWidth)) {
    applyInspectorWidthPx(prefs.inspectorWidth);
  }
  if (typeof prefs.pagesCollapsed === "boolean") {
    dom.pagesSidebar.classList.toggle("is-collapsed", prefs.pagesCollapsed);
  }
}

/** 判断当前拖拽是否来自左侧多页缩略图内部排序（避免误弹文件上传遮罩） */
function isInternalPageDrag(dataTransfer) {
  if (draggingPageIndex !== null) return true;
  if (!dataTransfer?.types) return false;
  return Array.from(dataTransfer.types).includes(PAGE_DRAG_MIME);
}

const reviewCenter = new ReviewCenterController(dom, {
  onToast: showToast,
  onMasteryChange(pageIndex, annId, nextMastery) {
    store.updateAnnotationMastery(pageIndex, annId, nextMastery);
  },
});

const renderer = new AnnotationRenderer(dom.annotationSvg, {
  onSelect(id, opts = {}) {
    commitPendingTextHistory();
    if (opts?.shiftKey) {
      store.toggleSelectAnnotation(id);
    } else {
      store.selectAnnotation(id);
    }
  },
  onDragEnd(id, newBox, newStrokes) {
    store.updateAnnotation(
      id,
      { box: newBox, strokes: newStrokes },
      { recordHistory: true, reason: "annotations" }
    );
  },
  onBatchDragEnd(updates) {
    if (!Array.isArray(updates) || updates.length === 0) return;
    const byId = new Map(updates.map((u) => [u.id, u]));
    store.batchUpdateAnnotations(
      updates.map((u) => u.id),
      (ann) => {
        const hit = byId.get(ann.id);
        return hit ? { box: hit.box, strokes: hit.strokes } : null;
      },
      { recordHistory: true, reason: "annotations" }
    );
  },
  onBoxResizeEnd(id, newBox, newStrokes, nextFontSize) {
    const patch = { box: newBox, strokes: newStrokes };
    if (typeof nextFontSize === "number" && Number.isFinite(nextFontSize)) {
      patch.font_size = clamp(Math.round(nextFontSize), MIN_FONT_SIZE, MAX_FONT_SIZE);
    }
    store.updateAnnotation(id, patch, { recordHistory: true, reason: "annotations" });
  },
  onBoxRotateEnd(id, newRotation) {
    store.updateAnnotation(
      id,
      { rotation: newRotation },
      { recordHistory: true, reason: "annotations" }
    );
  },
  onAnchorChange(id, newAnchor, newStrokes) {
    store.updateAnnotation(
      id,
      { anchor: newAnchor, strokes: newStrokes },
      { recordHistory: true, reason: "annotations" }
    );
  },
  onDoubleClick(id, targetScreenRect) {
    openInlineEditor(id, targetScreenRect);
  },
  onClozeToggle(id) {
    store.toggleClozeReveal(id);
  },
  onContextMenu(id, clientX, clientY) {
    openContextMenu(id, clientX, clientY);
  },
  onRegionSelected(cropBox) {
    store.setActiveTool("select");
    runRegionAnalyzeRequest(cropBox);
  },
  onRegionCancelled() {
    showToast("框选区域过小，请拖动拉出更大范围", "info", 2400);
  },
  onCropSelected(cropBox) {
    store.setActiveTool("select");
    cropCurrentPageByRect(cropBox);
  },
  onCropCancelled() {
    showToast("裁剪区域过小，请拖动拉出更大范围", "info", 2400);
  },
  onFreehandComplete(stroke) {
    store.addFreehandStroke(stroke);
  },
  onFreehandErase(erasedIds) {
    store.removeFreehandStrokes(erasedIds);
  },
  onInteractionActiveChange(active) {
    isRendererDragging = Boolean(active);
    syncFloatingAnnBar();
  },
});

// ==================== IndexedDB 自动静默防抖保存（支持多本隔离） ====================
function scheduleAutoSaveNotebook() {
  if (autoSaveTimer) {
    clearTimeout(autoSaveTimer);
  }
  autoSaveTimer = setTimeout(async () => {
    autoSaveTimer = null;
    const activeNbId = store.state.activeNotebookId || "nb_default";
    if (store.state.pages.length === 0) {
      await clearNotebookDB(activeNbId);
      store.setActiveNotebookMeta(activeNbId, { pageCount: 0 });
      return;
    }
    const snapshot = store.exportNotebookSnapshot();
    const curNb = (store.state.notebooks || []).find((n) => n.id === activeNbId);
    await saveNotebookById(activeNbId, snapshot, { name: curNb?.name });
    store.setActiveNotebookMeta(activeNbId, { pageCount: snapshot.pages.length });
  }, 600);
}

/** 立即将当前激活笔记本落盘（供切换/新建/删除本子前调用，确保 0 丢失） */
async function flushSaveCurrentNotebookNow() {
  if (autoSaveTimer) {
    clearTimeout(autoSaveTimer);
    autoSaveTimer = null;
  }
  const activeNbId = store.state.activeNotebookId || "nb_default";
  const curNb = (store.state.notebooks || []).find((n) => n.id === activeNbId);
  if (store.state.pages.length === 0) {
    await clearNotebookDB(activeNbId);
    store.setActiveNotebookMeta(activeNbId, { pageCount: 0 });
    return;
  }
  const snapshot = store.exportNotebookSnapshot();
  await saveNotebookById(activeNbId, snapshot, { name: curNb?.name });
  store.setActiveNotebookMeta(activeNbId, { pageCount: snapshot.pages.length });
}

/** V1.6.0 渲染左侧极简学科多笔记本切换条 */
function syncNotebookSwitcher(state) {
  if (!dom.selectNotebook) return;
  const list = Array.isArray(state.notebooks) ? state.notebooks : [];
  const activeId = state.activeNotebookId || list[0]?.id || "nb_default";

  const frag = document.createDocumentFragment();
  for (const nb of list) {
    const opt = document.createElement("option");
    opt.value = nb.id;
    opt.textContent = `${nb.name} (${nb.pageCount || 0}页)`;
    if (nb.id === activeId) opt.selected = true;
    frag.appendChild(opt);
  }
  dom.selectNotebook.replaceChildren(frag);
  dom.selectNotebook.value = activeId;
  dom.btnNotebookDelete.disabled = list.length <= 1 || state.isLoading;
  dom.btnNotebookAdd.disabled = state.isLoading;
  dom.btnNotebookRename.disabled = state.isLoading;
  dom.selectNotebook.disabled = state.isLoading;
}

/** V1.6.0 切换到目标学科笔记本（先落盘当前本，再无缝加载目标本） */
async function handleSwitchNotebook(targetNbId) {
  if (!targetNbId || targetNbId === store.state.activeNotebookId) return;
  if (store.state.isLoading) {
    showToast("当前正在处理笔记，请稍候再切换笔记本", "info");
    syncNotebookSwitcher(store.state);
    return;
  }

  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(true);

  await flushSaveCurrentNotebookNow();
  const nextList = store.state.notebooks;
  await saveNotebooksIndex(nextList, targetNbId);
  store.setNotebooksMeta(nextList, targetNbId);

  pageFileMap.clear();
  const saved = await loadNotebookById(targetNbId);
  if (saved && Array.isArray(saved.pages) && saved.pages.length > 0) {
    store.hydrateNotebook(saved);
  } else {
    store.clearNotebook();
  }
  const targetMeta = store.state.notebooks.find((n) => n.id === targetNbId);
  showToast(`已切换到笔记本「${targetMeta?.name || "未命名笔记本"}」`, "info", 2400);
}

/** V1.6.0 新建学科笔记本 */
async function handleCreateNotebook() {
  if (store.state.isLoading) return;
  const defaultName = `笔记本 ${store.state.notebooks.length + 1}`;
  const input = window.prompt("请输入新笔记本名称（如：英语阅读、高数错题）", defaultName);
  if (input === null) return;
  const cleanName = input.trim().slice(0, 24);
  if (!cleanName) {
    showToast("笔记本名称不能为空", "info");
    return;
  }

  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(true);
  await flushSaveCurrentNotebookNow();

  const newId = `nb_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 5)}`;
  const nextList = [
    ...store.state.notebooks,
    { id: newId, name: cleanName, updatedAt: Date.now(), pageCount: 0 },
  ];
  await saveNotebooksIndex(nextList, newId);
  store.setNotebooksMeta(nextList, newId);
  pageFileMap.clear();
  store.clearNotebook();
  showToast(`已新建并切换到笔记本「${cleanName}」`, "success", 2600);
}

/** V1.6.0 重命名当前笔记本 */
async function handleRenameNotebook() {
  if (store.state.isLoading) return;
  const activeId = store.state.activeNotebookId;
  const current = store.state.notebooks.find((n) => n.id === activeId);
  if (!current) return;
  const input = window.prompt("重命名当前笔记本", current.name);
  if (input === null) return;
  const cleanName = input.trim().slice(0, 24);
  if (!cleanName || cleanName === current.name) return;

  store.setActiveNotebookMeta(activeId, { name: cleanName });
  await saveNotebooksIndex(store.state.notebooks, activeId);
  showToast(`已重命名为「${cleanName}」`, "success", 2200);
}

/** V1.6.0 删除当前笔记本（至少保留 1 本） */
async function handleDeleteNotebook() {
  if (store.state.isLoading) return;
  if (store.state.notebooks.length <= 1) {
    showToast("至少保留 1 个笔记本", "info");
    return;
  }
  const activeId = store.state.activeNotebookId;
  const current = store.state.notebooks.find((n) => n.id === activeId);
  if (!window.confirm(`确定要删除笔记本「${current?.name || activeId}」及其全部本地缓存页面吗？此操作不可撤销。`)) {
    return;
  }

  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(false);
  if (autoSaveTimer) {
    clearTimeout(autoSaveTimer);
    autoSaveTimer = null;
  }

  const nextIndex = await deleteNotebookById(activeId);
  store.setNotebooksMeta(nextIndex.notebooks, nextIndex.activeNotebookId);
  pageFileMap.clear();
  const nextData = await loadNotebookById(nextIndex.activeNotebookId);
  if (nextData && Array.isArray(nextData.pages) && nextData.pages.length > 0) {
    store.hydrateNotebook(nextData);
  } else {
    store.clearNotebook();
  }
  showToast(`已删除「${current?.name || "旧笔记本"}」`, "info", 2800);
}

// ==================== V1.6.0 导出预览与高清/轻量双画质弹窗 ====================
function buildCurrentPageExportSource() {
  const activePage = store.getActivePage();
  if (!activePage || !store.state.image) return null;
  return {
    ...activePage,
    imageUrl: dom.noteImage.src || activePage.imageUrl || activePage.imageDataUrl,
    imageWidth: dom.noteImage.naturalWidth || store.state.image.width,
    imageHeight: dom.noteImage.naturalHeight || store.state.image.height,
    isDarkBg: Boolean(store.state.image.isDarkBg || activePage.isDarkBg),
    annotations: store.state.annotations,
    freehandStrokes: store.state.freehandStrokes,
    visibleLayers: store.state.visibleLayers,
  };
}

function revokeExportPreviewUrl() {
  if (exportPreviewObjectUrl) {
    try {
      URL.revokeObjectURL(exportPreviewObjectUrl);
    } catch {
      // 忽略释放异常
    }
    exportPreviewObjectUrl = "";
  }
}

function closeExportPreviewModal() {
  exportPreviewSeq += 1;
  dom.exportPreviewModal.classList.add("hidden");
  revokeExportPreviewUrl();
  exportPreviewLastResult = null;
}

async function refreshExportPreview() {
  const pageSource = buildCurrentPageExportSource();
  if (!pageSource) return;

  const mySeq = ++exportPreviewSeq;
  const qualityKey = dom.selectExportQuality.value;
  const contentKey = dom.selectExportContent.value;
  const includeBase = contentKey !== "overlay";
  const isLiteJpeg = qualityKey === "lite_jpeg" && includeBase;
  const format = isLiteJpeg ? "jpeg" : "png";
  const maxSide = isLiteJpeg ? 1600 : 0;
  const showArrows = Boolean(dom.chkExportArrows.checked);

  dom.exportPreviewMeta.textContent = "正在渲染实时预览…";
  dom.btnPreviewCopy.disabled = true;
  dom.btnPreviewDownload.disabled = true;

  try {
    const res = await renderPageToBlob(pageSource, {
      includeBase,
      format,
      maxSide,
      quality: 0.88,
      fontPreset: store.state.fontPreset,
      showArrows,
      arrowMode: showArrows ? "all" : "none",
      compareOriginal: false,
    });
    if (mySeq !== exportPreviewSeq) return;

    revokeExportPreviewUrl();
    exportPreviewObjectUrl = URL.createObjectURL(res.blob);
    exportPreviewLastResult = { ...res, includeBase, showArrows };
    dom.exportPreviewImg.src = exportPreviewObjectUrl;

    const qualityLabel =
      !includeBase
        ? "透明纯批注层 PNG"
        : isLiteJpeg
          ? "轻量分享 JPEG"
          : "原图高清 PNG";
    dom.exportPreviewMeta.textContent = `${res.width}×${res.height} · ${formatBytes(res.blob.size)} · ${qualityLabel}（${res.drawnCount} 项可见）`;
    dom.btnPreviewCopy.disabled = false;
    dom.btnPreviewDownload.disabled = false;
  } catch (err) {
    if (mySeq !== exportPreviewSeq) return;
    dom.exportPreviewMeta.textContent = err.message || "生成预览失败";
  }
}

function openExportPreviewModal() {
  if (!store.state.image) {
    showToast("请先上传笔记图片", "info");
    return;
  }
  closeAllDropdowns();
  closeContextMenu();
  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(true);

  dom.chkExportArrows.checked =
    normalizeArrowMode(store.state.arrowMode, store.state.showArrows) === "all";
  dom.exportPreviewModal.classList.remove("hidden");
  refreshExportPreview();
}

// ==================== 三阶段分析进度条控制 ====================
function updateProgressStepUI(elapsedSec) {
  dom.loadingElapsed.textContent = `已用 ${Math.floor(elapsedSec)}s`;
  const stepNum = elapsedSec < 0.7 ? 1 : elapsedSec < 2.2 ? 2 : 3;
  dom.loadingSteps.querySelectorAll(".step-pill").forEach((pill) => {
    const idx = Number(pill.dataset.step);
    pill.classList.toggle("is-done", idx < stepNum);
    pill.classList.toggle("is-active", idx === stepNum);
  });
}

function startAnalyzeProgress(loadingMessage) {
  stopAnalyzeProgress();
  isAnalyzeProgressActive = true;
  progressStartMs = Date.now();
  dom.loadingSteps.classList.remove("hidden");
  dom.loadingElapsed.classList.remove("hidden");
  dom.btnCancelAnalyze.classList.remove("hidden");
  updateProgressStepUI(0);
  store.setLoading(true, loadingMessage);

  progressTimer = setInterval(() => {
    const elapsedSec = (Date.now() - progressStartMs) / 1000;
    updateProgressStepUI(elapsedSec);
  }, 250);
}

function stopAnalyzeProgress() {
  if (progressTimer) {
    clearInterval(progressTimer);
    progressTimer = null;
  }
  isAnalyzeProgressActive = false;
}

// ==================== V1.5.0 所见即所得「原地改字」内联编辑逻辑 ====================
function autoResizeInlineTextarea() {
  const ta = dom.inlineEditorTextarea;
  if (!ta) return;
  ta.style.height = "auto";
  ta.style.height = `${Math.max(34, ta.scrollHeight + 2)}px`;
}

function openInlineEditor(id, targetScreenRect) {
  const ann = store.getAnnotationById(id);
  if (!ann || !store.state.image) return;

  inlineEditingId = id;
  store.selectAnnotation(id);
  renderer.setInlineEditingId(id);

  // 优先取真实挂载文字热区 .annotation-box-bg 的屏幕位置，确保所见即所得精准贴合
  let rect = targetScreenRect;
  const mountedItems = dom.annotationSvg.querySelectorAll(".annotation-item");
  for (const el of mountedItems) {
    if (el.dataset.id === id) {
      const bgEl = el.querySelector(".annotation-box-bg");
      const candidate = (bgEl || el).getBoundingClientRect();
      if (candidate.width > 0 && candidate.height > 0) {
        rect = candidate;
      }
      break;
    }
  }

  const viewportRect = dom.canvasViewport.getBoundingClientRect();
  const zoom = store.state.zoom || 1;
  const scale = getRenderScale(store.state.image.width, store.state.image.height);
  const renderedFontPx = clamp(
    Math.round((ann.font_size || DEFAULT_FONT_SIZE) * scale * zoom),
    12,
    64
  );

  const boxWidth = clamp(
    Math.round((rect?.width || 180) + 14),
    Math.max(120, renderedFontPx * 5),
    Math.max(180, viewportRect.width - 24)
  );
  const boxHeight = Math.max(36, Math.round((rect?.height || 44) + 6));
  const left = clamp(
    Math.round((rect?.left ?? viewportRect.left + 40) - viewportRect.left - 4),
    8,
    Math.max(8, viewportRect.width - boxWidth - 8)
  );
  const top = clamp(
    Math.round((rect?.top ?? viewportRect.top + 40) - viewportRect.top - 4),
    8,
    Math.max(8, viewportRect.height - boxHeight - 38)
  );

  const overlay = dom.inlineEditorOverlay;
  overlay.classList.add("is-wysiwyg");
  overlay.style.left = `${left}px`;
  overlay.style.top = `${top}px`;
  overlay.style.width = `${boxWidth}px`;
  overlay.style.transformOrigin = "center center";
  overlay.style.transform = `rotate(${ann.rotation || 0}deg)`;
  overlay.classList.remove("hidden");

  const ta = dom.inlineEditorTextarea;
  ta.style.fontFamily = getFontFamilyByPreset(store.state.fontPreset);
  ta.style.fontSize = `${renderedFontPx}px`;
  ta.style.color = ann.color;
  ta.style.borderColor = ann.color;
  ta.style.minHeight = `${boxHeight}px`;
  ta.value = ann.text;
  autoResizeInlineTextarea();
  ta.focus();
  ta.select();
  syncFloatingAnnBar();
}

function closeInlineEditor(saveChanges) {
  if (!inlineEditingId) return;
  const targetId = inlineEditingId;
  inlineEditingId = null;
  renderer.setInlineEditingId(null);

  const overlay = dom.inlineEditorOverlay;
  overlay.classList.add("hidden");
  overlay.classList.remove("is-wysiwyg");
  overlay.style.transform = "";
  overlay.style.width = "";

  if (saveChanges) {
    const ann = store.getAnnotationById(targetId);
    const nextText = dom.inlineEditorTextarea.value.trim();
    if (ann && nextText !== ann.text) {
      store.updateAnnotation(targetId, { text: nextText }, { recordHistory: true });
    }
  }
  scheduleStageOverlaySync();
}

// ==================== 防抖压栈（文本框 & 方向键微调） ====================
function commitPendingTextHistory() {
  if (textCommitTimer) {
    clearTimeout(textCommitTimer);
    textCommitTimer = null;
  }
  if (textDirtyBeforeCommit) {
    textDirtyBeforeCommit = false;
    store.commitSnapshot();
    syncToolbarState(store.state);
  }
}

function commitPendingNudgeHistory() {
  if (nudgeCommitTimer) {
    clearTimeout(nudgeCommitTimer);
    nudgeCommitTimer = null;
  }
  if (nudgeDirty) {
    nudgeDirty = false;
    store.commitSnapshot();
    syncToolbarState(store.state);
  }
}

// ==================== V1.9.0 48×48 客户端暗底快速感知与四向图外自适应视野 ====================
/** 用 48×48 离屏小画布瞬间判定深色/黑底截图（<2ms，与后端 median<95 && p70<118 口径一致） */
function detectDarkBackgroundFromImage(imgEl) {
  if (!imgEl || !imgEl.naturalWidth || !imgEl.naturalHeight) return false;
  try {
    const size = 48;
    const canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(imgEl, 0, 0, size, size);
    const data = ctx.getImageData(0, 0, size, size).data;
    const grays = new Uint8Array(size * size);
    for (let i = 0, p = 0; i < data.length; i += 4, p += 1) {
      grays[p] = Math.round(0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]);
    }
    grays.sort();
    const median = grays[Math.floor(grays.length * 0.5)];
    const p70 = grays[Math.floor(grays.length * 0.7)];
    return median < 95 && p70 < 118;
  } catch {
    return false;
  }
}

/** 精确测量当前页在左/右/下三向的图外批注扩展比例 */
function getPageOutsideMetrics(state = store.state) {
  const anns = Array.isArray(state?.annotations) ? state.annotations : [];
  let minX = 0;
  let maxX = 1;
  let minY = 0;
  let maxY = 1;
  for (const ann of anns) {
    if (!ann || ann.visible === false) continue;
    if (state.visibleLayers?.[ann.category] === false) continue;
    const b = ann.box;
    if (!b) continue;
    minX = Math.min(minX, b.x);
    maxX = Math.max(maxX, b.x + b.w);
    minY = Math.min(minY, b.y);
    maxY = Math.max(maxY, b.y + b.h);
  }
  const leftExtra = Math.max(0, -minX);
  const rightExtra = Math.max(0, maxX - 1);
  const bottomExtra = Math.max(0, maxY - 1);
  return {
    leftExtra,
    rightExtra,
    bottomExtra,
    hasLeft: leftExtra > 0.02,
    hasRight: rightExtra > 0.02,
    hasBottom: bottomExtra > 0.04,
    hasAny: leftExtra > 0.02 || rightExtra > 0.02 || bottomExtra > 0.04 || minY < -0.02,
  };
}

function pageHasOutsideAnnotations(state = store.state) {
  return (state.annotations || []).some(
    (ann) => ann && ann.visible !== false && isAnnotationOutsideImage(ann.box)
  );
}

function computeFitZoom() {
  const { image } = store.state;
  if (!image || !image.width || !image.height) return 1;
  const rect = isSplitCompareActive
    ? dom.stageScroll.getBoundingClientRect()
    : dom.canvasViewport.getBoundingClientRect();
  const metrics = getPageOutsideMetrics(store.state);
  const effectiveW = image.width * (1 + Math.min(0.55, metrics.leftExtra) + Math.min(0.55, metrics.rightExtra));
  const effectiveH = image.height * (1 + Math.min(0.55, metrics.bottomExtra * 0.65));
  const availW = Math.max(220, rect.width - (isSplitCompareActive ? 28 : 34));
  const availH = Math.max(220, rect.height - 64);
  const fitRatio = Math.min(availW / effectiveW, availH / effectiveH, 1.15);
  // V1.9.0 精确到 1%（替代粗暴 5% 向下截断），让双栏在 1280×800 顶满画布 ~94%
  return Math.max(0.25, Math.floor(fitRatio * 100) / 100);
}

/** 以任意视口坐标事件 evt（含 clientX, clientY）为锚点精准缩放到 nextZoom，保持光标下的字迹稳稳不动 */
function zoomToAtPoint(nextZoom, evt) {
  if (!store.state.image || !evt) return;
  const oldZoom = store.state.zoom || 1;
  const targetZoom = clamp(Math.round(nextZoom * 1000) / 1000, 0.25, 4.0);
  if (targetZoom === oldZoom) return;

  const oldCanvasRect = dom.stageCanvas.getBoundingClientRect();
  const imgX = (evt.clientX - oldCanvasRect.left) / oldZoom;
  const imgY = (evt.clientY - oldCanvasRect.top) / oldZoom;

  store.setZoom(targetZoom);

  const newCanvasRect = dom.stageCanvas.getBoundingClientRect();
  const newPointClientX = newCanvasRect.left + imgX * targetZoom;
  const newPointClientY = newCanvasRect.top + imgY * targetZoom;
  dom.stageScroll.scrollLeft += newPointClientX - evt.clientX;
  dom.stageScroll.scrollTop += newPointClientY - evt.clientY;
  syncSplitScrollFromAnnotated();
  scheduleStageOverlaySync();
}

function syncStageOutsideClasses(state) {
  const hasImage = Boolean(state.image);
  const metrics = hasImage
    ? getPageOutsideMetrics(state)
    : { hasLeft: false, hasRight: false, hasBottom: false, leftExtra: 0, rightExtra: 0, bottomExtra: 0 };
  dom.stageScroll.classList.toggle("has-outside-notes", hasImage && metrics.hasRight);
  dom.stageScroll.classList.toggle("has-outside-right", hasImage && metrics.hasRight);
  dom.stageScroll.classList.toggle("has-outside-left", hasImage && metrics.hasLeft);
  dom.stageScroll.classList.toggle("has-outside-bottom", hasImage && metrics.hasBottom);

  // 按当前缩放后的实际图外像素宽动态设置滚动留白，彻底消除虚长滚动条与多余空白
  if (hasImage && state.image) {
    const scaledW = Math.round(state.image.width * (state.zoom || 1));
    const scaledH = Math.round(state.image.height * (state.zoom || 1));
    dom.stageScroll.style.paddingLeft = metrics.hasLeft
      ? `${Math.round(metrics.leftExtra * scaledW + 44)}px`
      : "";
    dom.stageScroll.style.paddingRight = metrics.hasRight
      ? `${Math.round(metrics.rightExtra * scaledW + 44)}px`
      : "";
    dom.stageScroll.style.paddingBottom = metrics.hasBottom
      ? `${Math.round(metrics.bottomExtra * scaledH + 64)}px`
      : "";
  } else {
    dom.stageScroll.style.paddingLeft = "";
    dom.stageScroll.style.paddingRight = "";
    dom.stageScroll.style.paddingBottom = "";
  }
}

function applyStageZoom(state) {
  if (!state.image) return;
  const scaledW = Math.round(state.image.width * state.zoom);
  const scaledH = Math.round(state.image.height * state.zoom);
  dom.stageCanvas.style.width = `${scaledW}px`;
  dom.stageCanvas.style.height = `${scaledH}px`;
  dom.splitOriginalCanvas.style.width = `${scaledW}px`;
  dom.splitOriginalCanvas.style.height = `${scaledH}px`;
  syncStageOutsideClasses(state);
  dom.zoomLabel.textContent = `${Math.round(state.zoom * 100)}%`;
  scheduleStageOverlaySync();
}

function fitCanvasToViewport() {
  if (!store.state.image) return;
  syncStageOutsideClasses(store.state);
  store.setZoom(computeFitZoom());
  // 存在左侧或右侧图外批注栏时，精准滚动让 [左批注栏] [原图] [右批注栏] 整体居中绝不被侧栏遮挡
  const metrics = getPageOutsideMetrics(store.state);
  if (metrics.hasLeft || metrics.hasRight) {
    requestAnimationFrame(() => {
      const sc = dom.stageScroll;
      const canvasRect = dom.stageCanvas.getBoundingClientRect();
      const scRect = sc.getBoundingClientRect();
      const leftPx = canvasRect.width * metrics.leftExtra;
      const rightPx = canvasRect.width * metrics.rightExtra;
      const totalContentW = leftPx + canvasRect.width + rightPx;
      const contentLeftInClient = canvasRect.left - leftPx;
      const desiredLeftInClient = scRect.left + Math.max(18, (scRect.width - totalContentW) / 2);
      const targetScrollLeft = sc.scrollLeft + (contentLeftInClient - desiredLeftInClient);
      sc.scrollLeft = Math.max(0, targetScrollLeft);
      syncSplitScrollFromAnnotated();
      scheduleStageOverlaySync();
    });
  }
}

/** 合并同帧内的微工具条与迷你小地图定位重算，保持 60fps 零抖动 */
function scheduleStageOverlaySync() {
  if (stageOverlaySyncRaf !== null) return;
  stageOverlaySyncRaf = requestAnimationFrame(() => {
    stageOverlaySyncRaf = null;
    syncFloatingAnnBar();
    syncMinimap();
  });
}

/** V1.4.0 / V1.5.0 选中批注就地悬浮微工具条定位与单选/多选双模式同步 */
function syncFloatingAnnBar() {
  const state = store.state;
  const selectedList = store.getSelectedAnnotations();
  const isMulti = selectedList.length >= 2;
  const selected = store.getSelectedAnnotation() || selectedList[selectedList.length - 1] || null;
  const bar = dom.floatingAnnBar;
  if (!bar) return;

  const allSelectedLayersHidden =
    selectedList.length > 0 &&
    selectedList.every((item) => state.visibleLayers[item.category] === false);

  const shouldHide =
    !state.image ||
    selectedList.length === 0 ||
    !selected ||
    isRendererDragging ||
    Boolean(panDragState?.moved) ||
    Boolean(inlineEditingId) ||
    state.compareOriginal ||
    state.clozeMode ||
    state.activeTool !== "select" ||
    allSelectedLayersHidden;

  if (shouldHide) {
    bar.classList.add("hidden");
    return;
  }

  bar.classList.toggle("is-multi-mode", isMulti);
  dom.fabMultiCount.classList.toggle("hidden", !isMulti);
  if (isMulti) {
    dom.fabMultiCount.textContent = `已选 ${selectedList.length} 条`;
    const uniqueCats = new Set(selectedList.map((a) => a.category));
    const commonCat = uniqueCats.size === 1 ? selectedList[0].category : null;
    bar.querySelectorAll(".fab-color-dot").forEach((dot) => {
      dot.classList.toggle("is-active", Boolean(commonCat) && dot.dataset.cat === commonCat);
    });
    dom.fabFontDec.disabled = selectedList.every(
      (a) => (a.font_size || DEFAULT_FONT_SIZE) <= MIN_FONT_SIZE
    );
    dom.fabFontInc.disabled = selectedList.every(
      (a) => (a.font_size || DEFAULT_FONT_SIZE) >= MAX_FONT_SIZE
    );
    const anyVisible = selectedList.some((a) => a.visible !== false);
    dom.fabToggleVisible.textContent = anyVisible ? "批量隐藏" : "批量显示";
    dom.fabToggleVisible.title = anyVisible ? "批量隐藏选中批注" : "批量显示选中批注";
  } else {
    // 单选模式同步四色圆点高亮、字号界限、标记样式与显隐文案
    bar.querySelectorAll(".fab-color-dot").forEach((dot) => {
      dot.classList.toggle("is-active", dot.dataset.cat === selected.category);
    });
    dom.fabFontDec.disabled = (selected.font_size || DEFAULT_FONT_SIZE) <= MIN_FONT_SIZE;
    dom.fabFontInc.disabled = (selected.font_size || DEFAULT_FONT_SIZE) >= MAX_FONT_SIZE;
    dom.fabMarkType.value = selected.mark_type || "underline";
    dom.fabToggleVisible.textContent = selected.visible === false ? "显示" : "隐藏";
    dom.fabToggleVisible.title = selected.visible === false ? "显示此条批注" : "隐藏此条批注";
  }

  const vpRect = dom.canvasViewport.getBoundingClientRect();
  if (vpRect.width <= 0 || vpRect.height <= 0) {
    bar.classList.add("hidden");
    return;
  }

  // 计算选中批注（单条或多选联合）的屏幕文字热区包围盒
  const selectedIdSet = new Set(selectedList.map((a) => a.id));
  const mountedById = new Map();
  dom.annotationSvg.querySelectorAll(".annotation-item").forEach((el) => {
    if (selectedIdSet.has(el.dataset.id)) {
      mountedById.set(el.dataset.id, el);
    }
  });

  const canvasRect = dom.stageCanvas.getBoundingClientRect();
  let unionLeft = Infinity;
  let unionRight = -Infinity;
  let unionTop = Infinity;
  let unionBottom = -Infinity;

  for (const item of selectedList) {
    let rect = null;
    const el = mountedById.get(item.id);
    if (el) {
      const textHit =
        el.querySelector(".annotation-box-bg") || el.querySelector(".annotation-text-group");
      const rectCandidate = (textHit || el).getBoundingClientRect();
      if (rectCandidate.width > 0 && rectCandidate.height > 0) {
        rect = rectCandidate;
      }
    }
    if (!rect) {
      const box = item.box || { x: 0.5, y: 0.5, w: 0.2, h: 0.08 };
      rect = {
        left: canvasRect.left + box.x * canvasRect.width,
        right: canvasRect.left + (box.x + box.w) * canvasRect.width,
        top: canvasRect.top + box.y * canvasRect.height,
        bottom: canvasRect.top + (box.y + box.h) * canvasRect.height,
      };
    }
    unionLeft = Math.min(unionLeft, rect.left);
    unionRight = Math.max(unionRight, rect.right);
    unionTop = Math.min(unionTop, rect.top);
    unionBottom = Math.max(unionBottom, rect.bottom);
  }

  if (!Number.isFinite(unionLeft)) {
    bar.classList.add("hidden");
    return;
  }

  const boxRect = {
    left: unionLeft,
    right: unionRight,
    top: unionTop,
    bottom: unionBottom,
  };

  // 目标批注完全滑出视口时自动隐藏，避免微工具条悬空遮挡
  if (
    boxRect.bottom < vpRect.top - 12 ||
    boxRect.top > vpRect.bottom + 12 ||
    boxRect.right < vpRect.left - 12 ||
    boxRect.left > vpRect.right + 12
  ) {
    bar.classList.add("hidden");
    return;
  }

  bar.classList.remove("hidden");
  const barW = bar.offsetWidth || 360;
  const barH = bar.offsetHeight || 36;

  const boxTopRel = boxRect.top - vpRect.top;
  const boxBottomRel = boxRect.bottom - vpRect.top;
  const boxCenterXRel = (boxRect.left + boxRect.right) / 2 - vpRect.left;

  // 单选时给顶部旋转小手柄多让出 18px，防止微工具条挡住旋转手柄
  const topGap = isMulti ? 10 : 28;
  let top = boxTopRel - barH - topGap;
  if (top < 10) {
    top = boxBottomRel + 10;
  }
  const maxBottomTop = Math.max(10, vpRect.height - barH - 64);
  if (top > maxBottomTop) {
    top = clamp(boxTopRel - barH - topGap, 10, maxBottomTop);
  }
  const left = clamp(boxCenterXRel - barW / 2, 10, Math.max(10, vpRect.width - barW - 10));

  bar.style.left = `${Math.round(left)}px`;
  bar.style.top = `${Math.round(top)}px`;
}

/** V1.4.0 / V1.5.0 放大局部右下角迷你导航小地图同步（适应屏幕全览态 100% 彻底隐藏且保留基础类名） */
function syncMinimap() {
  const minimap = dom.canvasMinimap;
  if (!minimap) return;
  minimap.classList.add("canvas-minimap");
  const image = store.state.image;
  if (!image || !image.width || !image.height) {
    minimap.classList.toggle("hidden", true);
    return;
  }

  const sc = dom.stageScroll;
  const maxScrollX = sc.scrollWidth - sc.clientWidth;
  const maxScrollY = sc.scrollHeight - sc.clientHeight;
  const isZoomedBeyondFit = store.state.zoom > computeFitZoom() + 0.04;
  const hasOverflow = maxScrollX > 8 || maxScrollY > 8;
  const shouldShow = isZoomedBeyondFit && hasOverflow;
  minimap.classList.toggle("hidden", !shouldShow);
  if (!shouldShow) {
    return;
  }

  minimap.classList.toggle("is-collapsed", isMinimapCollapsed);
  dom.btnMinimapToggle.textContent = isMinimapCollapsed ? "+" : "−";
  dom.btnMinimapToggle.title = isMinimapCollapsed ? "展开导航小地图" : "收起导航小地图";

  const imgSrc = image.objectUrl || dom.noteImage.src || "";
  if (imgSrc && dom.minimapImg.src !== imgSrc) {
    dom.minimapImg.src = imgSrc;
  }

  if (isMinimapCollapsed) return;

  // 按原图真实宽高比设置缩略图区尺寸（宽上限 124px，高上限 164px）
  const aspect = image.width / image.height;
  let bodyW = 124;
  let bodyH = Math.round(bodyW / aspect);
  if (bodyH > 164) {
    bodyH = 164;
    bodyW = Math.max(56, Math.round(bodyH * aspect));
  }
  dom.minimapBody.style.width = `${bodyW}px`;
  dom.minimapBody.style.height = `${bodyH}px`;

  // 用真实屏幕包围盒交集计算当前视口占整页原图的归一化范围（自动精确扣除舞台四周留白 padding）
  const canvasRect = dom.stageCanvas.getBoundingClientRect();
  const scrollRect = sc.getBoundingClientRect();
  if (canvasRect.width <= 0 || canvasRect.height <= 0) return;

  const visLeft = clamp((scrollRect.left - canvasRect.left) / canvasRect.width, 0, 1);
  const visRight = clamp((scrollRect.right - canvasRect.left) / canvasRect.width, 0, 1);
  const visTop = clamp((scrollRect.top - canvasRect.top) / canvasRect.height, 0, 1);
  const visBottom = clamp((scrollRect.bottom - canvasRect.top) / canvasRect.height, 0, 1);

  const boxW = Math.max(0.08, visRight - visLeft);
  const boxH = Math.max(0.08, visBottom - visTop);
  const boxLeft = clamp(visLeft, 0, Math.max(0, 1 - boxW));
  const boxTop = clamp(visTop, 0, Math.max(0, 1 - boxH));

  dom.minimapViewportBox.style.left = `${(boxLeft * 100).toFixed(2)}%`;
  dom.minimapViewportBox.style.top = `${(boxTop * 100).toFixed(2)}%`;
  dom.minimapViewportBox.style.width = `${(boxW * 100).toFixed(2)}%`;
  dom.minimapViewportBox.style.height = `${(boxH * 100).toFixed(2)}%`;
}

/** 点击或按住拖动小地图时，瞬移画布视野居中到指定位置 */
function jumpToMinimapClientPoint(clientX, clientY) {
  if (!store.state.image) return;
  const bodyRect = dom.minimapBody.getBoundingClientRect();
  if (bodyRect.width <= 0 || bodyRect.height <= 0) return;

  const nx = clamp((clientX - bodyRect.left) / bodyRect.width, 0, 1);
  const ny = clamp((clientY - bodyRect.top) / bodyRect.height, 0, 1);

  const canvasRect = dom.stageCanvas.getBoundingClientRect();
  const scrollRect = dom.stageScroll.getBoundingClientRect();
  if (canvasRect.width <= 0 || canvasRect.height <= 0) return;

  const targetClientX = canvasRect.left + nx * canvasRect.width;
  const targetClientY = canvasRect.top + ny * canvasRect.height;
  const desiredLeft =
    dom.stageScroll.scrollLeft + (targetClientX - (scrollRect.left + scrollRect.width / 2));
  const desiredTop =
    dom.stageScroll.scrollTop + (targetClientY - (scrollRect.top + scrollRect.height / 2));

  dom.stageScroll.scrollLeft = Math.max(0, desiredLeft);
  dom.stageScroll.scrollTop = Math.max(0, desiredTop);
  syncMinimap();
  syncFloatingAnnBar();
}

/** V1.4.0 快捷键速查弹窗开关 */
function openShortcutsModal() {
  closeAllDropdowns();
  closeContextMenu();
  dom.shortcutsModal.classList.remove("hidden");
}

function closeShortcutsModal() {
  dom.shortcutsModal.classList.add("hidden");
}

function toggleShortcutsModal() {
  if (dom.shortcutsModal.classList.contains("hidden")) {
    openShortcutsModal();
  } else {
    closeShortcutsModal();
  }
}

/** 构造带时间戳的剪贴板截图文件名（如 clipboard_note_20261228_234510.png） */
function buildClipboardImageFilename(mimeType) {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const stamp =
    `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_` +
    `${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const ext = mimeType === "image/jpeg" ? "jpg" : mimeType === "image/webp" ? "webp" : "png";
  return `clipboard_note_${stamp}.${ext}`;
}

/** 切页或整本恢复后同步主画布原图与二级偏好下拉框 */
function syncActivePageStage(state, { refit = true } = {}) {
  if (!state.image) {
    dom.noteImage.removeAttribute("src");
    dom.splitOriginalImg.removeAttribute("src");
    dom.minimapImg.removeAttribute("src");
    scheduleStageOverlaySync();
    return;
  }
  const nextSrc = state.image.objectUrl || "";
  if (dom.noteImage.src !== nextSrc && nextSrc) {
    dom.noteImage.src = nextSrc;
  }
  if (dom.splitOriginalImg.src !== nextSrc && nextSrc) {
    dom.splitOriginalImg.src = nextSrc;
  }
  if (nextSrc && dom.minimapImg.src !== nextSrc) {
    dom.minimapImg.src = nextSrc;
  }
  dom.selectSubject.value = state.subject || "general";
  dom.selectStyle.value = state.style || "gentle";
  dom.inputCustomHint.value = state.customHint || "";
  dom.selectFontPreset.value = state.fontPreset || "kaiti";

  if (refit) {
    fitCanvasToViewport();
  } else {
    applyStageZoom(state);
  }
  scheduleStageOverlaySync();
}

// ==================== 整页分析、多页追加与局部框选精批 ====================
const ACCEPTED_TYPES = new Set(["image/png", "image/jpeg", "image/jpg", "image/webp"]);

function readImageNaturalSize(objectUrl) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight });
    img.onerror = () => reject(new Error("无法解码所选图片，请确认文件完整"));
    img.src = objectUrl;
  });
}

/** 将持久化的 dataUrl 或历史 imageUrl 转回 File（支持刷新或撤回裁剪/旋转后继续重新分析） */
async function resolveFileForPage(page) {
  if (!page) return null;
  const src = page.imageUrl || page.imageDataUrl;
  if (src && pageFileByImageUrl.has(src)) {
    const cached = pageFileByImageUrl.get(src);
    pageFileMap.set(page.id, cached);
    return cached;
  }
  if (pageFileMap.has(page.id)) {
    return pageFileMap.get(page.id);
  }
  if (!src) return null;
  try {
    const res = await fetch(src);
    const blob = await res.blob();
    const file = new File([blob], page.filename || "note.jpg", {
      type: blob.type || "image/jpeg",
    });
    pageFileMap.set(page.id, file);
    if (src) pageFileByImageUrl.set(src, file);
    return file;
  } catch {
    return null;
  }
}

function resolveModeDisplayTitle(mode) {
  if (mode === "gemini") return "Gemini 视觉";
  if (mode === "gemini_deep") return "Gemini 深度精批";
  if (mode === "openai") return "OpenAI 视觉";
  return "模拟";
}

function getCurrentAnalyzeOptions() {
  const mode = dom.selectAnalyzeMode?.value || store.state.analyzeMode || "auto";
  const subject = dom.selectSubject?.value || store.state.subject || "general";
  const style = dom.selectStyle?.value || store.state.style || "gentle";
  const customHint = (dom.inputCustomHint?.value || "").trim().slice(0, 120);
  store.setCustomHint(customHint);
  return { mode, subject, style, customHint };
}

async function runAnalyzeRequest(file, targetPageId, batchInfo = null, { preserveHistory = false } = {}) {
  if (!file || !targetPageId) return;

  if (activeAnalyzeController) {
    activeAnalyzeController.abort();
    activeAnalyzeController = null;
  }

  const controller = new AbortController();
  activeAnalyzeController = controller;
  const startMs = Date.now();
  const opts = getCurrentAnalyzeOptions();

  const willUseRemote =
    opts.mode === "gemini" ||
    opts.mode === "gemini_deep" ||
    opts.mode === "openai" ||
    (opts.mode === "auto" && store.state.mode !== "mock");

  let loadingMsg;
  if (batchInfo && batchInfo.total > 1) {
    loadingMsg = `正在批量处理第 ${batchInfo.current} / ${batchInfo.total} 页（${batchInfo.filename}）…`;
  } else {
    loadingMsg = willUseRemote
      ? "正在调用 AI 视觉读图并生成四色批注…"
      : "正在分析笔记版面并生成四色批注…";
  }

  startAnalyzeProgress(loadingMsg);
  try {
    const result = await apiAnalyzeNote(file, {
      ...opts,
      signal: controller.signal,
    });
    if (activeAnalyzeController !== controller) return;

    const elapsedMs =
      typeof result.elapsed_ms === "number" && result.elapsed_ms > 0
        ? result.elapsed_ms
        : Date.now() - startMs;
    store.recordUsage(result.usage, elapsedMs);
    store.applyAnalysisResult(result, targetPageId, { preserveHistory });
    if (store.getActivePage()?.id === targetPageId) {
      fitCanvasToViewport();
    }

    const count = result.annotations?.length || 0;
    const modeTitle = resolveModeDisplayTitle(result.mode);
    const secText = formatDurationSeconds(result.elapsed_ms, startMs);
    const summaryMsg = `已生成 ${count} 条${modeTitle}四色手写批注（用时 ${secText}）`;
    if (result.notice) {
      showToast(`${summaryMsg}；${result.notice}`, "info", 5200);
    } else {
      showToast(summaryMsg, "success", 3600);
    }
  } catch (err) {
    if (activeAnalyzeController !== controller) return;
    if (err?.name === "AbortError") {
      showToast("已取消本次批注分析", "info", 3200);
      return;
    }
    showToast(err.message || "图片加载或分析失败", "error", 4800);
  } finally {
    if (activeAnalyzeController === controller) {
      activeAnalyzeController = null;
      stopAnalyzeProgress();
      store.setLoading(false);
    }
  }
}

async function runRegionAnalyzeRequest(cropBox) {
  const activePage = store.getActivePage();
  const { image, annotations } = store.state;
  if (!activePage || !image || !image.image_id) {
    showToast("当前页需先完成一次整页分析后再使用框选精批（可点「重新分析」）", "error", 4200);
    return;
  }

  if (activeAnalyzeController) {
    activeAnalyzeController.abort();
    activeAnalyzeController = null;
  }

  const controller = new AbortController();
  activeAnalyzeController = controller;
  const startMs = Date.now();
  const opts = getCurrentAnalyzeOptions();
  const targetPageId = activePage.id;

  startAnalyzeProgress("正在对所选局部区域进行深度精批…");
  try {
    const payload = {
      image_id: image.image_id,
      crop_box: cropBox,
      mode: opts.mode,
      subject: opts.subject,
      style: opts.style,
      custom_hint: opts.customHint,
      existing_annotations: annotations.map(({ followups: _ignore, ...rest }) => rest),
    };
    const result = await apiAnalyzeRegion(payload, controller.signal);
    if (activeAnalyzeController !== controller) return;

    const elapsedMs =
      typeof result.elapsed_ms === "number" && result.elapsed_ms > 0
        ? result.elapsed_ms
        : Date.now() - startMs;
    store.recordUsage(result.usage, elapsedMs);

    const added = store.appendAnnotations(result.annotations || [], targetPageId);
    const secText = formatDurationSeconds(result.elapsed_ms, startMs);
    const summaryMsg = `局部精批完成，已追加 ${added.length} 条深度批注（用时 ${secText}，Ctrl+Z 可整批撤回）`;
    if (result.notice) {
      showToast(`${summaryMsg}；${result.notice}`, "info", 5200);
    } else {
      showToast(summaryMsg, "success", 4000);
    }
  } catch (err) {
    if (activeAnalyzeController !== controller) return;
    if (err?.name === "AbortError") {
      showToast("已取消本次局部框选精批", "info", 3200);
      return;
    }
    showToast(err.message || "局部框选精批失败", "error", 4800);
  } finally {
    if (activeAnalyzeController === controller) {
      activeAnalyzeController = null;
      stopAnalyzeProgress();
      store.setLoading(false);
    }
  }
}

/**
 * V2.2 离屏加载图片并转为 JPEG Blob/File 的工具函数
 */
function loadImageFromSrc(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("无法加载原图执行图片处理"));
    img.src = src;
  });
}

function canvasToJpegFile(canvas, filename, quality = 0.92) {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => {
        if (!blob) {
          reject(new Error("生成处理后图片失败"));
          return;
        }
        resolve(new File([blob], filename, { type: "image/jpeg" }));
      },
      "image/jpeg",
      quality
    );
  });
}

/** V2.2 / V1.8.1 当前页顺时针无损旋转 90° 并自动重新分析（完整接入撤销/重做栈，一键撤回直退原图！） */
async function rotateCurrentPage90() {
  const page = store.getActivePage();
  if (!page || store.state.isLoading) return;
  const src = page.imageUrl || page.imageDataUrl;
  if (!src) return;

  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(false);

  // 缓存修改前原图 File，撤回时秒还原
  const prevFile = pageFileMap.get(page.id);
  if (prevFile && src) {
    pageFileByImageUrl.set(src, prevFile);
  }

  try {
    const img = await loadImageFromSrc(src);
    const srcW = img.naturalWidth || page.imageWidth;
    const srcH = img.naturalHeight || page.imageHeight;

    const canvas = document.createElement("canvas");
    canvas.width = srcH;
    canvas.height = srcW;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.translate(srcH, 0);
    ctx.rotate(Math.PI / 2);
    ctx.drawImage(img, 0, 0, srcW, srcH);

    const newFile = await canvasToJpegFile(canvas, page.filename || "rotated_note.jpg", 0.92);
    const newObjectUrl = URL.createObjectURL(newFile);
    pageFileByImageUrl.set(newObjectUrl, newFile);
    store.replacePageImage(
      page.id,
      {
        imageUrl: newObjectUrl,
        imageDataUrl: "",
        width: canvas.width,
        height: canvas.height,
      },
      { preserveHistory: true }
    );
    pageFileMap.set(page.id, newFile);

    compressImageUrlToDataUrl(newObjectUrl, { maxSide: 2000, quality: 0.88 })
      .then(({ dataUrl }) => store.updatePageImageDataUrl(page.id, dataUrl, newObjectUrl))
      .catch(() => {});

    showToast("已顺时针旋转 90°（可点「↶ 撤回」还原），正在重新分析…", "info", 2800);
    await runAnalyzeRequest(newFile, page.id, null, { preserveHistory: true });
  } catch (err) {
    showToast(err.message || "旋转图片失败", "error");
  }
}

/** V2.2 / V1.8.1 手动裁去桌边杂物并自动重新分析（完整接入撤销/重做栈，一键撤回直退裁剪前原图与批注！） */
async function cropCurrentPageByRect(cropBox) {
  const page = store.getActivePage();
  if (!page || store.state.isLoading) return;
  const src = page.imageUrl || page.imageDataUrl;
  if (!src) return;

  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(false);

  const prevFile = pageFileMap.get(page.id);
  if (prevFile && src) {
    pageFileByImageUrl.set(src, prevFile);
  }

  try {
    const img = await loadImageFromSrc(src);
    const srcW = img.naturalWidth || page.imageWidth;
    const srcH = img.naturalHeight || page.imageHeight;

    const sx = Math.max(0, Math.round(cropBox.x * srcW));
    const sy = Math.max(0, Math.round(cropBox.y * srcH));
    const sw = Math.max(80, Math.min(srcW - sx, Math.round(cropBox.w * srcW)));
    const sh = Math.max(80, Math.min(srcH - sy, Math.round(cropBox.h * srcH)));

    const canvas = document.createElement("canvas");
    canvas.width = sw;
    canvas.height = sh;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, sw, sh);
    ctx.drawImage(img, sx, sy, sw, sh, 0, 0, sw, sh);

    const newFile = await canvasToJpegFile(canvas, page.filename || "cropped_note.jpg", 0.92);
    const newObjectUrl = URL.createObjectURL(newFile);
    pageFileByImageUrl.set(newObjectUrl, newFile);
    store.replacePageImage(
      page.id,
      {
        imageUrl: newObjectUrl,
        imageDataUrl: "",
        width: sw,
        height: sh,
      },
      { preserveHistory: true }
    );
    pageFileMap.set(page.id, newFile);

    compressImageUrlToDataUrl(newObjectUrl, { maxSide: 2000, quality: 0.88 })
      .then(({ dataUrl }) => store.updatePageImageDataUrl(page.id, dataUrl, newObjectUrl))
      .catch(() => {});

    showToast("已裁去周边杂物（可点「↶ 撤回」还原原图），正在重新分析…", "info", 2800);
    await runAnalyzeRequest(newFile, page.id, null, { preserveHistory: true });
  } catch (err) {
    showToast(err.message || "裁剪图片失败", "error");
  }
}

/**
 * 统一多页图片追加与分析入口（支持单张上传、多选添页带批量进度、拖拽图片、手机扫码追加新页）
 */
async function handleImageFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => {
    if (!f) return false;
    return ACCEPTED_TYPES.has(f.type) || /\.(png|jpe?g|webp)$/i.test(f.name);
  });

  if (files.length === 0) {
    showToast("仅支持 PNG、JPG、WEBP 格式的笔记图片", "error");
    return;
  }

  closeInlineEditor(false);
  commitPendingTextHistory();
  commitPendingNudgeHistory();

  for (let idx = 0; idx < files.length; idx += 1) {
    const file = files[idx];
    const objectUrl = URL.createObjectURL(file);
    try {
      const { width, height } = await readImageNaturalSize(objectUrl);
      const page = store.addPage(
        {
          filename: file.name,
          imageUrl: objectUrl,
          imageDataUrl: "",
          imageWidth: width,
          imageHeight: height,
        },
        { switchTo: true }
      );
      pageFileMap.set(page.id, file);
      pageFileByImageUrl.set(objectUrl, file);

      compressImageUrlToDataUrl(objectUrl, { maxSide: 2000, quality: 0.88 })
        .then(({ dataUrl }) => {
          store.updatePageImageDataUrl(page.id, dataUrl, objectUrl);
        })
        .catch(() => {});

      const batchInfo =
        files.length > 1
          ? { current: idx + 1, total: files.length, filename: file.name }
          : null;
      await runAnalyzeRequest(file, page.id, batchInfo);
    } catch (err) {
      URL.revokeObjectURL(objectUrl);
      showToast(err.message || `无法读取图片 ${file.name}`, "error", 4200);
    }
  }
}

// ==================== 单条批注追问 AI ====================
async function handleSendFollowup(questionText) {
  const selected = store.getSelectedAnnotation();
  const question = String(questionText ?? dom.inputFollowup.value).trim();
  if (!selected || !question || isFollowupBusy) return;

  const opts = getCurrentAnalyzeOptions();
  const targetId = selected.id;
  const recentHistory = (selected.followups || []).slice(-6).map((item) => ({
    role: item.role,
    text: item.text,
  }));

  store.appendFollowupMessage(targetId, { role: "user", text: question });
  dom.inputFollowup.value = "";
  isFollowupBusy = true;
  syncFollowupControls();
  const startMs = Date.now();

  try {
    const result = await apiFollowup({
      annotation_id: selected.id,
      category: selected.category,
      annotation_text: selected.text,
      question,
      subject: opts.subject,
      style: opts.style,
      mode: opts.mode,
      history: recentHistory,
    });
    const elapsedMs =
      typeof result.elapsed_ms === "number" && result.elapsed_ms > 0
        ? result.elapsed_ms
        : Date.now() - startMs;
    store.recordUsage(result.usage, elapsedMs);
    const answer = result?.answer || "未获取到有效解答，请重试。";
    store.appendFollowupMessage(targetId, { role: "assistant", text: answer });
  } catch (err) {
    store.appendFollowupMessage(targetId, {
      role: "assistant",
      text: `追问失败：${err.message || "请检查后端或模型配置"}`,
    });
    showToast(err.message || "追问请求失败", "error", 4200);
  } finally {
    isFollowupBusy = false;
    syncFollowupControls();
  }
}

function syncFollowupControls() {
  dom.btnSendFollowup.disabled = isFollowupBusy;
  dom.btnSendFollowup.textContent = isFollowupBusy ? "思考中…" : "发送";
  dom.inputFollowup.disabled = isFollowupBusy;
  dom.followupChips.querySelectorAll(".followup-chip").forEach((chip) => {
    chip.disabled = isFollowupBusy;
  });
}

function renderFollowupThread(selected) {
  const list = Array.isArray(selected?.followups) ? selected.followups : [];
  dom.followupCount.textContent = String(list.length);

  if (list.length === 0) {
    dom.followupThread.innerHTML = `<div class="followup-empty">点击上方快捷问题，或直接输入你的疑问继续追问。</div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  for (const item of list) {
    const bubble = document.createElement("div");
    bubble.className = `followup-bubble ${item.role === "user" ? "is-user" : "is-assistant"}`;
    bubble.textContent = item.text;
    frag.appendChild(bubble);
  }
  dom.followupThread.replaceChildren(frag);
  dom.followupThread.scrollTop = dom.followupThread.scrollHeight;
}

// ==================== 手机局域网扫码秒传（自动追加为新的一页！） ====================
function stopMobilePolling() {
  if (mobilePollTimer) {
    clearInterval(mobilePollTimer);
    mobilePollTimer = null;
  }
}

function closeMobileSyncModal() {
  stopMobilePolling();
  mobileSessionId = null;
  isMobileFetchingImage = false;
  dom.mobileSyncModal.classList.add("hidden");
}

async function pollMobileOnce() {
  if (!mobileSessionId || isMobileFetchingImage) return;
  try {
    const data = await apiPollMobileSession(mobileSessionId);
    if (data.status === "expired") {
      dom.mobileSyncStatus.textContent = "二维码已过期，请点击「刷新二维码」重新生成";
      stopMobilePolling();
      return;
    }
    if (data.status === "ready" && data.image_url) {
      isMobileFetchingImage = true;
      dom.mobileSyncStatus.textContent = "已收到手机照片，正在追加为新笔记页…";
      stopMobilePolling();

      const imgRes = await fetch(data.image_url, { cache: "no-store" });
      if (!imgRes.ok) throw new Error(`拉取手机图片失败（HTTP ${imgRes.status}）`);
      const blob = await imgRes.blob();
      const fileName = data.filename || `mobile_note_${Date.now()}.jpg`;
      const mimeType = blob.type || "image/jpeg";
      const file = new File([blob], fileName, { type: mimeType });

      closeMobileSyncModal();
      const hasExisting = store.state.pages.length > 0;
      showToast(
        hasExisting
          ? `已收到手机拍照「${fileName}」，已自动追加为第 ${store.state.pages.length + 1} 页`
          : `已收到手机拍照「${fileName}」，立即生成四色批注`,
        "success"
      );
      await handleImageFiles([file]);
    }
  } catch (err) {
    isMobileFetchingImage = false;
    dom.mobileSyncStatus.textContent = err.message || "轮询连接异常，稍后重试…";
  }
}

async function refreshMobileSession() {
  stopMobilePolling();
  mobileSessionId = null;
  isMobileFetchingImage = false;
  dom.mobileQrBox.innerHTML = `<span class="spinner" aria-hidden="true"></span>`;
  dom.mobileUploadUrl.textContent = "正在生成局域网二维码…";
  dom.mobileSyncStatus.textContent = "正在创建传图会话…";

  try {
    const session = await apiGetMobileSession();
    mobileSessionId = session.sid;
    dom.mobileQrBox.innerHTML = session.qr_svg || "";
    dom.mobileUploadUrl.textContent = session.upload_url || "";
    dom.mobileSyncStatus.textContent = "等待手机扫码拍照…";

    mobilePollTimer = setInterval(pollMobileOnce, 1500);
  } catch (err) {
    dom.mobileQrBox.innerHTML = `<span style="font-size:12.5px;color:#C81E24;">二维码生成失败</span>`;
    dom.mobileSyncStatus.textContent = err.message || "无法连接本地后端服务";
  }
}

function openMobileSyncModal() {
  dom.mobileSyncModal.classList.remove("hidden");
  refreshMobileSession();
}

// ==================== 标记笔迹刷新（优先调后端 /api/ink/preview，失败回退本地） ====================
async function refreshStrokesForAnnotation(ann, recordHistory = true) {
  try {
    const data = await apiPreviewInk(ann);
    if (Array.isArray(data?.strokes) && data.strokes.length > 0) {
      store.updateAnnotation(ann.id, { strokes: data.strokes }, { recordHistory });
      return;
    }
  } catch {
    // 后端未联通或预览失败时优雅回退本地手绘笔迹
  }
  const fallbackStrokes = buildLocalFullStrokes(ann);
  store.updateAnnotation(ann.id, { strokes: fallbackStrokes }, { recordHistory });
}

// ==================== 手动新增批注 & 智能避让重排 ====================
async function handleAddManualAnnotation() {
  if (!store.state.image) return;
  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(false);
  store.setActiveTool("select");

  const placement = store.suggestManualPlacement();
  const category = "supplement";
  const catMeta = store.state.categories[category];
  const newId = `ann_manual_${Date.now().toString(36)}`;

  const draft = {
    id: newId,
    category,
    color: catMeta.color,
    text: "这里补充一条我的学习批注…",
    visible: true,
    mark_type: catMeta.default_mark || "underline",
    font_size: DEFAULT_FONT_SIZE,
    rotation: Number(((Math.random() - 0.5) * 2.4).toFixed(1)),
    anchor: placement.anchor,
    box: placement.box,
    strokes: [],
    followups: [],
    source: "manual",
  };
  draft.strokes = buildLocalFullStrokes(draft);

  const created = store.addAnnotation(draft);
  showToast("已在空白处新增批注，可直接编辑或拖拽调整", "success");

  try {
    const data = await apiPreviewInk(created);
    if (Array.isArray(data?.strokes) && data.strokes.length > 0) {
      store.updateAnnotation(created.id, { strokes: data.strokes }, { recordHistory: false });
    }
  } catch {
    // 本地笔迹已就绪
  }

  dom.propText.focus();
  dom.propText.select();
}

async function handleSmartRelayout() {
  const { image, annotations } = store.state;
  if (!image || annotations.length === 0) {
    showToast("当前没有可重排的批注", "info");
    return;
  }
  commitPendingTextHistory();
  commitPendingNudgeHistory();
  closeInlineEditor(true);

  store.setLoading(true, "正在避开笔记字迹重新排布批注…");
  try {
    const result = await apiRelayoutNotes(
      image.image_id || "",
      annotations.map(({ followups: _ignore, ...rest }) => rest),
      {
        preferMarginOutside: true,
        imageWidth: image.width,
        imageHeight: image.height,
      }
    );
    if (Array.isArray(result?.annotations)) {
      const followupById = new Map(annotations.map((a) => [a.id, a.followups || []]));
      const merged = result.annotations.map((a) => ({
        ...a,
        followups: followupById.get(a.id) || [],
      }));
      store.replaceAnnotations(merged);
      showToast("已完成智能避让重排（可按 Ctrl+Z 撤销）", "success");
    }
  } catch (err) {
    showToast(err.message || "智能重排失败，请检查后端服务", "error");
  } finally {
    store.setLoading(false);
  }
}

// ==================== UI 同步渲染函数 ====================
function syncHealthBadge(state) {
  if (!state.backendConnected) {
    dom.modeBadge.textContent = "等待后端连接";
    dom.modeBadge.className = "mode-badge is-offline";
    dom.modeBadge.title = "未检测到本地后端服务，请确认 uvicorn 已启动";
    return;
  }

  if (state.mode === "gemini" || state.mode === "gemini_deep") {
    dom.modeBadge.textContent = "Gemini 视觉模式";
    dom.modeBadge.className = "mode-badge is-gemini";
    dom.modeBadge.title = `当前已启用真实视觉看图批注（极速：${state.geminiModel} / 深度：${state.geminiDeepModel}）`;
  } else if (state.mode === "openai") {
    dom.modeBadge.textContent = "OpenAI 视觉模式";
    dom.modeBadge.className = "mode-badge is-gemini";
    dom.modeBadge.title = `当前已启用 OpenAI 兼容视觉模型（${state.lastRunModel || state.openaiModel}）`;
  } else {
    dom.modeBadge.textContent = "模拟批注模式";
    dom.modeBadge.className = "mode-badge is-online";
    dom.modeBadge.title =
      state.geminiConfigured || state.openaiConfigured
        ? "当前处于离线模拟模式，可在上传旁下拉切换为真实视觉模型"
        : "尚未在项目根目录 .env 中配置视觉模型密钥，当前使用离线模拟模式";
  }
}

function syncPagesSidebar(state) {
  const pages = state.pages || [];
  dom.btnClearNotebook.disabled = pages.length === 0 || state.isLoading;

  if (pages.length === 0) {
    dom.pagesList.innerHTML = `<div class="pages-empty">暂无页面<br />点击上方「+ 添页」</div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  pages.forEach((page, index) => {
    const isActive = index === state.activePageIndex;
    const card = document.createElement("div");
    card.className = `page-thumb-card${isActive ? " is-active" : ""}`;
    card.dataset.pageId = page.id;
    card.dataset.pageIndex = String(index);
    card.draggable = true;

    card.addEventListener("dragstart", (evt) => {
      draggingPageIndex = index;
      card.classList.add("is-dragging");
      if (evt.dataTransfer) {
        evt.dataTransfer.effectAllowed = "move";
        evt.dataTransfer.setData(PAGE_DRAG_MIME, String(index));
      }
    });

    card.addEventListener("dragover", (evt) => {
      if (!isInternalPageDrag(evt.dataTransfer)) return;
      evt.preventDefault();
      if (evt.dataTransfer) evt.dataTransfer.dropEffect = "move";
      const rect = card.getBoundingClientRect();
      const isAfter = evt.clientY > rect.top + rect.height / 2;
      card.classList.toggle("is-drag-over-before", !isAfter);
      card.classList.toggle("is-drag-over-after", isAfter);
    });

    card.addEventListener("dragleave", () => {
      card.classList.remove("is-drag-over-before", "is-drag-over-after");
    });

    card.addEventListener("drop", (evt) => {
      if (!isInternalPageDrag(evt.dataTransfer)) return;
      evt.preventDefault();
      evt.stopPropagation();
      const rawFrom = evt.dataTransfer?.getData(PAGE_DRAG_MIME);
      const fromIndex = rawFrom !== "" && rawFrom !== undefined ? Number(rawFrom) : draggingPageIndex;
      const rect = card.getBoundingClientRect();
      const isAfter = evt.clientY > rect.top + rect.height / 2;
      card.classList.remove("is-drag-over-before", "is-drag-over-after");
      draggingPageIndex = null;

      if (!Number.isInteger(fromIndex)) return;
      const insertSlot = isAfter ? index + 1 : index;
      const toIndex = fromIndex < insertSlot ? insertSlot - 1 : insertSlot;
      if (toIndex !== fromIndex) {
        store.reorderPage(fromIndex, toIndex);
      }
    });

    card.addEventListener("dragend", () => {
      draggingPageIndex = null;
      card.classList.remove("is-dragging", "is-drag-over-before", "is-drag-over-after");
      dom.pagesList
        .querySelectorAll(".is-drag-over-before, .is-drag-over-after, .is-dragging")
        .forEach((el) => el.classList.remove("is-drag-over-before", "is-drag-over-after", "is-dragging"));
    });

    const imgWrap = document.createElement("div");
    imgWrap.className = "page-thumb-img-wrap";

    const img = document.createElement("img");
    img.className = "page-thumb-img";
    img.src = page.imageUrl || page.imageDataUrl || "";
    img.alt = `第 ${index + 1} 页缩略图`;
    img.loading = "lazy";

    const idxBadge = document.createElement("span");
    idxBadge.className = "page-index-badge";
    idxBadge.textContent = `P${index + 1}`;

    const countBadge = document.createElement("span");
    countBadge.className = "page-count-badge";
    countBadge.textContent = `${page.annotations?.length || 0} 批`;

    imgWrap.appendChild(img);
    imgWrap.appendChild(idxBadge);
    imgWrap.appendChild(countBadge);

    const nameEl = document.createElement("div");
    nameEl.className = "page-thumb-name";
    // V3.0 优先展示 AI 生成的智能页摘要，悬停保留原始文件名
    nameEl.textContent = page.pageSummary || page.filename || `第 ${index + 1} 页`;
    nameEl.title = page.pageSummary
      ? `${page.pageSummary}（原文件：${page.filename || ""}）`
      : page.filename || "";

    const ops = document.createElement("div");
    ops.className = "page-thumb-ops";

    const btnUp = document.createElement("button");
    btnUp.className = "page-op-btn";
    btnUp.type = "button";
    btnUp.textContent = "↑";
    btnUp.title = "上移此页";
    btnUp.disabled = index === 0;
    btnUp.addEventListener("click", (evt) => {
      evt.stopPropagation();
      store.movePage(index, -1);
    });

    const btnDown = document.createElement("button");
    btnDown.className = "page-op-btn";
    btnDown.type = "button";
    btnDown.textContent = "↓";
    btnDown.title = "下移此页";
    btnDown.disabled = index === pages.length - 1;
    btnDown.addEventListener("click", (evt) => {
      evt.stopPropagation();
      store.movePage(index, 1);
    });

    const btnDel = document.createElement("button");
    btnDel.className = "page-op-btn is-del";
    btnDel.type = "button";
    btnDel.textContent = "×";
    btnDel.title = "删除此页";
    btnDel.addEventListener("click", (evt) => {
      evt.stopPropagation();
      if (pages.length > 1 || window.confirm("确定要删除这最后一页笔记吗？")) {
        pageFileMap.delete(page.id);
        store.deletePage(index);
      }
    });

    ops.appendChild(btnUp);
    ops.appendChild(btnDown);
    ops.appendChild(btnDel);

    card.appendChild(imgWrap);
    card.appendChild(nameEl);
    card.appendChild(ops);

    card.addEventListener("click", () => {
      commitPendingTextHistory();
      commitPendingNudgeHistory();
      closeInlineEditor(true);
      store.switchPage(index);
    });

    frag.appendChild(card);
  });

  dom.pagesList.replaceChildren(frag);
}

// ==================== V3.0 顶栏下拉菜单、右键快捷菜单与本地磁盘保险箱 ====================
function closeAllDropdowns() {
  dom.menuExport.classList.add("hidden");
  dom.menuProject.classList.add("hidden");
  dom.btnExportMenu.setAttribute("aria-expanded", "false");
  dom.btnProjectMenu.setAttribute("aria-expanded", "false");
}

function toggleDropdown(menuEl, btnEl) {
  const willOpen = menuEl.classList.contains("hidden");
  closeAllDropdowns();
  closeContextMenu();
  if (willOpen) {
    menuEl.classList.remove("hidden");
    btnEl.setAttribute("aria-expanded", "true");
  }
}

function closeContextMenu() {
  contextMenuTargetId = null;
  dom.contextMenu.classList.add("hidden");
}

function openContextMenu(annId, clientX, clientY) {
  const ann = store.getAnnotationById(annId);
  if (!ann) return;
  closeAllDropdowns();
  contextMenuTargetId = annId;

  dom.ctxItemMastery.textContent = ann.mastery === "mastered" ? "取消已掌握标记" : "标记已掌握 ✓";
  dom.ctxItemVisible.textContent = ann.visible === false ? "显示此条" : "隐藏此条";

  // 先展示以便读取真实宽高，再安全夹紧防止溢出视口
  dom.contextMenu.classList.remove("hidden");
  const menuW = dom.contextMenu.offsetWidth || 180;
  const menuH = dom.contextMenu.offsetHeight || 260;
  const left = clamp(clientX, 8, Math.max(8, window.innerWidth - menuW - 8));
  const top = clamp(clientY, 8, Math.max(8, window.innerHeight - menuH - 8));
  dom.contextMenu.style.left = `${left}px`;
  dom.contextMenu.style.top = `${top}px`;
}

/** 补齐所有尚未完成后台压缩页面的 imageDataUrl，供工程文件与本地保险箱共用 */
async function ensureAllPagesCompressedForSave() {
  for (const page of store.state.pages) {
    if (!page.imageDataUrl && page.imageUrl) {
      const { dataUrl } = await compressImageUrlToDataUrl(page.imageUrl, {
        maxSide: 2000,
        quality: 0.88,
      });
      store.updatePageImageDataUrl(page.id, dataUrl);
    }
  }
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} B`;
}

async function handleSaveLocalBackup() {
  if (store.state.pages.length === 0) {
    showToast("当前没有可备份的笔记页面", "info");
    return;
  }
  commitPendingTextHistory();
  commitPendingNudgeHistory();
  store.setLoading(true, "正在写入本机磁盘备份保险箱…");
  try {
    await ensureAllPagesCompressedForSave();
    const snap = store.exportNotebookSnapshot();
    const activePage = store.getActivePage();
    const title = activePage?.pageSummary || activePage?.filename?.replace(/\.[^.]+$/, "") || "墨伴笔记";
    const res = await apiSaveBackup(title, snap);
    const savedName = res?.backup?.name || "备份文件";
    showToast(`已安全备份到本地磁盘保险箱：${savedName}`, "success", 4200);
    if (!dom.backupModal.classList.contains("hidden")) {
      await refreshBackupListUI();
    }
  } catch (err) {
    showToast(err.message || "保存到本地保险箱失败", "error", 4500);
  } finally {
    store.setLoading(false);
  }
}

async function refreshBackupListUI() {
  dom.backupList.innerHTML = `<div class="review-empty">正在读取本地磁盘备份清单…</div>`;
  try {
    const data = await apiListBackups();
    const list = Array.isArray(data?.backups) ? data.backups : [];
    if (list.length === 0) {
      dom.backupList.innerHTML = `<div class="review-empty">本地保险箱暂无备份记录。点击下方「立即备份当前笔记」即可安全落盘！</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of list) {
      const row = document.createElement("div");
      row.className = "backup-item";

      const info = document.createElement("div");
      info.className = "backup-item-info";
      const titleEl = document.createElement("div");
      titleEl.className = "backup-item-title";
      titleEl.textContent = item.title || item.name;
      titleEl.title = item.name;

      const metaEl = document.createElement("div");
      metaEl.className = "backup-item-meta";
      const updated = item.updated_at ? new Date(item.updated_at).toLocaleString("zh-CN", { hour12: false }) : "";
      metaEl.textContent = `${item.page_count || 0} 页 · ${formatBytes(item.size_bytes)} · ${updated}`;

      info.appendChild(titleEl);
      info.appendChild(metaEl);

      const btnRestore = document.createElement("button");
      btnRestore.className = "btn btn-subtle";
      btnRestore.type = "button";
      btnRestore.textContent = "恢复此备份";
      btnRestore.addEventListener("click", async () => {
        btnRestore.disabled = true;
        btnRestore.textContent = "恢复中…";
        try {
          const loaded = await apiLoadBackup(item.name);
          if (!loaded?.project || !Array.isArray(loaded.project.pages)) {
            throw new Error("备份文件内容不完整");
          }
          closeInlineEditor(false);
          pageFileMap.clear();
          store.hydrateNotebook(loaded.project);
          closeBackupModal();
          showToast(`已从保险箱恢复「${item.title || item.name}」（共 ${loaded.project.pages.length} 页）`, "success", 4000);
        } catch (err) {
          showToast(err.message || "恢复备份失败", "error", 4500);
          btnRestore.disabled = false;
          btnRestore.textContent = "恢复此备份";
        }
      });

      row.appendChild(info);
      row.appendChild(btnRestore);
      frag.appendChild(row);
    }
    dom.backupList.replaceChildren(frag);
  } catch (err) {
    dom.backupList.innerHTML = `<div class="review-empty">读取本地保险箱失败：${err.message || "请确认后端已启动"}</div>`;
  }
}

function openBackupModal() {
  closeAllDropdowns();
  dom.backupModal.classList.remove("hidden");
  refreshBackupListUI();
}

function closeBackupModal() {
  dom.backupModal.classList.add("hidden");
}

// ==================== V1.8.0 浏览器真全屏专注模式、左右并排双图分屏与平滑聚焦 ====================
function setFocusMode(enabled, { skipFullscreenApi = false } = {}) {
  isFocusMode = Boolean(enabled);
  dom.appShell.classList.toggle("is-focus-mode", isFocusMode);
  dom.btnFocusMode.classList.toggle("is-active", isFocusMode);
  dom.btnExitFocus.classList.toggle("hidden", !isFocusMode);

  if (!skipFullscreenApi) {
    if (isFocusMode && !document.fullscreenElement) {
      document.documentElement.requestFullscreen?.().catch(() => {});
    } else if (!isFocusMode && document.fullscreenElement) {
      document.exitFullscreen?.().catch(() => {});
    }
  }

  if (store.state.image) {
    requestAnimationFrame(() => {
      applyStageZoom(store.state);
      scheduleStageOverlaySync();
    });
  }
}

/** 左右并排双图分屏：双向实时同步滚动位置（防递归死循环） */
function syncSplitScrollFromAnnotated() {
  if (!isSplitCompareActive || isSyncingSplitScroll) return;
  isSyncingSplitScroll = true;
  dom.splitOriginalScroll.scrollLeft = dom.stageScroll.scrollLeft;
  dom.splitOriginalScroll.scrollTop = dom.stageScroll.scrollTop;
  requestAnimationFrame(() => {
    isSyncingSplitScroll = false;
  });
}

function syncSplitScrollFromOriginal() {
  if (!isSplitCompareActive || isSyncingSplitScroll) return;
  isSyncingSplitScroll = true;
  dom.stageScroll.scrollLeft = dom.splitOriginalScroll.scrollLeft;
  dom.stageScroll.scrollTop = dom.splitOriginalScroll.scrollTop;
  scheduleStageOverlaySync();
  requestAnimationFrame(() => {
    isSyncingSplitScroll = false;
  });
}

function applySplitCompareUI() {
  const canShow = isSplitCompareActive && Boolean(store.state.image) && !store.state.compareOriginal;
  dom.btnSplitCompare.classList.toggle("is-active", canShow);
  dom.canvasViewport.classList.toggle("is-split-side-by-side", canShow);
  dom.splitOriginalPane.classList.toggle("hidden", !canShow);
  if (canShow && store.state.image) {
    const nextSrc = store.state.image.objectUrl || dom.noteImage.src || "";
    if (nextSrc && dom.splitOriginalImg.src !== nextSrc) {
      dom.splitOriginalImg.src = nextSrc;
    }
    const scaledW = Math.round(store.state.image.width * store.state.zoom);
    const scaledH = Math.round(store.state.image.height * store.state.zoom);
    dom.splitOriginalCanvas.style.width = `${scaledW}px`;
    dom.splitOriginalCanvas.style.height = `${scaledH}px`;
  }
}

function setSplitCompareActive(enabled) {
  isSplitCompareActive = Boolean(enabled) && Boolean(store.state.image);
  if (isSplitCompareActive && store.state.compareOriginal) {
    store.setCompareOriginal(false);
  }
  applySplitCompareUI();
  if (store.state.image) {
    requestAnimationFrame(() => {
      fitCanvasToViewport();
      syncSplitScrollFromAnnotated();
    });
  }
}

/** 点击右侧列表或跨页搜索命中项后，平滑滚动居中聚焦到对应批注 */
function scrollAnnotationIntoView(annOrId) {
  const ann = typeof annOrId === "string" ? store.getAnnotationById(annOrId) : annOrId;
  if (!ann || !store.state.image) return;
  const zoom = store.state.zoom || 1;
  const canvasRect = dom.stageCanvas.getBoundingClientRect();
  const scrollRect = dom.stageScroll.getBoundingClientRect();
  const targetClientX = canvasRect.left + (ann.box.x + ann.box.w / 2) * store.state.image.width * zoom;
  const targetClientY = canvasRect.top + (ann.box.y + ann.box.h / 2) * store.state.image.height * zoom;
  const desiredLeft = dom.stageScroll.scrollLeft + (targetClientX - (scrollRect.left + scrollRect.width / 2));
  const desiredTop = dom.stageScroll.scrollTop + (targetClientY - (scrollRect.top + scrollRect.height / 2));
  dom.stageScroll.scrollTo({
    left: Math.max(0, desiredLeft),
    top: Math.max(0, desiredTop),
    behavior: "smooth",
  });
}

function syncUsagePill(state) {
  const u = state.usageStats || {
    calls: 0,
    totalElapsedMs: 0,
    inputTokens: 0,
    outputTokens: 0,
    totalTokens: 0,
    hasEstimated: false,
  };
  if (u.calls === 0) {
    dom.usagePill.textContent = "AI 0次";
    dom.usagePill.title = "尚未产生 AI 调用；点击查看成长统计墙";
    return;
  }
  const tokStr =
    u.totalTokens >= 1000
      ? `${u.hasEstimated ? "~" : ""}${(u.totalTokens / 1000).toFixed(1)}k tok`
      : `${u.hasEstimated && u.totalTokens > 0 ? "~" : ""}${u.totalTokens} tok`;
  dom.usagePill.textContent = `AI ${u.calls}次 · ${tokStr}`;
  dom.usagePill.title = `累计调用 ${u.calls} 次 · 总耗时 ${(u.totalElapsedMs / 1000).toFixed(1)}s · 输入 ${u.inputTokens} / 输出 ${u.outputTokens} tokens（点击查看详情）`;
}

function syncToolbarState(state) {
  const hasImage = Boolean(state.image);
  const hasPages = state.pages.length > 0;
  const hasAnnotations = state.annotations.length > 0;

  dom.btnUndo.disabled = !store.canUndo();
  dom.btnRedo.disabled = !store.canRedo();
  dom.btnRegionMode.disabled = !hasImage || state.isLoading;
  dom.btnRotatePage.disabled = !hasImage || state.isLoading;
  dom.btnCropPage.disabled = !hasImage || state.isLoading;
  dom.btnAddAnnotation.disabled = !hasImage || state.isLoading;
  dom.btnRelayout.disabled = !hasImage || !hasAnnotations || state.isLoading;
  dom.btnPageFontDec.disabled = !hasImage || !hasAnnotations || state.isLoading;
  dom.btnPageFontInc.disabled = !hasImage || !hasAnnotations || state.isLoading;
  dom.btnCopyMerged.disabled = !hasImage || state.isLoading;
  dom.btnExportPreview.disabled = !hasImage || state.isLoading;
  dom.btnExportMerged.disabled = !hasImage || state.isLoading;
  dom.btnExportOverlay.disabled = !hasImage || state.isLoading;
  dom.btnCopyTransparent.disabled = !hasImage || state.isLoading;
  dom.btnExportPdf.disabled = !hasPages || state.isLoading;
  dom.btnExportMarkdown.disabled = !hasPages || state.isLoading;
  dom.btnExportProject.disabled = !hasPages || state.isLoading;
  dom.btnBackupSave.disabled = !hasPages || state.isLoading;
  dom.btnBackupSaveNow.disabled = !hasPages || state.isLoading;
  dom.btnSplitCompare.disabled = !hasImage;
  dom.btnClozeMode.disabled = !hasImage || !hasAnnotations || state.isLoading;
  dom.btnReanalyze.disabled = !hasImage || state.isLoading;
  dom.reviewBadge.textContent = String(store.getNotebookReviewCount());

  // 同步 6 种互斥画布工具高亮与启用状态
  dom.btnRegionMode.classList.toggle("is-active", state.activeTool === "region");
  dom.btnCropPage.classList.toggle("is-active", state.activeTool === "crop");
  dom.btnToolSelect.classList.toggle("is-active", state.activeTool === "select");
  dom.btnToolPen.classList.toggle("is-active", state.activeTool === "pen");
  dom.btnToolHighlighter.classList.toggle("is-active", state.activeTool === "highlighter");
  dom.btnToolEraser.classList.toggle("is-active", state.activeTool === "eraser");

  dom.btnToolPen.disabled = !hasImage || state.isLoading || state.clozeMode;
  dom.btnToolHighlighter.disabled = !hasImage || state.isLoading || state.clozeMode;
  dom.btnToolEraser.disabled = !hasImage || state.isLoading || state.clozeMode;

  // V1.6.0 同步自由笔 3 档粗细圆点高亮态
  dom.btnStrokeThin.classList.toggle("is-active", state.drawWidthLevel === "thin");
  dom.btnStrokeMedium.classList.toggle("is-active", state.drawWidthLevel === "medium");
  dom.btnStrokeThick.classList.toggle("is-active", state.drawWidthLevel === "thick");

  dom.btnClozeMode.classList.toggle("is-active", Boolean(state.clozeMode));

  // V1.8.1 同步三态引导线按钮文案与高亮态（点选 / 全显 / 隐藏）
  const arrowMode = normalizeArrowMode(state.arrowMode, state.showArrows);
  const arrowLabels = { selected: "引导线: 点选", all: "引导线: 全显", none: "引导线: 隐藏" };
  const arrowSpan = dom.btnToggleArrows.querySelector("span");
  if (arrowSpan) {
    arrowSpan.textContent = arrowLabels[arrowMode] || "引导线: 点选";
  } else {
    dom.btnToggleArrows.textContent = arrowLabels[arrowMode] || "引导线: 点选";
  }
  dom.btnToggleArrows.classList.toggle("is-active", arrowMode === "all");

  dom.stageScroll.classList.toggle("can-pan", hasImage && state.activeTool === "select");
  syncStageOutsideClasses(state);
  dom.compareBanner.classList.toggle("hidden", !hasImage || !state.compareOriginal);

  // V3.0 挖空自测悬浮状态条进度同步
  const showCloze = hasImage && Boolean(state.clozeMode);
  dom.clozeBanner.classList.toggle("hidden", !showCloze);
  if (showCloze) {
    const visibleAnns = store.getVisibleAnnotations();
    const visibleSet = new Set(visibleAnns.map((a) => a.id));
    const revealedCount = (state.revealedClozeIds || []).filter((id) => visibleSet.has(id)).length;
    dom.clozeProgressText.textContent = `挖空自测 · 已揭晓 ${revealedCount} / ${visibleAnns.length} 处`;
  }

  if (!hasImage && isSplitCompareActive) {
    isSplitCompareActive = false;
  }
  applySplitCompareUI();
  syncUsagePill(state);

  // 更新四色胶囊状态和条数
  const counts = store.getCategoryCounts();
  for (const cat of CATEGORY_ORDER) {
    const pill = dom.layerToggles.querySelector(`.layer-pill[data-category="${cat}"]`);
    if (pill) {
      const active = !state.compareOriginal && state.visibleLayers[cat] !== false;
      pill.classList.toggle("is-active", active);
    }
    if (dom.countBadges[cat]) {
      dom.countBadges[cat].textContent = String(counts[cat] || 0);
    }
  }

  // 加载态浮层（区分三阶段分析与普通轻加载）
  dom.loadingOverlay.classList.toggle("hidden", !state.isLoading);
  if (state.isLoading && !isAnalyzeProgressActive) {
    dom.loadingSteps.classList.add("hidden");
    dom.loadingElapsed.classList.add("hidden");
    dom.btnCancelAnalyze.classList.add("hidden");
  }
  if (state.loadingText) {
    dom.loadingText.textContent = state.loadingText;
  }

  // 空态与画布显隐
  dom.emptyDropzone.classList.toggle("hidden", hasImage);
  dom.stageScroll.classList.toggle("hidden", !hasImage);
  dom.zoomControls.classList.toggle("hidden", !hasImage);
}

function syncInspector(state) {
  dom.totalCountBadge.textContent = `${state.annotations.length} 条`;

  if (state.image) {
    const pagePrefix =
      state.pages.length > 1
        ? `第 ${state.activePageIndex + 1}/${state.pages.length} 页 · `
        : "";
    const fhCount = state.freehandStrokes?.length || 0;
    const fhSuffix = fhCount > 0 ? ` · ${fhCount} 笔手绘` : "";
    dom.noteMetaInfo.textContent = `${pagePrefix}${state.image.fileName} · ${state.image.width}×${state.image.height}${fhSuffix}`;
  } else {
    dom.noteMetaInfo.textContent = "尚未加载笔记图片";
  }

  const selected = store.getSelectedAnnotation();
  if (!selected) {
    dom.editorSection.classList.add("hidden");
    stopSpeechPlayback();
    dom.btnSpeakAnnotation.textContent = "朗读";
    dom.fabSpeak.textContent = "朗读";
  } else {
    dom.editorSection.classList.remove("hidden");
    const catMeta = state.categories[selected.category];
    dom.selectedBadge.textContent = `${catMeta?.label || selected.category} · ${selected.source === "manual" ? "手动" : "批注"}`;
    dom.selectedBadge.style.color = selected.color;
    dom.selectedBadge.style.background = catMeta?.bg || "rgba(61, 90, 88, 0.1)";

    if (document.activeElement !== dom.propText) {
      dom.propText.value = selected.text;
    }

    // 同步 V3.0 掌握度三态按钮与考点标签输入框
    const masteryVal = selected.mastery || "new";
    dom.propMasteryGroup.querySelectorAll(".mastery-option").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.mastery === masteryVal);
    });
    if (document.activeElement !== dom.propTags) {
      dom.propTags.value = (selected.tags || []).join(", ");
    }

    dom.propCategoryGroup.querySelectorAll(".cat-option").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.category === selected.category);
    });

    dom.propMarkType.value = selected.mark_type;
    dom.propFontSize.value = String(selected.font_size);
    dom.propFontSizeVal.textContent = `${selected.font_size} px`;
    dom.propRotation.value = String(selected.rotation);
    dom.propRotationVal.textContent = `${selected.rotation}°`;

    dom.btnToggleItemVisible.textContent = selected.visible === false ? "显示此条" : "隐藏此条";
    renderFollowupThread(selected);
    syncFollowupControls();
  }

  // V1.8.1 跨页考点标签：纯上下垂直折叠分类手风琴（默认全收起，点击某色分类在正下方自然换行展开，绝无横向滚动条）
  const allTags = store.getAllNotebookTags();
  if (activeTagFilter && !allTags.some((t) => t.tag === activeTagFilter)) {
    activeTagFilter = "";
  }
  if (allTags.length === 0) {
    dom.tagFilterWrap.classList.add("hidden");
    dom.tagFilterBar.replaceChildren();
  } else {
    dom.tagFilterWrap.classList.remove("hidden");
    const byCat = store.getAllNotebookTagsByCategory();
    const nonEmptyCats = CATEGORY_ORDER.filter((cat) => (byCat[cat] || []).length > 0);
    const allExpanded =
      nonEmptyCats.length > 0 && nonEmptyCats.every((cat) => expandedTagCategories.has(cat));
    dom.btnToggleTags.textContent = allExpanded ? "全部收起 ▴" : "全部展开 ▾";

    // 若当前激活了某个 #标签 筛选，在工具栏显示一键「清除筛选」小按钮
    const actionsWrap = dom.btnToggleTags.parentElement;
    if (actionsWrap) {
      let clearBtn = actionsWrap.querySelector(".tag-clear-chip");
      if (activeTagFilter) {
        if (!clearBtn) {
          clearBtn = document.createElement("button");
          clearBtn.type = "button";
          clearBtn.className = "tag-clear-chip";
          clearBtn.addEventListener("click", () => {
            activeTagFilter = "";
            syncInspector(store.state);
          });
          actionsWrap.prepend(clearBtn);
        }
        clearBtn.textContent = `✕ #${activeTagFilter}`;
        clearBtn.title = "清除当前标签筛选";
      } else if (clearBtn) {
        clearBtn.remove();
      }
    }

    const tagFrag = document.createDocumentFragment();
    for (const cat of nonEmptyCats) {
      const items = byCat[cat] || [];
      const catMeta = state.categories[cat];
      const isExpanded = expandedTagCategories.has(cat);
      const hasActiveInCat = Boolean(activeTagFilter) && items.some((t) => t.tag === activeTagFilter);

      const sectionEl = document.createElement("div");
      sectionEl.className = `tag-accordion-item${hasActiveInCat ? " has-active-tag" : ""}`;

      const headBtn = document.createElement("button");
      headBtn.type = "button";
      headBtn.className = "tag-accordion-head";
      headBtn.setAttribute("aria-expanded", String(isExpanded));

      const leftSpan = document.createElement("span");
      leftSpan.className = "tag-accordion-head-left";
      const dot = document.createElement("span");
      dot.className = "cat-dot";
      dot.style.background = catMeta?.color || "#3D5A58";
      leftSpan.appendChild(dot);
      leftSpan.appendChild(
        document.createTextNode(
          `${catMeta?.label || cat} (${items.length})${hasActiveInCat ? " · 已选" : ""}`
        )
      );

      const chevron = document.createElement("span");
      chevron.className = "tag-accordion-chevron";
      chevron.textContent = isExpanded ? "▾" : "▸";

      headBtn.appendChild(leftSpan);
      headBtn.appendChild(chevron);
      headBtn.addEventListener("click", () => {
        if (expandedTagCategories.has(cat)) {
          expandedTagCategories.delete(cat);
        } else {
          expandedTagCategories.add(cat);
        }
        syncInspector(store.state);
      });
      sectionEl.appendChild(headBtn);

      if (isExpanded) {
        const bodyEl = document.createElement("div");
        bodyEl.className = "tag-accordion-body";
        for (const { tag, count } of items) {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = `tag-filter-chip${activeTagFilter === tag ? " is-active" : ""}`;
          chip.textContent = `#${tag} (${count})`;
          chip.addEventListener("click", () => {
            activeTagFilter = activeTagFilter === tag ? "" : tag;
            syncInspector(store.state);
          });
          bodyEl.appendChild(chip);
        }
        sectionEl.appendChild(bodyEl);
      }

      tagFrag.appendChild(sectionEl);
    }
    dom.tagFilterBar.replaceChildren(tagFrag);
  }

  // V2.3 + V3.0 跨页全局搜索 / 考点标签筛选模式
  const q = globalSearchQuery.trim().toLowerCase();
  dom.btnClearSearch.classList.toggle("hidden", !q);
  if (q || activeTagFilter) {
    const matches = [];
    state.pages.forEach((page, pageIdx) => {
      const anns = Array.isArray(page.annotations) ? page.annotations : [];
      anns.forEach((ann) => {
        if (activeTagFilter && !(ann.tags || []).includes(activeTagFilter)) {
          return;
        }
        const textMatch = !q || String(ann.text || "").toLowerCase().includes(q);
        const tagMatch =
          !q || (ann.tags || []).some((t) => String(t).toLowerCase().includes(q));
        const followupMatch =
          !q || (ann.followups || []).some((m) => String(m.text || "").toLowerCase().includes(q));
        if (textMatch || tagMatch || followupMatch) {
          matches.push({
            pageIdx,
            pageNumber: pageIdx + 1,
            ann,
            followupMatch: Boolean(q) && !textMatch && !tagMatch && followupMatch,
          });
        }
      });
    });

    const filterLabel = activeTagFilter ? `#${activeTagFilter} · ` : "";
    dom.listSectionTitle.textContent = `${filterLabel}跨页命中 ${matches.length} 条`;
    if (matches.length === 0) {
      dom.annotationList.innerHTML = `<div class="list-empty">未在全部笔记页中找到符合筛选条件的批注。</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    for (const hit of matches) {
      const { pageIdx, pageNumber, ann, followupMatch } = hit;
      const catMeta = state.categories[ann.category];
      const card = document.createElement("div");
      card.className = `ann-card${state.activePageIndex === pageIdx && state.selectedId === ann.id ? " is-selected" : ""}`;

      const top = document.createElement("div");
      top.className = "ann-card-top";

      const catLabel = document.createElement("span");
      catLabel.className = "ann-card-cat";
      catLabel.style.color = ann.color;
      const dot = document.createElement("span");
      dot.className = "cat-dot";
      dot.style.background = ann.color;
      const pageBadge = document.createElement("span");
      pageBadge.className = "ann-card-page-badge";
      pageBadge.textContent = `P${pageNumber}`;
      catLabel.appendChild(pageBadge);
      catLabel.appendChild(dot);
      catLabel.appendChild(document.createTextNode(catMeta?.label || ann.category));

      const meta = document.createElement("span");
      meta.className = "ann-card-meta";
      meta.textContent = followupMatch ? "追问命中" : MARK_TYPE_LABELS[ann.mark_type] || ann.mark_type;

      top.appendChild(catLabel);
      top.appendChild(meta);

      const textP = document.createElement("p");
      textP.className = "ann-card-text";
      textP.textContent = ann.text || "（空批注）";

      card.appendChild(top);
      card.appendChild(textP);

      if (ann.tags?.length) {
        const tagRow = document.createElement("div");
        tagRow.className = "ann-card-tags";
        for (const t of ann.tags) {
          const span = document.createElement("span");
          span.className = "ann-mini-tag";
          span.textContent = `#${t}`;
          tagRow.appendChild(span);
        }
        card.appendChild(tagRow);
      }

      card.addEventListener("mouseenter", () => {
        if (store.state.activePageIndex === pageIdx) {
          renderer.setHoveredAnnotation(ann.id);
        }
      });
      card.addEventListener("mouseleave", () => {
        renderer.setHoveredAnnotation(null);
      });
      card.addEventListener("click", () => {
        commitPendingTextHistory();
        store.setActiveTool("select");
        if (store.state.activePageIndex !== pageIdx) {
          store.switchPage(pageIdx);
        }
        store.selectAnnotation(ann.id);
        requestAnimationFrame(() => {
          scrollAnnotationIntoView(ann.id);
          renderer.pulseHighlightAnnotation(ann.id);
        });
      });

      frag.appendChild(card);
    }
    dom.annotationList.replaceChildren(frag);
    return;
  }

  dom.listSectionTitle.textContent = "全部批注";
  if (!state.image) {
    dom.annotationList.innerHTML = `<div class="list-empty">上传笔记图后，四色批注将在此列出。</div>`;
    return;
  }
  if (state.annotations.length === 0) {
    dom.annotationList.innerHTML = `<div class="list-empty">暂无批注，可点击顶部“新增批注”手动添加。</div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  state.annotations.forEach((ann, index) => {
    const catMeta = state.categories[ann.category];
    const layerHidden = state.compareOriginal || state.visibleLayers[ann.category] === false;
    const isDimmed = ann.visible === false || layerHidden;

    const card = document.createElement("div");
    const isCardSelected =
      (state.selectedIds || []).includes(ann.id) || state.selectedId === ann.id;
    card.className = `ann-card${isCardSelected ? " is-selected" : ""}${isDimmed ? " is-dimmed" : ""}`;
    card.dataset.id = ann.id;

    const top = document.createElement("div");
    top.className = "ann-card-top";

    const catLabel = document.createElement("span");
    catLabel.className = "ann-card-cat";
    catLabel.style.color = ann.color;
    const dot = document.createElement("span");
    dot.className = "cat-dot";
    dot.style.background = ann.color;
    catLabel.appendChild(dot);
    catLabel.appendChild(document.createTextNode(`${catMeta?.label || ann.category} #${index + 1}`));

    const meta = document.createElement("span");
    meta.className = "ann-card-meta";
    meta.textContent =
      ann.visible === false
        ? "已隐藏"
        : MARK_TYPE_LABELS[ann.mark_type] || ann.mark_type;

    top.appendChild(catLabel);
    top.appendChild(meta);

    const textP = document.createElement("p");
    textP.className = "ann-card-text";
    textP.textContent = ann.text || "（空批注）";

    card.appendChild(top);
    card.appendChild(textP);

    if (ann.tags?.length) {
      const tagRow = document.createElement("div");
      tagRow.className = "ann-card-tags";
      for (const t of ann.tags) {
        const span = document.createElement("span");
        span.className = "ann-mini-tag";
        span.textContent = `#${t}`;
        tagRow.appendChild(span);
      }
      card.appendChild(tagRow);
    }

    card.addEventListener("mouseenter", () => {
      renderer.setHoveredAnnotation(ann.id);
    });
    card.addEventListener("mouseleave", () => {
      renderer.setHoveredAnnotation(null);
    });
    card.addEventListener("click", (evt) => {
      commitPendingTextHistory();
      store.setActiveTool("select");
      if (evt.shiftKey) {
        store.toggleSelectAnnotation(ann.id);
        return;
      }
      store.selectAnnotation(ann.id);
      requestAnimationFrame(() => {
        scrollAnnotationIntoView(ann.id);
        renderer.pulseHighlightAnnotation(ann.id);
      });
    });

    frag.appendChild(card);
  });

  dom.annotationList.replaceChildren(frag);
}

// ==================== 订阅状态驱动全部视图与自动保存 ====================
const PERSIST_REASONS = new Set([
  "page",
  "pages-meta",
  "notebook",
  "annotations",
  "freehand",
  "history",
  "history-image",
  "followup",
  "layers",
  "prefs",
  "font",
  "arrows",
  "usage",
  "mastery",
  "persist-only",
]);

store.subscribe((state, reason) => {
  if (PERSIST_REASONS.has(reason)) {
    scheduleAutoSaveNotebook();
  }
  if (reason === "persist-only") return;

  syncHealthBadge(state);
  syncToolbarState(state);

  if (reason === "font" || reason === "notebook") {
    document.documentElement.style.setProperty(
      "--font-handwriting",
      getFontFamilyByPreset(state.fontPreset)
    );
  }

  if (reason === "notebooks") {
    syncNotebookSwitcher(state);
    return;
  }

  if (reason === "page" || reason === "notebook" || reason === "history-image") {
    if (reason === "history-image") {
      // 撤回/重做恢复到不同图片版本时，同步恢复 pageFileMap 引用（若已缓存）
      const activePage = store.getActivePage();
      const restoredUrl = activePage?.imageUrl || activePage?.imageDataUrl || "";
      if (activePage) {
        if (restoredUrl && pageFileByImageUrl.has(restoredUrl)) {
          pageFileMap.set(activePage.id, pageFileByImageUrl.get(restoredUrl));
        } else {
          pageFileMap.delete(activePage.id);
        }
      }
    }
    syncActivePageStage(state, { refit: true });
    syncPagesSidebar(state);
    syncNotebookSwitcher(state);
    if (state.image) {
      renderer.render(state);
    }
    syncInspector(state);
    return;
  }

  if (reason === "pages-meta") {
    syncPagesSidebar(state);
    syncInspector(state);
    return;
  }

  if (reason === "tool") {
    renderer.syncToolState(state);
    renderer.updateSelection(state.selectedIds, state.selectedId);
    syncInspector(state);
    scheduleStageOverlaySync();
    return;
  }

  if (reason === "followup") {
    const selected = store.getSelectedAnnotation();
    if (selected) {
      renderFollowupThread(selected);
    }
    return;
  }

  if (state.image && reason === "zoom") {
    applyStageZoom(state);
    return;
  }

  if (reason === "usage") {
    syncUsagePill(state);
    return;
  }

  if (reason === "mastery") {
    syncInspector(state);
    return;
  }

  if (state.image && reason === "selection") {
    renderer.updateSelection(state.selectedIds, state.selectedId);
  } else if (
    state.image &&
    reason !== "health" &&
    reason !== "loading" &&
    reason !== "prefs"
  ) {
    renderer.render(state);
  }

  if (reason === "annotations" || reason === "history") {
    syncPagesSidebar(state);
    syncStageOutsideClasses(state);
  }
  if (reason !== "prefs" && reason !== "font") {
    syncInspector(state);
  }
  if (reason !== "health" && reason !== "loading" && reason !== "prefs") {
    scheduleStageOverlaySync();
  }
});

// ==================== Space 平移与键盘工具辅助 ====================
function isTypingElement(el) {
  return Boolean(
    el &&
      (el.tagName === "INPUT" ||
        el.tagName === "TEXTAREA" ||
        el.tagName === "SELECT" ||
        el.isContentEditable)
  );
}

function exitSpacePanMode() {
  isSpaceDown = false;
  panDragState = null;
  splitOrigPanState = null;
  dom.stageScroll.classList.remove("is-panning", "is-panning-active");
  renderer.setPanning(false);
}

// ==================== 事件监听绑定 ====================
function bindEvents() {
  // V1.9.0 原图加载完成后执行 48×48 暗底兜底检测（本地导入工程/历史恢复/裁剪图也能秒开霓虹荧光笔！）
  dom.noteImage.addEventListener("load", () => {
    const activePage = store.getActivePage();
    if (!activePage || !dom.noteImage.naturalWidth) return;
    const detectedDark = detectDarkBackgroundFromImage(dom.noteImage);
    if (detectedDark !== Boolean(activePage.isDarkBg)) {
      store.setPageDarkBg(activePage.id, detectedDark);
    }
  });

  // 上传与多页追加
  dom.btnUpload.addEventListener("click", () => dom.fileInput.click());
  dom.btnDropzoneUpload.addEventListener("click", (evt) => {
    evt.stopPropagation();
    dom.fileInput.click();
  });
  dom.emptyDropzone.addEventListener("click", () => dom.fileInput.click());
  dom.emptyDropzone.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter" || evt.key === " ") {
      evt.preventDefault();
      dom.fileInput.click();
    }
  });

  dom.fileInput.addEventListener("change", (evt) => {
    if (evt.target.files?.length) {
      handleImageFiles(evt.target.files);
    }
    dom.fileInput.value = "";
  });

  // 左侧多页栏：折叠 / 多选添页 / 清空笔记（折叠态同步写入本地布局记忆）
  dom.btnTogglePages.addEventListener("click", () => {
    const collapsed = dom.pagesSidebar.classList.toggle("is-collapsed");
    saveLayoutPrefs({ pagesCollapsed: collapsed });
    scheduleStageOverlaySync();
  });

  // V1.5.0 右侧批注面板自由拖宽分隔条（限制 260px ~ 480px 并自动持久化）
  dom.inspectorResizer.addEventListener("pointerdown", (evt) => {
    if (evt.button !== 0) return;
    evt.preventDefault();
    isResizingInspector = true;
    dom.inspectorResizer.classList.add("is-dragging");
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  });

  window.addEventListener("pointermove", (evt) => {
    if (!isResizingInspector) return;
    const nextW = applyInspectorWidthPx(window.innerWidth - evt.clientX);
    dom.inspectorResizer.dataset.pendingWidth = String(nextW);
    scheduleStageOverlaySync();
  });

  const endInspectorResize = () => {
    if (!isResizingInspector) return;
    isResizingInspector = false;
    dom.inspectorResizer.classList.remove("is-dragging");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    const widthNum = Number(dom.inspectorResizer.dataset.pendingWidth);
    if (Number.isFinite(widthNum) && widthNum >= 260 && widthNum <= 480) {
      saveLayoutPrefs({ inspectorWidth: widthNum });
    }
    scheduleStageOverlaySync();
  };
  window.addEventListener("pointerup", endInspectorResize);
  window.addEventListener("pointercancel", endInspectorResize);

  dom.btnAddPages.addEventListener("click", () => dom.inputAddPages.click());
  dom.inputAddPages.addEventListener("change", (evt) => {
    if (evt.target.files?.length) {
      handleImageFiles(evt.target.files);
    }
    dom.inputAddPages.value = "";
  });

  dom.btnClearNotebook.addEventListener("click", async () => {
    if (store.state.pages.length === 0) return;
    if (!window.confirm("确定要清空当前整本笔记（包括所有页面、批注和本地缓存）吗？此操作不可撤销。")) {
      return;
    }
    if (activeAnalyzeController) {
      activeAnalyzeController.abort();
      activeAnalyzeController = null;
    }
    closeInlineEditor(false);
    pageFileMap.clear();
    store.clearNotebook();
    await clearNotebookDB(store.state.activeNotebookId);
    store.setActiveNotebookMeta(store.state.activeNotebookId, { pageCount: 0 });
    showToast("已清空当前笔记本，随时可开启新笔记", "info");
  });

  // V1.6.0 左侧学科多笔记本切换 / 新建 / 重命名 / 删除
  dom.selectNotebook.addEventListener("change", () => {
    handleSwitchNotebook(dom.selectNotebook.value);
  });
  dom.btnNotebookAdd.addEventListener("click", handleCreateNotebook);
  dom.btnNotebookRename.addEventListener("click", handleRenameNotebook);
  dom.btnNotebookDelete.addEventListener("click", handleDeleteNotebook);

  // V3.0 顶栏「导出 ▾」与「工程 ▾」下拉菜单交互
  dom.btnExportMenu.addEventListener("click", (evt) => {
    evt.stopPropagation();
    toggleDropdown(dom.menuExport, dom.btnExportMenu);
  });
  dom.btnProjectMenu.addEventListener("click", (evt) => {
    evt.stopPropagation();
    toggleDropdown(dom.menuProject, dom.btnProjectMenu);
  });
  dom.menuExport.addEventListener("click", () => closeAllDropdowns());
  dom.menuProject.addEventListener("click", () => closeAllDropdowns());

  document.addEventListener("click", (evt) => {
    if (!evt.target.closest(".dropdown")) {
      closeAllDropdowns();
    }
    if (!evt.target.closest("#context-menu")) {
      closeContextMenu();
    }
  });

  // V3.0 挖空自测模式与悬浮控制条
  dom.btnClozeMode.addEventListener("click", () => {
    closeContextMenu();
    if (isSplitCompareActive) {
      isSplitCompareActive = false;
      applySplitCompareUI();
    }
    store.setClozeMode(!store.state.clozeMode);
  });
  dom.btnClozeHideAll.addEventListener("click", () => store.hideAllCloze());
  dom.btnClozeRevealAll.addEventListener("click", () => store.revealAllCloze());
  dom.btnClozeExit.addEventListener("click", () => store.setClozeMode(false));

  // V3.0 本地磁盘备份保险箱弹窗
  dom.btnBackupSave.addEventListener("click", handleSaveLocalBackup);
  dom.btnBackupOpen.addEventListener("click", openBackupModal);
  dom.btnCloseBackupModal.addEventListener("click", closeBackupModal);
  dom.btnBackupRefresh.addEventListener("click", refreshBackupListUI);
  dom.btnBackupSaveNow.addEventListener("click", handleSaveLocalBackup);
  dom.backupModal.addEventListener("click", (evt) => {
    if (evt.target === dom.backupModal) closeBackupModal();
  });

  // V3.0 画布右键快捷菜单操作分发
  dom.contextMenu.addEventListener("click", async (evt) => {
    const colorBtn = evt.target.closest(".ctx-color-dot");
    if (colorBtn && contextMenuTargetId) {
      const targetId = contextMenuTargetId;
      const nextCat = colorBtn.dataset.colorCat;
      const catMeta = store.state.categories[nextCat];
      closeContextMenu();
      const updated = store.updateAnnotation(
        targetId,
        { category: nextCat, color: catMeta ? catMeta.color : undefined },
        { recordHistory: true }
      );
      if (updated) await refreshStrokesForAnnotation(updated, false);
      return;
    }

    const itemBtn = evt.target.closest(".ctx-item");
    if (!itemBtn || !contextMenuTargetId) return;
    const targetId = contextMenuTargetId;
    const action = itemBtn.dataset.action;
    const ann = store.getAnnotationById(targetId);
    closeContextMenu();
    if (!ann) return;

    if (action === "edit") {
      store.selectAnnotation(targetId);
      dom.propText.focus();
      dom.propText.select();
    } else if (action === "followup") {
      store.selectAnnotation(targetId);
      dom.followupSection.open = true;
      dom.inputFollowup.focus();
    } else if (action === "speak") {
      toggleSpeakText(ann.text, {
        onStateChange: (speaking) => {
          dom.btnSpeakAnnotation.textContent = speaking ? "停止" : "朗读";
          dom.fabSpeak.textContent = speaking ? "停止" : "朗读";
        },
        onUnsupported: (msg) => showToast(msg, "info", 3600),
      });
    } else if (action === "mastered") {
      const nextMastery = ann.mastery === "mastered" ? "new" : "mastered";
      store.updateAnnotationMastery(store.state.activePageIndex, targetId, nextMastery);
      showToast(nextMastery === "mastered" ? "已打卡为「已掌握 ✓」" : "已取消「已掌握」标记", "success", 2200);
    } else if (action === "copy") {
      try {
        await navigator.clipboard.writeText(ann.text || "");
        showToast("已复制批注文字到剪贴板", "success", 2200);
      } catch {
        showToast("当前浏览器未授予剪贴板复制权限", "error");
      }
    } else if (action === "toggle-visible") {
      store.updateAnnotation(targetId, { visible: ann.visible === false }, { recordHistory: true });
    } else if (action === "delete") {
      store.deleteAnnotation(targetId);
      showToast("已删除该条批注（可按 Ctrl+Z 撤销）", "info");
    }
  });

  // 工程保存与导入（.inkmate.json）
  dom.btnExportProject.addEventListener("click", async () => {
    try {
      commitPendingTextHistory();
      commitPendingNudgeHistory();
      await ensureAllPagesCompressedForSave();
      const snap = store.exportNotebookSnapshot();
      const count = exportProjectFile(snap);
      showToast(`已导出 墨伴_笔记工程.inkmate.json（共 ${count} 页）`, "success");
    } catch (err) {
      showToast(err.message || "保存工程失败", "error");
    }
  });

  dom.btnImportProject.addEventListener("click", () => dom.inputImportProject.click());
  dom.inputImportProject.addEventListener("change", async (evt) => {
    const file = evt.target.files?.[0];
    dom.inputImportProject.value = "";
    if (!file) return;
    try {
      const notebook = await parseProjectFile(file);
      closeInlineEditor(false);
      pageFileMap.clear();
      store.hydrateNotebook(notebook);
      showToast(`已导入工程文件，共恢复 ${notebook.pages.length} 页笔记`, "success");
    } catch (err) {
      showToast(err.message || "导入工程文件失败", "error", 4600);
    }
  });

  // 整本高清 PDF 导出
  dom.btnExportPdf.addEventListener("click", async () => {
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    const snapPages = store.exportNotebookSnapshot().pages;
    const pages = snapPages.map((p, idx) => ({
      ...p,
      imageUrl: store.state.pages[idx]?.imageUrl || p.imageDataUrl,
    }));
    if (pages.length === 0) {
      showToast("请先上传笔记图片", "info");
      return;
    }

    store.setLoading(true, `正在离屏合成整本 PDF（1/${pages.length} 页）…`);
    try {
      const { pageCount } = await exportNotebookToPdf(
        pages,
        store.state.fontPreset,
        (done, total) => {
          store.setLoading(true, `正在离屏合成整本 PDF（${done}/${total} 页）…`);
        },
        { showArrows: Boolean(store.state.showArrows), arrowMode: store.state.arrowMode || "auto" }
      );
      showToast(`已导出 墨伴_整本批注.pdf（共 ${pageCount} 页）`, "success", 4200);
    } catch (err) {
      showToast(err.message || "导出整本 PDF 失败", "error", 4800);
    } finally {
      store.setLoading(false);
    }
  });

  // V2.4 整本 Markdown 讲义导出
  dom.btnExportMarkdown.addEventListener("click", () => {
    try {
      commitPendingTextHistory();
      commitPendingNudgeHistory();
      const snap = store.exportNotebookSnapshot();
      const pageCount = exportNotebookMarkdownFile(snap.pages, store.state.usageStats);
      showToast(`已导出 墨伴_整本学习讲义.md（共 ${pageCount} 页）`, "success", 3800);
    } catch (err) {
      showToast(err.message || "导出 Markdown 讲义失败", "error");
    }
  });

  // 三合一复习中心入口与 AI 统计胶囊直达成长墙
  const openReviewCenterWithTab = (initialTab = null) => {
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    const snap = store.exportNotebookSnapshot();
    const livePages = store.state.pages.map((p, idx) => ({
      ...snap.pages[idx],
      imageUrl: p.imageUrl || p.imageDataUrl,
    }));
    if (initialTab) {
      reviewCenter.activeTab = initialTab;
    }
    reviewCenter.open(livePages, store.state.usageStats);
  };

  dom.btnReviewCenter.addEventListener("click", () => openReviewCenterWithTab(null));
  dom.usagePill.addEventListener("click", () => openReviewCenterWithTab("growth"));

  // V1.8.0 真全屏专注模式按钮 & 原生全屏退出联动（Esc 退出原生全屏时自动恢复双侧栏）
  dom.btnFocusMode.addEventListener("click", () => setFocusMode(!isFocusMode));
  dom.btnExitFocus.addEventListener("click", () => setFocusMode(false));
  document.addEventListener("fullscreenchange", () => {
    if (!document.fullscreenElement && isFocusMode) {
      setFocusMode(false, { skipFullscreenApi: true });
    }
  });

  // V1.8.0 左右并排双图分屏：开关、双向滚动同步与左栏左键同步平移
  dom.btnSplitCompare.addEventListener("click", () => {
    setSplitCompareActive(!isSplitCompareActive);
  });

  dom.splitOriginalScroll.addEventListener(
    "scroll",
    () => {
      syncSplitScrollFromOriginal();
    },
    { passive: true }
  );

  dom.splitOriginalScroll.addEventListener("pointerdown", (evt) => {
    if (evt.button !== 0 && evt.button !== 1) return;
    if (
      evt.target === dom.splitOriginalScroll &&
      (evt.offsetX >= dom.splitOriginalScroll.clientWidth ||
        evt.offsetY >= dom.splitOriginalScroll.clientHeight)
    ) {
      return;
    }
    evt.preventDefault();
    splitOrigPanState = {
      startX: evt.clientX,
      startY: evt.clientY,
      scrollLeft: dom.splitOriginalScroll.scrollLeft,
      scrollTop: dom.splitOriginalScroll.scrollTop,
    };
  });

  window.addEventListener("pointermove", (evt) => {
    if (!splitOrigPanState) return;
    const dx = evt.clientX - splitOrigPanState.startX;
    const dy = evt.clientY - splitOrigPanState.startY;
    dom.splitOriginalScroll.scrollLeft = splitOrigPanState.scrollLeft - dx;
    dom.splitOriginalScroll.scrollTop = splitOrigPanState.scrollTop - dy;
    syncSplitScrollFromOriginal();
  });

  const endSplitOrigPan = () => {
    splitOrigPanState = null;
  };
  window.addEventListener("pointerup", endSplitOrigPan);
  window.addEventListener("pointercancel", endSplitOrigPan);

  // V1.8.1 右侧手风琴分类标签一键全部展开/全部收起
  dom.btnToggleTags.addEventListener("click", () => {
    const byCat = store.getAllNotebookTagsByCategory();
    const nonEmptyCats = CATEGORY_ORDER.filter((cat) => (byCat[cat] || []).length > 0);
    const allExpanded =
      nonEmptyCats.length > 0 && nonEmptyCats.every((cat) => expandedTagCategories.has(cat));
    if (allExpanded) {
      expandedTagCategories.clear();
    } else {
      nonEmptyCats.forEach((cat) => expandedTagCategories.add(cat));
    }
    syncInspector(store.state);
  });

  // 批注分析模式切换
  dom.selectAnalyzeMode.addEventListener("change", () => {
    store.setAnalyzeMode(dom.selectAnalyzeMode.value);
  });

  // 手机扫码传图弹窗
  dom.btnMobileSync.addEventListener("click", openMobileSyncModal);
  dom.btnCloseMobileModal.addEventListener("click", closeMobileSyncModal);
  dom.btnRefreshMobileQr.addEventListener("click", refreshMobileSession);
  dom.mobileSyncModal.addEventListener("click", (evt) => {
    if (evt.target === dom.mobileSyncModal) {
      closeMobileSyncModal();
    }
  });

  // 学科 / 风格 / 自定义补充要求 / 重新分析 / 本地字体预设
  dom.selectSubject.addEventListener("change", () => {
    store.setSubject(dom.selectSubject.value);
  });
  dom.selectStyle.addEventListener("change", () => {
    store.setStyle(dom.selectStyle.value);
  });
  dom.inputCustomHint.addEventListener("input", () => {
    store.setCustomHint(dom.inputCustomHint.value);
  });
  dom.inputCustomHint.addEventListener("keydown", async (evt) => {
    if (evt.key === "Enter" && store.getActivePage() && !store.state.isLoading) {
      evt.preventDefault();
      commitPendingTextHistory();
      closeInlineEditor(false);
      const activePage = store.getActivePage();
      const file = await resolveFileForPage(activePage);
      if (file) runAnalyzeRequest(file, activePage.id);
    }
  });
  dom.btnReanalyze.addEventListener("click", async () => {
    const activePage = store.getActivePage();
    if (!activePage) {
      showToast("请先上传一页笔记图片", "info");
      return;
    }
    commitPendingTextHistory();
    closeInlineEditor(false);
    const file = await resolveFileForPage(activePage);
    if (!file) {
      showToast("无法读取当前页原图用于重新分析", "error");
      return;
    }
    runAnalyzeRequest(file, activePage.id);
  });
  dom.selectFontPreset.addEventListener("change", () => {
    store.setFontPreset(dom.selectFontPreset.value);
  });

  // V1.8.1 三态引导线循环切换：点选（默认仅点中时显示 1 条）→ 全显 → 隐藏
  dom.btnToggleArrows.addEventListener("click", () => {
    const nextMode = store.cycleArrowMode();
    const modeDesc = {
      selected: "引导线已切为「点选」：默认隐藏，点击某条批注时仅显示该条 1 条箭头",
      all: "引导线已切为「全显」：全部批注均显示曲线引导线",
      none: "引导线已切为「隐藏」：隐藏全部引导线",
    };
    showToast(modeDesc[nextMode] || "", "info", 2800);
  });

  // V2.2 当前页 90° 无损旋转与手动裁边工具切换
  dom.btnRotatePage.addEventListener("click", rotateCurrentPage90);
  dom.btnCropPage.addEventListener("click", () => {
    const nextTool = store.state.activeTool === "crop" ? "select" : "crop";
    store.setActiveTool(nextTool);
    if (nextTool === "crop") {
      showToast("已开启裁边模式：在画布上拖拉选出需要保留的干净纸面区域", "info", 3200);
    }
  });

  // 5 种互斥画布工具切换
  dom.btnRegionMode.addEventListener("click", () => {
    const nextTool = store.state.activeTool === "region" ? "select" : "region";
    store.setActiveTool(nextTool);
    if (nextTool === "region") {
      showToast("已开启框选精批：在笔记图上拖动拉出想要深挖的区域", "info", 3000);
    }
  });

  [dom.btnToolSelect, dom.btnToolPen, dom.btnToolHighlighter, dom.btnToolEraser].forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      store.setActiveTool(btn.dataset.tool);
    });
  });

  dom.selectDrawCategory.addEventListener("change", () => {
    store.setDrawCategory(dom.selectDrawCategory.value);
  });

  // V1.6.0 自由笔 3 档粗细按钮组
  [dom.btnStrokeThin, dom.btnStrokeMedium, dom.btnStrokeThick].forEach((btn) => {
    btn.addEventListener("click", () => {
      store.setDrawWidthLevel(btn.dataset.width);
    });
  });

  // 一键取消正在进行的分析请求（AbortController）
  dom.btnCancelAnalyze.addEventListener("click", () => {
    if (activeAnalyzeController) {
      activeAnalyzeController.abort();
    }
  });

  // 全画布拖拽上传图片（严格隔离左侧页卡内部拖拽排序，绝不误弹上传遮罩）
  dom.canvasViewport.addEventListener("dragenter", (evt) => {
    if (isInternalPageDrag(evt.dataTransfer)) return;
    evt.preventDefault();
    dragFileCounter += 1;
    dom.dragOverlay.classList.remove("hidden");
  });
  dom.canvasViewport.addEventListener("dragover", (evt) => {
    if (isInternalPageDrag(evt.dataTransfer)) return;
    evt.preventDefault();
  });
  dom.canvasViewport.addEventListener("dragleave", (evt) => {
    if (isInternalPageDrag(evt.dataTransfer)) return;
    evt.preventDefault();
    dragFileCounter = Math.max(0, dragFileCounter - 1);
    if (dragFileCounter === 0) {
      dom.dragOverlay.classList.add("hidden");
    }
  });
  dom.canvasViewport.addEventListener("drop", (evt) => {
    if (isInternalPageDrag(evt.dataTransfer)) return;
    evt.preventDefault();
    dragFileCounter = 0;
    dom.dragOverlay.classList.add("hidden");
    if (evt.dataTransfer?.files?.length) {
      handleImageFiles(evt.dataTransfer.files);
    }
  });

  // 四色图层胶囊开关
  dom.layerToggles.addEventListener("click", (evt) => {
    const pill = evt.target.closest(".layer-pill");
    if (!pill) return;
    store.toggleLayer(pill.dataset.category);
  });

  // 撤销 / 重做按钮（支持批注、自由笔、裁边与旋转全撤销并友好提示）
  const runUndoWithFeedback = () => {
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    const res = store.undo();
    if (res && res.imageChanged) {
      showToast("已撤回裁剪/旋转更改，恢复原图与原批注", "info", 2600);
    }
  };
  const runRedoWithFeedback = () => {
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    const res = store.redo();
    if (res && res.imageChanged) {
      showToast("已重做裁剪/旋转更改", "info", 2200);
    }
  };
  dom.btnUndo.addEventListener("click", runUndoWithFeedback);
  dom.btnRedo.addEventListener("click", runRedoWithFeedback);

  // 新增批注 / 智能避让重排 / V1.7.0 整页批注字号一键统调
  dom.btnAddAnnotation.addEventListener("click", handleAddManualAnnotation);
  dom.btnRelayout.addEventListener("click", handleSmartRelayout);

  const adjustAllPageAnnotationFonts = (delta) => {
    const anns = store.state.annotations || [];
    if (anns.length === 0) return;
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    const updated = store.batchUpdateAnnotations(
      anns.map((a) => a.id),
      (ann) => {
        const nextSize = clamp(
          (ann.font_size || DEFAULT_FONT_SIZE) + delta,
          MIN_FONT_SIZE,
          MAX_FONT_SIZE
        );
        return nextSize === ann.font_size ? null : { font_size: nextSize };
      },
      { recordHistory: true }
    );
    if (updated.length > 0) {
      showToast(
        `已同步${delta > 0 ? "放大" : "缩小"}本页 ${updated.length} 条批注字号（可按 Ctrl+Z 撤销）`,
        "info",
        2200
      );
    } else {
      showToast(delta > 0 ? "本页全部批注已达最大字号" : "本页全部批注已达最小字号", "info", 1800);
    }
  };
  dom.btnPageFontDec.addEventListener("click", () => adjustAllPageAnnotationFonts(-2));
  dom.btnPageFontInc.addEventListener("click", () => adjustAllPageAnnotationFonts(2));

  // V1.6.0 一键复制带批注合成图 & 导出预览与画质弹窗
  dom.btnCopyMerged.addEventListener("click", async () => {
    const pageSource = buildCurrentPageExportSource();
    if (!pageSource) {
      showToast("请先上传笔记图片", "info");
      return;
    }
    try {
      const { width, height, drawnCount } = await copyMergedPngToClipboard(pageSource, {
        fontPreset: store.state.fontPreset,
        showArrows: Boolean(store.state.showArrows),
        arrowMode: normalizeArrowMode(store.state.arrowMode, store.state.showArrows),
        compareOriginal: store.state.compareOriginal,
      });
      showToast(
        `已复制带批注合成图到剪贴板（${drawnCount} 项可见，${width}×${height}），可直接粘贴到微信/Word`,
        "success",
        3800
      );
    } catch (err) {
      showToast(err.message || "复制合成图失败", "error", 4800);
    }
  });

  dom.btnExportPreview.addEventListener("click", openExportPreviewModal);
  dom.btnCloseExportPreview.addEventListener("click", closeExportPreviewModal);
  dom.exportPreviewModal.addEventListener("click", (evt) => {
    if (evt.target === dom.exportPreviewModal) {
      closeExportPreviewModal();
    }
  });
  dom.selectExportQuality.addEventListener("change", refreshExportPreview);
  dom.selectExportContent.addEventListener("change", refreshExportPreview);
  dom.chkExportArrows.addEventListener("change", refreshExportPreview);

  dom.btnPreviewCopy.addEventListener("click", async () => {
    const pageSource = buildCurrentPageExportSource();
    if (!pageSource) return;
    const includeBase = dom.selectExportContent.value !== "overlay";
    const showArrows = Boolean(dom.chkExportArrows.checked);
    try {
      if (includeBase) {
        const { width, height } = await copyMergedPngToClipboard(pageSource, {
          fontPreset: store.state.fontPreset,
          showArrows,
          compareOriginal: false,
        });
        showToast(`已复制合成图到剪贴板（${width}×${height}），可直接 Ctrl+V 分享`, "success", 3400);
      } else {
        const res = await renderPageToBlob(pageSource, {
          includeBase: false,
          format: "png",
          fontPreset: store.state.fontPreset,
          showArrows,
          compareOriginal: false,
        });
        if (!navigator.clipboard?.write || typeof window.ClipboardItem !== "function") {
          throw new Error("当前浏览器不支持直接复制透明 PNG，请点击「下载图片」");
        }
        await navigator.clipboard.write([new window.ClipboardItem({ "image/png": res.blob })]);
        showToast(`已复制透明批注层到剪贴板（${res.width}×${res.height}）`, "success", 3200);
      }
    } catch (err) {
      showToast(err.message || "复制图片到剪贴板失败", "error", 4600);
    }
  });

  dom.btnPreviewDownload.addEventListener("click", () => {
    if (!exportPreviewLastResult?.blob) return;
    triggerBlobDownload(exportPreviewLastResult.blob, exportPreviewLastResult.filename);
    showToast(`已下载 ${exportPreviewLastResult.filename}`, "success", 2800);
  });

  // 单页 PNG 导出与一键复制透明层
  dom.btnExportMerged.addEventListener("click", async () => {
    try {
      const { width, height, drawnCount } = await exportMergedPng(store.state, dom.noteImage);
      const hint =
        drawnCount === 0 && store.state.compareOriginal
          ? "（当前处于对比原图模式，仅导出了原图）"
          : `（含 ${drawnCount} 项可见批注/笔迹，${width}×${height}）`;
      showToast(`已导出 墨伴_批注合成.png ${hint}`, "success");
    } catch (err) {
      showToast(err.message || "导出合成图失败", "error");
    }
  });

  dom.btnExportOverlay.addEventListener("click", async () => {
    try {
      const { width, height, drawnCount } = await exportOverlayPng(store.state, dom.noteImage);
      const hint =
        drawnCount === 0
          ? "（当前无可见批注，已导出空白透明层）"
          : `（含 ${drawnCount} 项可见批注/笔迹，${width}×${height}）`;
      showToast(`已导出 墨伴_纯批注层.png ${hint}`, "success");
    } catch (err) {
      showToast(err.message || "导出纯批注层失败", "error");
    }
  });

  dom.btnCopyTransparent.addEventListener("click", async () => {
    try {
      const { width, height, drawnCount } = await copyOverlayPngToClipboard(
        store.state,
        dom.noteImage
      );
      showToast(
        `已复制透明批注层到剪贴板（${drawnCount} 项可见，${width}×${height}），可直接粘贴`,
        "success",
        3800
      );
    } catch (err) {
      showToast(err.message || "复制透明层失败", "error", 4800);
    }
  });

  // 画布缩放按钮 & 鼠标滚轮直接以光标为中心局部放大/缩小（无需按 Ctrl）
  dom.btnZoomIn.addEventListener("click", () => store.setZoom(store.state.zoom * 1.15));
  dom.btnZoomOut.addEventListener("click", () => store.setZoom(store.state.zoom * 0.87));
  dom.btnZoomFit.addEventListener("click", fitCanvasToViewport);

  dom.canvasViewport.addEventListener(
    "wheel",
    (evt) => {
      if (!store.state.image) return;
      if (
        reviewCenter.isOpen() ||
        !dom.mobileSyncModal.classList.contains("hidden") ||
        !dom.backupModal.classList.contains("hidden") ||
        !dom.shortcutsModal.classList.contains("hidden") ||
        !dom.exportPreviewModal.classList.contains("hidden")
      ) {
        return;
      }
      closeContextMenu();
      evt.preventDefault();

      const oldZoom = store.state.zoom || 1;
      // V1.7.0 区分触控板连续细粒度/双指捏合缩放与鼠标阶梯滚轮
      const isFineTrackpad = evt.ctrlKey || Math.abs(evt.deltaY) < 40;
      const factor = isFineTrackpad
        ? Math.exp(-clamp(evt.deltaY, -120, 120) * 0.0028)
        : evt.deltaY < 0
          ? 1.12
          : 0.89;
      zoomToAtPoint(oldZoom * factor, evt);
    },
    { passive: false }
  );

  // V1.4.0 双击画布空白区快速切换「150% 局部 ↔ 适应屏幕」（严格排除批注与工具控件）
  dom.stageScroll.addEventListener("dblclick", (evt) => {
    if (!store.state.image || store.state.isLoading) return;
    if (store.state.activeTool !== "select" || store.state.clozeMode) return;
    if (
      evt.target.closest(".annotation-item") ||
      evt.target.closest(".annotation-anchor-editor") ||
      evt.target.closest(".annotation-anchor-box") ||
      evt.target.closest(".anchor-handle") ||
      evt.target.closest(".box-resize-handle") ||
      evt.target.closest(".box-corner-handle") ||
      evt.target.closest(".box-corner-hit") ||
      evt.target.closest(".box-rotate-handle") ||
      evt.target.closest(".cloze-mask-group") ||
      evt.target.closest("#floating-ann-bar") ||
      evt.target.closest("#canvas-minimap") ||
      evt.target.closest("button, input, select, textarea")
    ) {
      return;
    }

    const fitZoom = computeFitZoom();
    if (store.state.zoom <= fitZoom + 0.08) {
      zoomToAtPoint(1.5, evt);
    } else {
      fitCanvasToViewport();
    }
  });

  // 滚动画布或缩放窗口时实时重算悬浮微工具条、迷你小地图并同步并排分屏左侧原图
  dom.stageScroll.addEventListener(
    "scroll",
    () => {
      syncSplitScrollFromAnnotated();
      scheduleStageOverlaySync();
    },
    { passive: true }
  );
  window.addEventListener("resize", () => {
    scheduleStageOverlaySync();
  });

  // V1.4.0 / V1.5.0 选中批注就地悬浮微工具条事件绑定（支持单选与多选批量单步撤回）
  dom.floatingAnnBar.addEventListener("pointerdown", (evt) => {
    evt.stopPropagation();
  });
  dom.floatingAnnBar.addEventListener("dblclick", (evt) => {
    evt.stopPropagation();
  });
  dom.floatingAnnBar.addEventListener("click", async (evt) => {
    const colorDot = evt.target.closest(".fab-color-dot");
    if (!colorDot) return;
    const selectedList = store.getSelectedAnnotations();
    if (selectedList.length === 0) return;
    const nextCategory = colorDot.dataset.cat;
    if (!nextCategory) return;
    commitPendingTextHistory();
    const catMeta = store.state.categories[nextCategory];

    if (selectedList.length >= 2) {
      const updatedList = store.batchUpdateAnnotations(
        selectedList.map((a) => a.id),
        (ann) =>
          ann.category === nextCategory
            ? null
            : { category: nextCategory, color: catMeta ? catMeta.color : ann.color },
        { recordHistory: true }
      );
      if (updatedList.length > 0) {
        await Promise.all(updatedList.map((u) => refreshStrokesForAnnotation(u, false)));
      }
      return;
    }

    const selected = selectedList[0];
    if (nextCategory === selected.category) return;
    const updated = store.updateAnnotation(
      selected.id,
      { category: nextCategory, color: catMeta ? catMeta.color : selected.color },
      { recordHistory: true }
    );
    if (updated) {
      await refreshStrokesForAnnotation(updated, false);
    }
  });

  dom.fabFontDec.addEventListener("click", () => {
    const selectedList = store.getSelectedAnnotations();
    if (selectedList.length === 0) return;
    commitPendingTextHistory();
    if (selectedList.length >= 2) {
      store.batchUpdateAnnotations(
        selectedList.map((a) => a.id),
        (ann) => {
          const nextSize = clamp((ann.font_size || DEFAULT_FONT_SIZE) - 2, MIN_FONT_SIZE, MAX_FONT_SIZE);
          return nextSize === ann.font_size ? null : { font_size: nextSize };
        },
        { recordHistory: true }
      );
      return;
    }
    const selected = selectedList[0];
    const nextSize = clamp((selected.font_size || DEFAULT_FONT_SIZE) - 2, MIN_FONT_SIZE, MAX_FONT_SIZE);
    if (nextSize === selected.font_size) return;
    store.updateAnnotation(selected.id, { font_size: nextSize }, { recordHistory: true });
  });

  dom.fabFontInc.addEventListener("click", () => {
    const selectedList = store.getSelectedAnnotations();
    if (selectedList.length === 0) return;
    commitPendingTextHistory();
    if (selectedList.length >= 2) {
      store.batchUpdateAnnotations(
        selectedList.map((a) => a.id),
        (ann) => {
          const nextSize = clamp((ann.font_size || DEFAULT_FONT_SIZE) + 2, MIN_FONT_SIZE, MAX_FONT_SIZE);
          return nextSize === ann.font_size ? null : { font_size: nextSize };
        },
        { recordHistory: true }
      );
      return;
    }
    const selected = selectedList[0];
    const nextSize = clamp((selected.font_size || DEFAULT_FONT_SIZE) + 2, MIN_FONT_SIZE, MAX_FONT_SIZE);
    if (nextSize === selected.font_size) return;
    store.updateAnnotation(selected.id, { font_size: nextSize }, { recordHistory: true });
  });

  dom.fabMarkType.addEventListener("change", async () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    commitPendingTextHistory();
    const updated = store.updateAnnotation(
      selected.id,
      { mark_type: dom.fabMarkType.value },
      { recordHistory: false }
    );
    if (updated) {
      await refreshStrokesForAnnotation(updated, true);
    }
  });

  dom.fabFollowup.addEventListener("click", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    dom.followupSection.open = true;
    dom.inputFollowup.focus();
  });

  dom.fabSpeak.addEventListener("click", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    toggleSpeakText(selected.text, {
      onStateChange: (speaking) => {
        dom.btnSpeakAnnotation.textContent = speaking ? "停止" : "朗读";
        dom.fabSpeak.textContent = speaking ? "停止" : "朗读";
      },
      onUnsupported: (msg) => showToast(msg, "info", 3600),
    });
  });

  dom.fabCopy.addEventListener("click", async () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    try {
      await navigator.clipboard.writeText(selected.text || "");
      showToast("已复制批注文字到剪贴板", "success", 2200);
    } catch {
      showToast("当前浏览器未授予剪贴板复制权限", "error");
    }
  });

  dom.fabToggleVisible.addEventListener("click", () => {
    const selectedList = store.getSelectedAnnotations();
    if (selectedList.length === 0) return;
    commitPendingTextHistory();
    if (selectedList.length >= 2) {
      const anyVisible = selectedList.some((a) => a.visible !== false);
      const nextVisible = !anyVisible;
      store.batchUpdateAnnotations(
        selectedList.map((a) => a.id),
        (ann) => (Boolean(ann.visible !== false) === nextVisible ? null : { visible: nextVisible }),
        { recordHistory: true }
      );
      return;
    }
    const selected = selectedList[0];
    store.updateAnnotation(
      selected.id,
      { visible: selected.visible === false },
      { recordHistory: true }
    );
  });

  dom.fabDelete.addEventListener("click", () => {
    const selectedList = store.getSelectedAnnotations();
    if (selectedList.length === 0) return;
    commitPendingTextHistory();
    if (selectedList.length >= 2) {
      const count = store.batchDeleteAnnotations(selectedList.map((a) => a.id));
      if (count > 0) {
        showToast(`已批量删除 ${count} 条批注（可按 Ctrl+Z 一次性撤销）`, "info");
      }
      return;
    }
    store.deleteAnnotation(selectedList[0].id);
    showToast("已删除该条批注（可按 Ctrl+Z 撤销）", "info");
  });

  // V1.4.0 迷你导航小地图点击 / 拖动 60fps 瞬移与收起展开（严禁抢外层左键平移）
  dom.canvasMinimap.addEventListener("pointerdown", (evt) => {
    evt.stopPropagation();
  });
  dom.canvasMinimap.addEventListener("dblclick", (evt) => {
    evt.stopPropagation();
  });
  dom.btnMinimapToggle.addEventListener("click", (evt) => {
    evt.stopPropagation();
    isMinimapCollapsed = !isMinimapCollapsed;
    syncMinimap();
  });
  dom.minimapBody.addEventListener("pointerdown", (evt) => {
    if (evt.button !== 0) return;
    evt.stopPropagation();
    evt.preventDefault();
    isDraggingMinimap = true;
    try {
      dom.minimapBody.setPointerCapture(evt.pointerId);
    } catch {
      // 忽略不支持指针捕获的虚拟事件
    }
    jumpToMinimapClientPoint(evt.clientX, evt.clientY);
  });
  dom.minimapBody.addEventListener("pointermove", (evt) => {
    if (!isDraggingMinimap) return;
    evt.stopPropagation();
    jumpToMinimapClientPoint(evt.clientX, evt.clientY);
  });
  const endMinimapDrag = (evt) => {
    if (!isDraggingMinimap) return;
    isDraggingMinimap = false;
    try {
      if (evt?.pointerId !== undefined) {
        dom.minimapBody.releasePointerCapture(evt.pointerId);
      }
    } catch {
      // 忽略已释放的指针捕获
    }
  };
  dom.minimapBody.addEventListener("pointerup", endMinimapDrag);
  dom.minimapBody.addEventListener("pointercancel", endMinimapDrag);

  // V1.4.0 快捷键速查弹窗绑定
  dom.btnShortcutsHelp.addEventListener("click", toggleShortcutsModal);
  dom.btnCloseShortcuts.addEventListener("click", closeShortcutsModal);
  dom.shortcutsModal.addEventListener("click", (evt) => {
    if (evt.target === dom.shortcutsModal) {
      closeShortcutsModal();
    }
  });

  // V1.4.0 Ctrl+V 直接粘贴剪贴板截图秒批注（绝不拦截普通文本框中的纯文本粘贴）
  window.addEventListener("paste", (evt) => {
    const clipboardData = evt.clipboardData;
    if (!clipboardData) return;

    let imageFile = null;
    const items = clipboardData.items;
    if (items && items.length > 0) {
      for (const item of items) {
        if (item.kind === "file" && item.type && item.type.startsWith("image/")) {
          imageFile = item.getAsFile();
          if (imageFile) break;
        }
      }
    }
    // 兜底兼容部分截图软件把图片写入 clipboardData.files 而非 items 的情况
    if (!imageFile && clipboardData.files && clipboardData.files.length > 0) {
      for (const file of clipboardData.files) {
        if (file && file.type && file.type.startsWith("image/")) {
          imageFile = file;
          break;
        }
      }
    }
    // 剪贴板中无图片时完全放行，绝不干扰文本框里的纯文本粘贴
    if (!imageFile) return;

    if (store.state.isLoading) {
      evt.preventDefault();
      showToast("当前正在分析上一页笔记，请稍候再粘贴截图", "info", 2800);
      return;
    }

    evt.preventDefault();
    const mimeType = imageFile.type || "image/png";
    const fileName = buildClipboardImageFilename(mimeType);
    const namedFile = new File([imageFile], fileName, { type: mimeType });
    showToast(`已读取剪贴板截图（${fileName}），立即生成四色批注…`, "info", 3200);
    handleImageFiles([namedFile]);
  });

  // 默认左键拖动画布空白/纸面平移看局部（兼容中键拖动与 Space 拖动；不与批注编辑/画笔/框选/微工具条/小地图/滚动条冲突）
  dom.stageScroll.addEventListener("pointerdown", (evt) => {
    // 放行原生滚动条点击拖动
    if (
      evt.target === dom.stageScroll &&
      (evt.offsetX >= dom.stageScroll.clientWidth || evt.offsetY >= dom.stageScroll.clientHeight)
    ) {
      return;
    }

    const isMiddlePan = evt.button === 1;
    const isSpacePan = isSpaceDown && evt.button === 0;
    const isDirectLeftPan =
      evt.button === 0 &&
      store.state.activeTool === "select" &&
      !evt.target.closest(".annotation-item") &&
      !evt.target.closest(".cloze-mask-group") &&
      !evt.target.closest(".split-compare-bar") &&
      !evt.target.closest("#floating-ann-bar") &&
      !evt.target.closest("#canvas-minimap");

    if (!isMiddlePan && !isSpacePan && !isDirectLeftPan) {
      return;
    }

    if (isMiddlePan || isSpacePan) {
      evt.preventDefault();
    }

    panDragState = {
      startX: evt.clientX,
      startY: evt.clientY,
      scrollLeft: dom.stageScroll.scrollLeft,
      scrollTop: dom.stageScroll.scrollTop,
      moved: isMiddlePan || isSpacePan,
      canDeselectOnClick: isDirectLeftPan && !isSpacePan && !isMiddlePan,
    };

    if (panDragState.moved) {
      dom.stageScroll.classList.add("is-panning-active");
      syncFloatingAnnBar();
    }
  });

  window.addEventListener("pointermove", (evt) => {
    if (!panDragState) return;
    const dx = evt.clientX - panDragState.startX;
    const dy = evt.clientY - panDragState.startY;
    // 左键直拖位移超过 4px 判定为画布平移，避免误吞普通点击取消选中
    if (!panDragState.moved && Math.hypot(dx, dy) >= 4) {
      panDragState.moved = true;
      dom.stageScroll.classList.add("is-panning-active");
      syncFloatingAnnBar();
    }
    if (!panDragState.moved) return;

    dom.stageScroll.scrollLeft = panDragState.scrollLeft - dx;
    dom.stageScroll.scrollTop = panDragState.scrollTop - dy;
  });

  const finishCanvasPan = () => {
    if (!panDragState) return;
    const ps = panDragState;
    panDragState = null;
    dom.stageScroll.classList.remove("is-panning-active");

    // 若位移 < 4px（普通左键单击空白处），执行取消选中批注
    if (!ps.moved && ps.canDeselectOnClick) {
      commitPendingTextHistory();
      commitPendingNudgeHistory();
      closeInlineEditor(true);
      store.selectAnnotation(null);
    } else {
      scheduleStageOverlaySync();
    }
  };

  window.addEventListener("pointerup", finishCanvasPan);
  window.addEventListener("pointercancel", finishCanvasPan);

  // 双击原地内联编辑框事件（实时自适应增高）
  dom.inlineEditorTextarea.addEventListener("input", () => {
    autoResizeInlineTextarea();
  });
  dom.inlineEditorTextarea.addEventListener("keydown", (evt) => {
    if ((evt.ctrlKey || evt.metaKey) && evt.key === "Enter") {
      evt.preventDefault();
      closeInlineEditor(true);
    } else if (evt.key === "Escape") {
      evt.preventDefault();
      closeInlineEditor(false);
    }
  });
  dom.inlineEditorTextarea.addEventListener("blur", () => {
    closeInlineEditor(true);
  });

  // 右侧编辑面板事件绑定
  dom.btnDeselect.addEventListener("click", () => {
    commitPendingTextHistory();
    commitPendingNudgeHistory();
    store.selectAnnotation(null);
  });

  dom.propText.addEventListener("input", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    store.updateAnnotation(selected.id, { text: dom.propText.value }, { recordHistory: false });
    textDirtyBeforeCommit = true;
    if (textCommitTimer) clearTimeout(textCommitTimer);
    textCommitTimer = setTimeout(() => {
      commitPendingTextHistory();
    }, 450);
  });
  dom.propText.addEventListener("blur", () => {
    commitPendingTextHistory();
  });

  dom.propCategoryGroup.addEventListener("click", async (evt) => {
    const btn = evt.target.closest(".cat-option");
    if (!btn) return;
    const selected = store.getSelectedAnnotation();
    if (!selected) return;

    commitPendingTextHistory();
    const nextCategory = btn.dataset.category;
    if (nextCategory === selected.category) return;

    const catMeta = store.state.categories[nextCategory];
    const updated = store.updateAnnotation(
      selected.id,
      { category: nextCategory, color: catMeta.color },
      { recordHistory: true }
    );
    if (updated) {
      await refreshStrokesForAnnotation(updated, false);
    }
  });

  dom.propMarkType.addEventListener("change", async () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    commitPendingTextHistory();

    const nextMark = dom.propMarkType.value;
    const updated = store.updateAnnotation(
      selected.id,
      { mark_type: nextMark },
      { recordHistory: false }
    );
    if (updated) {
      await refreshStrokesForAnnotation(updated, true);
    }
  });

  dom.propFontSize.addEventListener("input", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    const val = Number(dom.propFontSize.value);
    dom.propFontSizeVal.textContent = `${val} px`;
    store.updateAnnotation(selected.id, { font_size: val }, { recordHistory: false });
  });
  dom.propFontSize.addEventListener("change", () => {
    store.commitSnapshot();
    syncToolbarState(store.state);
  });

  dom.propRotation.addEventListener("input", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    const val = Number(dom.propRotation.value);
    dom.propRotationVal.textContent = `${val}°`;
    store.updateAnnotation(selected.id, { rotation: val }, { recordHistory: false });
  });
  dom.propRotation.addEventListener("change", () => {
    store.commitSnapshot();
    syncToolbarState(store.state);
  });

  dom.btnToggleItemVisible.addEventListener("click", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    commitPendingTextHistory();
    store.updateAnnotation(
      selected.id,
      { visible: selected.visible === false },
      { recordHistory: true }
    );
  });

  dom.btnDeleteAnnotation.addEventListener("click", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    commitPendingTextHistory();
    store.deleteAnnotation(selected.id);
    showToast("已删除该条批注（可按 Ctrl+Z 撤销）", "info");
  });

  // V2.4 右侧离线语音朗读单条批注
  dom.btnSpeakAnnotation.addEventListener("click", () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    toggleSpeakText(selected.text, {
      onStateChange: (speaking) => {
        dom.btnSpeakAnnotation.textContent = speaking ? "停止" : "朗读";
        dom.fabSpeak.textContent = speaking ? "停止" : "朗读";
      },
      onUnsupported: (msg) => showToast(msg, "info", 3600),
    });
  });

  // V3.0 右侧三态掌握度打卡与考点标签编辑
  dom.propMasteryGroup.addEventListener("click", (evt) => {
    const btn = evt.target.closest(".mastery-option");
    if (!btn) return;
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    store.updateAnnotationMastery(store.state.activePageIndex, selected.id, btn.dataset.mastery);
  });

  const commitPropTags = () => {
    const selected = store.getSelectedAnnotation();
    if (!selected) return;
    const parsedTags = normalizeTags(dom.propTags.value);
    const prevStr = (selected.tags || []).join(",");
    const nextStr = parsedTags.join(",");
    if (prevStr !== nextStr) {
      store.updateAnnotation(selected.id, { tags: parsedTags }, { recordHistory: true });
    }
    dom.propTags.value = parsedTags.join(", ");
  };
  dom.propTags.addEventListener("blur", commitPropTags);
  dom.propTags.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter") {
      evt.preventDefault();
      commitPropTags();
      dom.propTags.blur();
    }
  });

  // V2.3 四色快捷批注贴纸
  dom.quickStickerBar.addEventListener("click", async (evt) => {
    const chip = evt.target.closest(".sticker-chip");
    if (!chip) return;
    const selected = store.getSelectedAnnotation();
    if (!selected) return;

    commitPendingTextHistory();
    const targetCategory = chip.dataset.category;
    const prefix = chip.dataset.text || "";
    const catMeta = store.state.categories[targetCategory];
    const currentText = String(selected.text || "").trim();
    const isPlaceholder = !currentText || currentText === "这里补充一条我的学习批注…";
    let nextText;
    if (isPlaceholder) {
      nextText = prefix;
    } else if (currentText.includes(prefix.replace(/[：!！]+$/, ""))) {
      nextText = currentText;
    } else {
      nextText = `${prefix}${currentText}`;
    }

    const updated = store.updateAnnotation(
      selected.id,
      {
        category: targetCategory,
        color: catMeta ? catMeta.color : selected.color,
        text: nextText,
      },
      { recordHistory: true }
    );
    dom.propText.value = nextText;
    if (updated) {
      await refreshStrokesForAnnotation(updated, false);
    }
  });

  // V2.3 右侧跨页全局搜索筛选
  dom.inputGlobalSearch.addEventListener("input", () => {
    globalSearchQuery = dom.inputGlobalSearch.value;
    syncInspector(store.state);
  });
  dom.btnClearSearch.addEventListener("click", () => {
    globalSearchQuery = "";
    dom.inputGlobalSearch.value = "";
    syncInspector(store.state);
    dom.inputGlobalSearch.focus();
  });

  // 单条批注追问 AI 事件
  dom.followupChips.addEventListener("click", (evt) => {
    const chip = evt.target.closest(".followup-chip");
    if (!chip || chip.disabled) return;
    const q = chip.dataset.question || chip.textContent;
    handleSendFollowup(q);
  });

  dom.btnSendFollowup.addEventListener("click", () => {
    handleSendFollowup(dom.inputFollowup.value);
  });

  dom.inputFollowup.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter" && !evt.shiftKey) {
      evt.preventDefault();
      handleSendFollowup(dom.inputFollowup.value);
    }
  });

  // 全局高频快捷键与手势（V1.8.0 Esc 对按钮/下拉焦点先 blur 再 100% 触发 5 层优先级关闭栈）
  window.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape") {
      const activeEl = document.activeElement;
      if (activeEl && (activeEl.tagName === "BUTTON" || activeEl.tagName === "SELECT")) {
        activeEl.blur();
      }

      // 第 1 层：内联原地改字
      if (inlineEditingId) {
        evt.preventDefault();
        closeInlineEditor(false);
        return;
      }

      // 若正在普通文本输入框/文本域中打字，Esc 先交由输入框失焦，不越级关弹窗
      if (
        activeEl &&
        (activeEl.tagName === "INPUT" || activeEl.tagName === "TEXTAREA" || activeEl.isContentEditable)
      ) {
        activeEl.blur();
        return;
      }

      // 第 2 层：右键菜单或顶栏下拉菜单
      const hasOpenMenu =
        !dom.contextMenu.classList.contains("hidden") ||
        !dom.menuExport.classList.contains("hidden") ||
        !dom.menuProject.classList.contains("hidden");
      if (hasOpenMenu) {
        evt.preventDefault();
        closeContextMenu();
        closeAllDropdowns();
        return;
      }

      // 第 3 层：模态弹窗（导出预览 / 快捷键速查 / 备份保险箱 / 手机扫码 / 复习中心）
      if (!dom.exportPreviewModal.classList.contains("hidden")) {
        evt.preventDefault();
        closeExportPreviewModal();
        return;
      }
      if (!dom.shortcutsModal.classList.contains("hidden")) {
        evt.preventDefault();
        closeShortcutsModal();
        return;
      }
      if (!dom.backupModal.classList.contains("hidden")) {
        evt.preventDefault();
        closeBackupModal();
        return;
      }
      if (!dom.mobileSyncModal.classList.contains("hidden")) {
        evt.preventDefault();
        closeMobileSyncModal();
        return;
      }
      if (reviewCenter.isOpen()) {
        evt.preventDefault();
        reviewCenter.close();
        return;
      }

      // 第 4 层：退出非 select 画布工具或取消选中/多选批注
      if (store.state.activeTool !== "select") {
        evt.preventDefault();
        store.setActiveTool("select");
        return;
      }
      if (store.state.selectedIds.length > 0 || store.state.selectedId) {
        evt.preventDefault();
        store.selectAnnotation(null);
        return;
      }

      // 第 5 层：退出挖空自测 / 分屏对比 / 全屏专注（每次仅退出最顶层一个）
      if (store.state.clozeMode) {
        evt.preventDefault();
        store.setClozeMode(false);
        return;
      }
      if (isSplitCompareActive) {
        evt.preventDefault();
        setSplitCompareActive(false);
        return;
      }
      if (isFocusMode) {
        evt.preventDefault();
        setFocusMode(false);
        return;
      }
      return;
    }

    if (
      reviewCenter.isOpen() ||
      !dom.backupModal.classList.contains("hidden") ||
      !dom.mobileSyncModal.classList.contains("hidden") ||
      !dom.exportPreviewModal.classList.contains("hidden") ||
      isTypingElement(document.activeElement)
    ) {
      return;
    }

    // V1.4.0 快捷键 ? 开关快捷键速查弹窗
    if (
      (evt.key === "?" || (evt.shiftKey && evt.code === "Slash")) &&
      !evt.ctrlKey &&
      !evt.metaKey &&
      !evt.altKey &&
      !evt.repeat
    ) {
      evt.preventDefault();
      toggleShortcutsModal();
      return;
    }

    if (!dom.shortcutsModal.classList.contains("hidden")) {
      return;
    }

    // V2.4 快捷键 F 切换全屏专注模式
    if (
      evt.key.toLowerCase() === "f" &&
      !evt.ctrlKey &&
      !evt.metaKey &&
      !evt.altKey &&
      !evt.repeat
    ) {
      evt.preventDefault();
      setFocusMode(!isFocusMode);
      return;
    }

    if (evt.code === "Space" && store.state.image) {
      evt.preventDefault();
      if (!isSpaceDown) {
        isSpaceDown = true;
        dom.stageScroll.classList.add("is-panning");
        renderer.setPanning(true);
      }
      return;
    }

    // V1.8.0 轻按 V 键直接切换纯原图 / 批注（无需死按不放）
    if (
      evt.key.toLowerCase() === "v" &&
      !evt.ctrlKey &&
      !evt.metaKey &&
      !evt.altKey &&
      !evt.repeat &&
      store.state.image
    ) {
      evt.preventDefault();
      if (isSplitCompareActive) {
        setSplitCompareActive(false);
      }
      store.toggleCompareOriginal();
      return;
    }

    const mod = evt.ctrlKey || evt.metaKey;
    if (mod && evt.key.toLowerCase() === "z") {
      evt.preventDefault();
      commitPendingNudgeHistory();
      if (evt.shiftKey) {
        const res = store.redo();
        if (res && res.imageChanged) showToast("已重做裁剪/旋转更改", "info", 2200);
      } else {
        const res = store.undo();
        if (res && res.imageChanged) showToast("已撤回裁剪/旋转更改，恢复原图与原批注", "info", 2600);
      }
      return;
    }

    if (mod && evt.key.toLowerCase() === "y") {
      evt.preventDefault();
      commitPendingNudgeHistory();
      const res = store.redo();
      if (res && res.imageChanged) showToast("已重做裁剪/旋转更改", "info", 2200);
      return;
    }

    if (
      (store.state.selectedIds.length > 0 || store.state.selectedId) &&
      (evt.key === "ArrowUp" ||
        evt.key === "ArrowDown" ||
        evt.key === "ArrowLeft" ||
        evt.key === "ArrowRight")
    ) {
      evt.preventDefault();
      const selectedList = store.getSelectedAnnotations();
      if (selectedList.length === 0) return;

      const step = evt.shiftKey ? 0.015 : 0.004;
      let dx = 0;
      let dy = 0;
      if (evt.key === "ArrowLeft") dx = -step;
      if (evt.key === "ArrowRight") dx = step;
      if (evt.key === "ArrowUp") dy = -step;
      if (evt.key === "ArrowDown") dy = step;

      if (selectedList.length >= 2) {
        store.batchUpdateAnnotations(
          selectedList.map((a) => a.id),
          (ann) => {
            const nextBox = {
              ...ann.box,
              x: clamp(ann.box.x + dx, -0.72, 1.75),
              y: clamp(ann.box.y + dy, -0.25, 2.45),
            };
            const nextStrokes = rebuildArrowStrokes(ann.strokes, nextBox, ann.anchor, ann.id);
            return { box: nextBox, strokes: nextStrokes };
          },
          { recordHistory: false }
        );
      } else {
        const selected = selectedList[0];
        const nextBox = {
          ...selected.box,
          x: clamp(selected.box.x + dx, -0.72, 1.75),
          y: clamp(selected.box.y + dy, -0.25, 2.45),
        };
        const nextStrokes = rebuildArrowStrokes(
          selected.strokes,
          nextBox,
          selected.anchor,
          selected.id
        );
        store.updateAnnotation(
          selected.id,
          { box: nextBox, strokes: nextStrokes },
          { recordHistory: false }
        );
      }
      nudgeDirty = true;
      if (nudgeCommitTimer) clearTimeout(nudgeCommitTimer);
      nudgeCommitTimer = setTimeout(commitPendingNudgeHistory, 350);
      return;
    }

    if (
      (evt.key === "Delete" || evt.key === "Backspace") &&
      (store.state.selectedIds.length > 0 || store.state.selectedId)
    ) {
      evt.preventDefault();
      commitPendingNudgeHistory();
      if (store.state.selectedIds.length >= 2) {
        const count = store.batchDeleteAnnotations(store.state.selectedIds);
        if (count > 0) {
          showToast(`已批量删除 ${count} 条批注（可按 Ctrl+Z 一次性撤销）`, "info");
        }
      } else {
        store.deleteAnnotation(store.state.selectedId || store.state.selectedIds[0]);
        showToast("已删除选中批注（可按 Ctrl+Z 撤销）", "info");
      }
      return;
    }
  });

  window.addEventListener("keyup", (evt) => {
    if (evt.code === "Space" && isSpaceDown) {
      exitSpacePanMode();
    }
  });

  window.addEventListener("blur", () => {
    exitSpacePanMode();
  });
}

// ==================== 初始化启动（布局记忆恢复 + 健康检查 + IndexedDB 无感恢复） ====================
async function init() {
  restoreLayoutPrefs();
  document.documentElement.style.setProperty(
    "--font-handwriting",
    getFontFamilyByPreset(store.state.fontPreset)
  );
  bindEvents();
  syncToolbarState(store.state);
  syncNotebookSwitcher(store.state);
  syncPagesSidebar(store.state);
  syncInspector(store.state);

  // 并行执行后端健康检查与 IndexedDB 多本索引迁移（兼容老单本自动无损迁入默认本）
  const [healthResult, notebooksMetaResult] = await Promise.allSettled([
    apiGetHealth(),
    listNotebooksMeta(),
  ]);

  if (healthResult.status === "fulfilled" && healthResult.value) {
    const health = healthResult.value;
    store.setHealthInfo({
      connected: health?.status === "ok",
      mode: health?.mode || "mock",
      configuredMode: health?.configured_mode || "gemini",
      geminiConfigured: Boolean(health?.gemini_configured),
      geminiModel: health?.gemini_model || "gemini-3.5-flash-lite",
      geminiDeepModel: health?.gemini_deep_model || "gemini-3.8-flash",
      openaiConfigured: Boolean(health?.openai_configured),
      openaiModel: health?.openai_model || "gpt-4o-mini",
      categories: health?.categories,
      subjects: health?.subjects,
      styles: health?.styles,
    });
  } else {
    store.setHealthInfo({ connected: false, mode: "mock" });
  }

  let activeNbId = "nb_default";
  if (notebooksMetaResult.status === "fulfilled" && notebooksMetaResult.value) {
    const meta = notebooksMetaResult.value;
    activeNbId = meta.activeNotebookId || "nb_default";
    store.setNotebooksMeta(meta.notebooks, activeNbId);
  }

  try {
    const savedNotebook = await loadNotebookById(activeNbId);
    if (savedNotebook) {
      const restored = store.hydrateNotebook(savedNotebook);
      if (restored) {
        store.setActiveNotebookMeta(activeNbId, { pageCount: savedNotebook.pages.length });
        const activeMeta = store.state.notebooks.find((n) => n.id === activeNbId);
        showToast(
          `已从「${activeMeta?.name || "默认笔记本"}」自动恢复 ${savedNotebook.pages.length} 页笔记`,
          "info",
          3600
        );
      }
    }
  } catch {
    // 无痕或存储异常时静默保持空态
  }
}

init();
