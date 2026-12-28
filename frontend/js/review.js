/**
 * 墨伴 InkMate V2.0 三合一复习中心模块
 *
 * 包含：
 * 1. 红纠错错题本：跨页聚合全部 correction 批注 + 离屏按 anchor 精准裁剪原图错处截图 + 导出 Markdown + 干净打印 PDF；
 * 2. 紫启发自测 & Anki 闪卡：跨页聚合 inspiration + supplement 互动翻卡自测 + 导出标准 UTF-8 TSV Anki 闪卡；
 * 3. 绿鼓励成长墙：跨页统计笔记页数、批注与手绘总数、四色分布条形图与绿鼓励语录墙。
 */

import { CATEGORY_ORDER, DEFAULT_CATEGORIES, clamp } from "./state.js";

// 局部截图缓存（key: `${pageId}:${anchorKey}` -> dataUrl），避免切换 Tab 时反复离屏重绘
const _cropCache = new Map();

const SUBJECT_TAG_LABELS = {
  general: "综合笔记",
  english: "英语",
  math: "数学",
  cs: "计算机",
  humanities: "文科思政",
};

// 当前浏览器离线朗读状态
let _speakingText = "";

/** 停止当前浏览器离线语音朗读 */
export function stopSpeechPlayback() {
  _speakingText = "";
  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    try {
      window.speechSynthesis.cancel();
    } catch {
      // 忽略取消异常
    }
  }
}

/**
 * 离线语音朗读切换器（纯浏览器原生 window.speechSynthesis，零联网零依赖）
 * - 自动识别英文占比 >= 45% 切换 en-US，否则使用 zh-CN；
 * - 再次点击同一内容立即停止朗读；环境不支持时优雅回调提示。
 */
export function toggleSpeakText(rawText, { onStateChange, onUnsupported } = {}) {
  const text = String(rawText || "").trim();
  if (!text) return false;

  if (
    typeof window === "undefined" ||
    !("speechSynthesis" in window) ||
    typeof window.SpeechSynthesisUtterance !== "function"
  ) {
    if (typeof onUnsupported === "function") {
      onUnsupported("当前浏览器不支持离线语音朗读功能");
    }
    return false;
  }

  // 若正在朗读同一段文字，则立即停止
  if (window.speechSynthesis.speaking && _speakingText === text) {
    stopSpeechPlayback();
    if (typeof onStateChange === "function") onStateChange(false);
    return false;
  }

  stopSpeechPlayback();
  const utter = new window.SpeechSynthesisUtterance(text);
  const latinCount = (text.match(/[A-Za-z]/g) || []).length;
  const nonSpaceCount = Math.max(1, text.replace(/\s+/g, "").length);
  utter.lang = latinCount / nonSpaceCount >= 0.45 ? "en-US" : "zh-CN";
  utter.rate = 0.98;
  utter.pitch = 1.0;

  _speakingText = text;
  if (typeof onStateChange === "function") onStateChange(true);

  utter.onend = () => {
    _speakingText = "";
    if (typeof onStateChange === "function") onStateChange(false);
  };
  utter.onerror = () => {
    _speakingText = "";
    if (typeof onStateChange === "function") onStateChange(false);
  };

  try {
    window.speechSynthesis.speak(utter);
    return true;
  } catch {
    _speakingText = "";
    if (typeof onStateChange === "function") onStateChange(false);
    if (typeof onUnsupported === "function") {
      onUnsupported("语音朗读启动失败，请检查系统语音包");
    }
    return false;
  }
}

/**
 * V2.4 整本 Markdown 学习讲义导出（墨伴_整本学习讲义.md）
 * 按页码与红纠错 / 蓝补充 / 绿鼓励 / 紫启发分类整理全部批注与追问问答。
 */
export function buildNotebookMarkdown(pages = [], usageStats = null) {
  const nowStr = new Date().toLocaleString("zh-CN", { hour12: false });
  const review = collectReviewData(pages);
  const lines = [
    "# 墨伴 InkMate · 整本四色笔记学习讲义",
    "",
    `> 导出时间：${nowStr} · 共 **${review.pageCount}** 页 · **${review.totalAnnotations}** 条四色批注（红纠错 ${review.counts.correction} / 蓝补充 ${review.counts.supplement} / 绿鼓励 ${review.counts.encouragement} / 紫启发 ${review.counts.inspiration}）`,
  ];

  if (usageStats && usageStats.calls > 0) {
    const sec = (usageStats.totalElapsedMs / 1000).toFixed(1);
    const estMark = usageStats.hasEstimated ? "（含估算）" : "";
    lines.push(
      `> AI 伴学统计：累计调用 ${usageStats.calls} 次 · 总耗时 ${sec}s · 总计 ${usageStats.totalTokens} tokens${estMark}`
    );
  }
  lines.push("");

  if (pages.length === 0) {
    lines.push("当前笔记本为空，尚未添加笔记页面。");
    return lines.join("\n");
  }

  pages.forEach((page, idx) => {
    const pageNum = idx + 1;
    const filename = page.filename || `第 ${pageNum} 页`;
    const subjectLabel = SUBJECT_TAG_LABELS[page.subject] || "综合笔记";
    const anns = Array.isArray(page.annotations) ? page.annotations : [];

    lines.push(`## 第 ${pageNum} 页：${filename}`);
    lines.push(`- 学科预设：${subjectLabel} · 批注数：${anns.length} 条`);
    lines.push("");

    if (anns.length === 0) {
      lines.push("_本页暂无批注。_");
      lines.push("");
      return;
    }

    for (const cat of CATEGORY_ORDER) {
      const catItems = anns.filter((a) => a.category === cat);
      if (catItems.length === 0) continue;
      const meta = DEFAULT_CATEGORIES[cat];
      lines.push(`### ${meta.label}（${catItems.length}）`);
      catItems.forEach((ann, itemIdx) => {
        const cleanText = String(ann.text || "").replace(/\r?\n/g, " ").trim();
        lines.push(`${itemIdx + 1}. ${cleanText || "（空批注）"}`);
        const followups = Array.isArray(ann.followups) ? ann.followups : [];
        for (const msg of followups) {
          const role = msg.role === "user" ? "追问" : "AI 解答";
          const cleanBody = String(msg.text || "").replace(/\r?\n/g, " ").trim();
          lines.push(`   - **${role}**：${cleanBody}`);
        }
      });
      lines.push("");
    }
  });

  return lines.join("\n");
}

/** 触发整本 Markdown 讲义文件下载 */
export function exportNotebookMarkdownFile(pages, usageStats = null) {
  if (!Array.isArray(pages) || pages.length === 0) {
    throw new Error("当前没有可导出的笔记页面");
  }
  const md = buildNotebookMarkdown(pages, usageStats);
  triggerTextDownload(md, "墨伴_整本学习讲义.md", "text/markdown;charset=utf-8");
  return pages.length;
}

/** HTML 安全转义，防止打印窗口或模板注入 */
function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** 触发纯文本/Markdown 文件下载 */
function triggerTextDownload(content, filename, mimeType = "text/plain;charset=utf-8") {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

/** 加载图片对象供离屏裁剪 */
function loadImageForCrop(src) {
  return new Promise((resolve, reject) => {
    if (!src) {
      reject(new Error("缺少图片源"));
      return;
    }
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("无法加载原图进行局部裁剪"));
    img.src = src;
  });
}

/**
 * 根据批注 anchor（向外扩充约 0.04 边距留出上下文）从对应页原图离屏裁剪局部截图
 */
export async function cropAnchorThumbnail(page, anchor, padding = 0.04) {
  const imgSrc = page?.imageUrl || page?.imageDataUrl;
  if (!imgSrc || !anchor) return "";

  const cacheKey = `${page.id}:${anchor.x.toFixed(3)},${anchor.y.toFixed(3)},${anchor.w.toFixed(3)},${anchor.h.toFixed(3)}`;
  if (_cropCache.has(cacheKey)) {
    return _cropCache.get(cacheKey);
  }

  try {
    const img = await loadImageForCrop(imgSrc);
    const imgW = img.naturalWidth || page.imageWidth || 1000;
    const imgH = img.naturalHeight || page.imageHeight || 1000;

    // 向外扩充上下文边距，并保证最小裁剪视野便于阅读前后文
    const cx = anchor.x + anchor.w / 2;
    const cy = anchor.y + anchor.h / 2;
    const targetW = clamp(Math.max(anchor.w + padding * 2, 0.24), 0.14, 0.96);
    const targetH = clamp(Math.max(anchor.h + padding * 2, 0.11), 0.08, 0.65);

    const nx = clamp(cx - targetW / 2, 0, Math.max(0, 1 - targetW));
    const ny = clamp(cy - targetH / 2, 0, Math.max(0, 1 - targetH));

    const sx = Math.round(nx * imgW);
    const sy = Math.round(ny * imgH);
    const sw = Math.max(24, Math.round(targetW * imgW));
    const sh = Math.max(20, Math.round(targetH * imgH));

    const maxOutW = 680;
    const scale = sw > maxOutW ? maxOutW / sw : 1;
    const outW = Math.max(24, Math.round(sw * scale));
    const outH = Math.max(20, Math.round(sh * scale));

    const canvas = document.createElement("canvas");
    canvas.width = outW;
    canvas.height = outH;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, outW, outH);
    ctx.drawImage(img, sx, sy, sw, sh, 0, 0, outW, outH);

    const dataUrl = canvas.toDataURL("image/jpeg", 0.88);
    if (_cropCache.size > 120) {
      _cropCache.clear();
    }
    _cropCache.set(cacheKey, dataUrl);
    return dataUrl;
  } catch {
    return "";
  }
}

/**
 * 汇总整本笔记的复习数据（错题列表、闪卡列表、四色与成长统计）
 */
export function collectReviewData(pages = []) {
  const mistakes = [];
  const flashcards = [];
  const encouragements = [];
  const counts = {
    correction: 0,
    supplement: 0,
    encouragement: 0,
    inspiration: 0,
  };
  const masteryCounts = {
    new: 0,
    fuzzy: 0,
    mastered: 0,
  };
  let totalAnnotations = 0;
  let totalFreehand = 0;

  pages.forEach((page, idx) => {
    const pageNumber = idx + 1;
    const anns = Array.isArray(page.annotations) ? page.annotations : [];
    const fhs = Array.isArray(page.freehandStrokes) ? page.freehandStrokes : [];
    totalAnnotations += anns.length;
    totalFreehand += fhs.length;

    for (const ann of anns) {
      if (ann.category in counts) {
        counts[ann.category] += 1;
      }
      const mKey = ann.mastery === "mastered" || ann.mastery === "fuzzy" ? ann.mastery : "new";
      masteryCounts[mKey] += 1;

      if (ann.category === "correction") {
        mistakes.push({
          pageIndex: idx,
          pageNumber,
          page,
          filename: page.filename || `第 ${pageNumber} 页`,
          subject: page.subject || "general",
          annotation: ann,
        });
      } else if (ann.category === "inspiration" || ann.category === "supplement") {
        flashcards.push({
          pageIndex: idx,
          pageNumber,
          page,
          filename: page.filename || `第 ${pageNumber} 页`,
          subject: page.subject || "general",
          annotation: ann,
          isInspiration: ann.category === "inspiration",
        });
      } else if (ann.category === "encouragement") {
        encouragements.push({
          pageIndex: idx,
          pageNumber,
          filename: page.filename || `第 ${pageNumber} 页`,
          annotation: ann,
        });
      }
    }
  });

  return {
    pageCount: pages.length,
    totalAnnotations,
    totalFreehand,
    counts,
    masteryCounts,
    mistakes,
    flashcards,
    encouragements,
  };
}

/**
 * 生成结构化错题本 Markdown 文本（墨伴_错题本.md）
 */
export function buildMistakesMarkdown(mistakes) {
  const nowStr = new Date().toLocaleString("zh-CN", { hour12: false });
  const lines = [
    "# 墨伴 InkMate · 红纠错错题本",
    "",
    `> 导出时间：${nowStr} · 共收录 **${mistakes.length}** 条红纠错记录`,
    "",
  ];

  if (mistakes.length === 0) {
    lines.push("当前笔记本暂无红纠错记录。");
    return lines.join("\n");
  }

  mistakes.forEach((item, index) => {
    const { pageNumber, filename, subject, annotation } = item;
    const subjectLabel = SUBJECT_TAG_LABELS[subject] || "综合笔记";
    lines.push(`## 错题 ${index + 1}（第 ${pageNumber} 页 · ${filename}）`);
    lines.push(`- **学科分类**：${subjectLabel}`);
    lines.push(`- **红纠错批注**：${String(annotation.text || "").replace(/\r?\n/g, " ")}`);

    const followups = Array.isArray(annotation.followups) ? annotation.followups : [];
    if (followups.length > 0) {
      lines.push("- **追问与深度解析**：");
      for (const msg of followups) {
        const speaker = msg.role === "user" ? "提问" : "AI 解析";
        const body = String(msg.text || "").replace(/\r?\n/g, " ");
        lines.push(`  - **${speaker}**：${body}`);
      }
    }
    lines.push("");
  });

  return lines.join("\n");
}

/** 转义单个 Anki TSV 字段：严禁残留制表符与原生换行 */
function sanitizeAnkiField(text) {
  return String(text ?? "")
    .replace(/\t+/g, " ")
    .replace(/\r?\n/g, "<br>")
    .trim();
}

/**
 * 生成标准 UTF-8 Tab 分隔的 Anki 闪卡文本（墨伴_Anki闪卡.txt）
 * 格式：正面<TAB>背面<TAB>标签
 */
export function buildAnkiTsv(flashcards) {
  const lines = [
    "#separator:tab",
    "#html:true",
    "#tags column:3",
  ];

  for (const card of flashcards) {
    const { pageNumber, filename, subject, annotation, isInspiration } = card;
    const subjectLabel = SUBJECT_TAG_LABELS[subject] || "综合笔记";
    const followups = Array.isArray(annotation.followups) ? annotation.followups : [];
    const aiAnswers = followups
      .filter((m) => m.role === "assistant" && m.text)
      .map((m) => m.text);

    let front;
    let back;
    if (isInspiration) {
      front = `【紫启发思考 · 第${pageNumber}页】${annotation.text}`;
      back =
        aiAnswers.length > 0
          ? `【笔记出处】${filename}（第${pageNumber}页）<br><br>【追问解析】${aiAnswers.join("<br>")}`
          : `【笔记出处】${filename}（第${pageNumber}页）<br>请回看对应页原笔记并尝试用自己的话复述或举一反三。`;
    } else {
      front = `【蓝补充要点 · 第${pageNumber}页】请回忆「${filename}」第 ${pageNumber} 页的核心补充要点`;
      back =
        aiAnswers.length > 0
          ? `${annotation.text}<br><br>【延伸解析】${aiAnswers.join("<br>")}`
          : annotation.text;
    }

    const tags = `#墨伴InkMate ${subjectLabel} ${isInspiration ? "紫启发" : "蓝补充"}`;
    lines.push(
      `${sanitizeAnkiField(front)}\t${sanitizeAnkiField(back)}\t${sanitizeAnkiField(tags)}`
    );
  }

  return lines.join("\n") + "\n";
}

/**
 * 复习中心 UI 控制器（管理 3 个 Tab、错题截图渲染、翻卡互动、Markdown/Anki/打印导出）
 */
export class ReviewCenterController {
  constructor(domRefs, { onToast, onMasteryChange } = {}) {
    this.dom = domRefs;
    this.onToast = onToast || (() => {});
    this.onMasteryChange = onMasteryChange || (() => {});
    this.activeTab = "mistakes";
    this.onlyUnmastered = false;
    this.rawPages = [];
    this.data = collectReviewData([]);
    this.usageStats = null;
    this.cardIndex = 0;
    this.cardFlipped = false;
    this.mistakeThumbMap = new Map();
    this._renderToken = 0;

    this._bindEvents();
  }

  /** 按当前「仅看未掌握」勾选状态过滤错题列表 */
  _getFilteredMistakes() {
    if (!this.onlyUnmastered) return this.data.mistakes;
    return this.data.mistakes.filter((item) => item.annotation.mastery !== "mastered");
  }

  /** 按当前「仅看未掌握」勾选状态过滤闪卡列表 */
  _getFilteredFlashcards() {
    if (!this.onlyUnmastered) return this.data.flashcards;
    return this.data.flashcards.filter((item) => item.annotation.mastery !== "mastered");
  }

  /** 构建三态掌握度打卡条 DOM */
  _buildMasteryBar(pageIndex, ann, onUpdated) {
    const bar = document.createElement("div");
    bar.className = "review-mastery-bar";
    const options = [
      { key: "new", label: "未掌握" },
      { key: "fuzzy", label: "模糊" },
      { key: "mastered", label: "已掌握 ✓" },
    ];
    const current = ann.mastery === "mastered" || ann.mastery === "fuzzy" ? ann.mastery : "new";
    for (const opt of options) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `mastery-pill is-${opt.key}${current === opt.key ? " is-active" : ""}`;
      btn.textContent = opt.label;
      btn.addEventListener("click", () => {
        ann.mastery = opt.key;
        this.onMasteryChange(pageIndex, ann.id, opt.key);
        this.data = collectReviewData(this.rawPages);
        if (typeof onUpdated === "function") onUpdated();
      });
      bar.appendChild(btn);
    }
    return bar;
  }

  _bindEvents() {
    const d = this.dom;
    d.tabBtnMistakes.addEventListener("click", () => this.switchTab("mistakes"));
    d.tabBtnFlashcards.addEventListener("click", () => this.switchTab("flashcards"));
    d.tabBtnGrowth.addEventListener("click", () => this.switchTab("growth"));

    if (d.chkOnlyUnmastered) {
      d.chkOnlyUnmastered.addEventListener("change", () => {
        this.onlyUnmastered = Boolean(d.chkOnlyUnmastered.checked);
        this.cardIndex = 0;
        this.cardFlipped = false;
        this._renderMistakesTab();
        this._renderCurrentFlashcard();
      });
    }

    d.btnCloseReviewModal.addEventListener("click", () => this.close());
    d.reviewModal.addEventListener("click", (evt) => {
      if (evt.target === d.reviewModal) this.close();
    });

    // 错题本导出 Markdown 与打印 PDF
    d.btnExportMistakesMd.addEventListener("click", () => {
      const mistakes = this._getFilteredMistakes();
      if (mistakes.length === 0) {
        this.onToast("当前没有可导出的红纠错记录", "info");
        return;
      }
      const md = buildMistakesMarkdown(mistakes);
      triggerTextDownload(md, "墨伴_错题本.md", "text/markdown;charset=utf-8");
      this.onToast(`已导出 墨伴_错题本.md（共 ${mistakes.length} 条错题）`, "success");
    });

    d.btnPrintMistakes.addEventListener("click", () => {
      this.printMistakesPdf();
    });

    // 考前自测翻卡与 Anki 导出
    d.btnFlipCard.addEventListener("click", () => {
      if (this._getFilteredFlashcards().length === 0) return;
      this.cardFlipped = !this.cardFlipped;
      this._renderCurrentFlashcard();
    });

    d.btnPrevCard.addEventListener("click", () => {
      const cards = this._getFilteredFlashcards();
      if (cards.length === 0 || this.cardIndex <= 0) return;
      stopSpeechPlayback();
      this.cardIndex -= 1;
      this.cardFlipped = false;
      this._renderCurrentFlashcard();
    });

    d.btnNextCard.addEventListener("click", () => {
      const cards = this._getFilteredFlashcards();
      if (cards.length === 0 || this.cardIndex >= cards.length - 1) {
        return;
      }
      stopSpeechPlayback();
      this.cardIndex += 1;
      this.cardFlipped = false;
      this._renderCurrentFlashcard();
    });

    // V2.4 离线语音朗读当前考前自测卡片
    d.btnSpeakCard.addEventListener("click", () => {
      const cards = this._getFilteredFlashcards();
      if (cards.length === 0) return;
      const card = cards[this.cardIndex];
      if (!card) return;
      const followups = Array.isArray(card.annotation.followups) ? card.annotation.followups : [];
      const extraAns = followups
        .filter((m) => m.role === "assistant" && m.text)
        .map((m) => m.text)
        .join("。");
      const content =
        this.cardFlipped && extraAns ? `${card.annotation.text}。${extraAns}` : card.annotation.text;
      toggleSpeakText(content, {
        onStateChange: (speaking) => {
          d.btnSpeakCard.textContent = speaking ? "停止朗读" : "朗读卡片";
          d.btnSpeakCard.classList.toggle("is-active", speaking);
        },
        onUnsupported: (msg) => this.onToast(msg, "info", 3800),
      });
    });

    d.btnExportAnki.addEventListener("click", () => {
      const cards = this._getFilteredFlashcards();
      if (cards.length === 0) {
        this.onToast("当前没有可导出的紫启发/蓝补充闪卡", "info");
        return;
      }
      const tsv = buildAnkiTsv(cards);
      triggerTextDownload(tsv, "墨伴_Anki闪卡.txt", "text/tab-separated-values;charset=utf-8");
      this.onToast(
        `已导出 墨伴_Anki闪卡.txt（共 ${cards.length} 张卡片，可直接导入 Anki）`,
        "success",
        4200
      );
    });
  }

  isOpen() {
    return !this.dom.reviewModal.classList.contains("hidden");
  }

  open(pages, usageStats = null) {
    this.rawPages = pages || [];
    this.data = collectReviewData(this.rawPages);
    this.usageStats = usageStats;
    this.onlyUnmastered = Boolean(this.dom.chkOnlyUnmastered?.checked);
    this.cardIndex = 0;
    this.cardFlipped = false;
    this.mistakeThumbMap.clear();
    this.dom.reviewModal.classList.remove("hidden");
    this.switchTab(this.activeTab);
    this._renderMistakesTab();
    this._renderCurrentFlashcard();
    this._renderGrowthTab();
  }

  close() {
    stopSpeechPlayback();
    this.dom.btnSpeakCard.textContent = "朗读卡片";
    this.dom.btnSpeakCard.classList.remove("is-active");
    this.dom.reviewModal.classList.add("hidden");
  }

  switchTab(tabName) {
    this.activeTab = tabName;
    const d = this.dom;
    d.tabBtnMistakes.classList.toggle("is-active", tabName === "mistakes");
    d.tabBtnFlashcards.classList.toggle("is-active", tabName === "flashcards");
    d.tabBtnGrowth.classList.toggle("is-active", tabName === "growth");

    d.tabPanelMistakes.classList.toggle("hidden", tabName !== "mistakes");
    d.tabPanelFlashcards.classList.toggle("hidden", tabName !== "flashcards");
    d.tabPanelGrowth.classList.toggle("hidden", tabName !== "growth");
  }

  /** 渲染 Tab 1：红纠错错题本（支持仅看未掌握 + 掌握度实时打卡） */
  async _renderMistakesTab() {
    const token = ++this._renderToken;
    const container = this.dom.mistakesList;
    const mistakes = this._getFilteredMistakes();

    const suffix = this.onlyUnmastered ? "（仅未掌握）" : "";
    this.dom.mistakesSummary.textContent = `共汇集 ${mistakes.length} 条红纠错错题${suffix}`;
    this.dom.btnExportMistakesMd.disabled = mistakes.length === 0;
    this.dom.btnPrintMistakes.disabled = mistakes.length === 0;

    if (mistakes.length === 0) {
      container.innerHTML = `<div class="review-empty">${
        this.onlyUnmastered
          ? "太棒了！当前所有红纠错都已打卡「已掌握」，可以取消勾选查看全部历史错题。"
          : "当前整本笔记还没有红纠错批注。上传笔记并分析后，所有红纠错将自动汇集到这里！"
      }</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    const imgPlaceholders = [];

    mistakes.forEach((item, index) => {
      const card = document.createElement("article");
      card.className = "mistake-card";

      const head = document.createElement("div");
      head.className = "mistake-card-head";
      head.innerHTML = `<span class="mistake-tag">错题 #${index + 1}</span><span class="mistake-page">第 ${item.pageNumber} 页 · ${escapeHtml(item.filename)}</span>`;
      card.appendChild(head);

      const body = document.createElement("div");
      body.className = "mistake-card-body";

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "mistake-thumb-wrap";
      const thumbImg = document.createElement("img");
      thumbImg.className = "mistake-thumb-img";
      thumbImg.alt = `第 ${item.pageNumber} 页错处截图`;
      thumbWrap.appendChild(thumbImg);
      body.appendChild(thumbWrap);
      imgPlaceholders.push({ item, imgEl: thumbImg, wrapEl: thumbWrap });

      const content = document.createElement("div");
      content.className = "mistake-text-col";
      const mainText = document.createElement("p");
      mainText.className = "mistake-main-text";
      mainText.textContent = item.annotation.text || "（未填写纠错内容）";
      content.appendChild(mainText);

      const followups = Array.isArray(item.annotation.followups) ? item.annotation.followups : [];
      if (followups.length > 0) {
        const fuBox = document.createElement("div");
        fuBox.className = "mistake-followups";
        for (const msg of followups) {
          const line = document.createElement("div");
          line.className = `mistake-fu-item ${msg.role === "user" ? "is-q" : "is-a"}`;
          line.textContent = `${msg.role === "user" ? "追问：" : "解析："}${msg.text}`;
          fuBox.appendChild(line);
        }
        content.appendChild(fuBox);
      }

      // V3.0 每道错题底部三态掌握度打卡条
      const masteryBar = this._buildMasteryBar(item.pageIndex, item.annotation, () => {
        this._renderMistakesTab();
        this._renderCurrentFlashcard();
        this._renderGrowthTab();
      });
      content.appendChild(masteryBar);

      body.appendChild(content);
      card.appendChild(body);
      frag.appendChild(card);
    });

    container.replaceChildren(frag);

    for (const entry of imgPlaceholders) {
      const thumbUrl = await cropAnchorThumbnail(entry.item.page, entry.item.annotation.anchor, 0.04);
      if (token !== this._renderToken) return;
      if (thumbUrl) {
        entry.imgEl.src = thumbUrl;
        this.mistakeThumbMap.set(entry.item.annotation.id, thumbUrl);
      } else {
        entry.wrapEl.innerHTML = `<span class="mistake-thumb-fallback">暂无局部截图</span>`;
      }
    }
  }

  /** 新开干净打印窗口输出错题本 PDF */
  async printMistakesPdf() {
    if (this.data.mistakes.length === 0) {
      this.onToast("当前没有可打印的错题", "info");
      return;
    }

    // 确保所有错题截图都已裁剪完成
    const itemsHtml = [];
    for (let i = 0; i < this.data.mistakes.length; i += 1) {
      const item = this.data.mistakes[i];
      let thumbUrl = this.mistakeThumbMap.get(item.annotation.id) || "";
      if (!thumbUrl) {
        thumbUrl = await cropAnchorThumbnail(item.page, item.annotation.anchor, 0.04);
      }
      const followups = Array.isArray(item.annotation.followups) ? item.annotation.followups : [];
      const fuHtml = followups.length
        ? `<div class="fu">${followups
            .map(
              (m) =>
                `<p><strong>${m.role === "user" ? "追问" : "AI 解析"}：</strong>${escapeHtml(m.text)}</p>`
            )
            .join("")}</div>`
        : "";
      const imgHtml = thumbUrl
        ? `<img src="${thumbUrl}" alt="错处截图" />`
        : `<div class="no-img">无原图截图</div>`;

      itemsHtml.push(`
        <section class="card">
          <div class="meta"><strong>错题 #${i + 1}</strong> · 第 ${item.pageNumber} 页（${escapeHtml(item.filename)}）</div>
          <div class="row">
            <div class="left">${imgHtml}</div>
            <div class="right">
              <div class="err-text">${escapeHtml(item.annotation.text)}</div>
              ${fuHtml}
            </div>
          </div>
        </section>
      `);
    }

    const win = window.open("", "_blank", "width=920,height=760");
    if (!win) {
      this.onToast("浏览器拦截了打印窗口，请允许弹窗后重试", "error");
      return;
    }

    win.document.open();
    win.document.write(`<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>墨伴 InkMate · 红纠错错题本</title>
  <style>
    body { font-family: "PingFang SC", "Microsoft YaHei", sans-serif; color: #2D261F; margin: 24px; background: #fff; }
    h1 { font-size: 20px; margin: 0 0 6px; }
    .sub { font-size: 12px; color: #766A5D; margin-bottom: 18px; }
    .card { border: 1px solid #DFD3BF; border-radius: 10px; padding: 14px; margin-bottom: 14px; page-break-inside: avoid; }
    .meta { font-size: 12.5px; color: #685D51; margin-bottom: 10px; }
    .row { display: flex; gap: 14px; align-items: flex-start; }
    .left { width: 260px; flex-shrink: 0; }
    .left img { width: 100%; border-radius: 6px; border: 1px solid #E5DAC8; display: block; }
    .right { flex: 1; }
    .err-text { font-size: 15px; font-weight: 600; color: #C81E24; line-height: 1.6; }
    .fu { margin-top: 10px; padding: 8px 10px; background: #FAF6EF; border-radius: 6px; font-size: 12.5px; line-height: 1.55; }
    .fu p { margin: 4px 0; }
    @media print { body { margin: 10mm; } }
  </style>
</head>
<body>
  <h1>墨伴 InkMate · 红纠错错题本</h1>
  <div class="sub">打印时间：${escapeHtml(new Date().toLocaleString("zh-CN", { hour12: false }))} · 共 ${this.data.mistakes.length} 条错题</div>
  ${itemsHtml.join("")}
</body>
</html>`);
    win.document.close();
    win.focus();
    setTimeout(() => win.print(), 280);
  }

  /** 渲染 Tab 2：紫启发 & 蓝补充互动翻卡（支持仅看未掌握与卡片背面打卡） */
  async _renderCurrentFlashcard() {
    const cards = this._getFilteredFlashcards();
    const d = this.dom;

    d.btnExportAnki.disabled = cards.length === 0;
    d.btnFlipCard.disabled = cards.length === 0;
    d.btnSpeakCard.disabled = cards.length === 0;
    d.btnSpeakCard.textContent = "朗读卡片";
    d.btnSpeakCard.classList.remove("is-active");

    if (cards.length === 0) {
      d.flashcardCounter.textContent = "0 / 0";
      d.btnPrevCard.disabled = true;
      d.btnNextCard.disabled = true;
      d.flashcardFront.innerHTML = `<div class="review-empty">${
        this.onlyUnmastered
          ? "太赞了！当前所有自测卡片均已标记「已掌握」，取消勾选「仅看未掌握」可回顾全部卡片。"
          : "当前笔记本还没有紫启发或蓝补充批注，分析笔记后将自动生成考前自测卡片！"
      }</div>`;
      d.flashcardBack.classList.add("hidden");
      d.flashcardFront.classList.remove("hidden");
      return;
    }

    this.cardIndex = clamp(this.cardIndex, 0, cards.length - 1);
    const card = cards[this.cardIndex];
    d.flashcardCounter.textContent = `${this.cardIndex + 1} / ${cards.length}`;
    d.btnPrevCard.disabled = this.cardIndex <= 0;
    d.btnNextCard.disabled = this.cardIndex >= cards.length - 1;
    d.btnFlipCard.textContent = this.cardFlipped ? "翻回正面" : "翻转看解析";

    const badgeColor = card.isInspiration ? "#6D28D9" : "#1D4ED8";
    const badgeText = card.isInspiration ? "紫启发思考" : "蓝补充核心要点";
    const thumbUrl = await cropAnchorThumbnail(card.page, card.annotation.anchor, 0.045);

    const thumbHtml = thumbUrl
      ? `<img class="flashcard-thumb" src="${thumbUrl}" alt="笔记局部截图" />`
      : "";

    if (card.isInspiration) {
      d.flashcardFront.innerHTML = `
        <div class="flashcard-meta"><span class="flashcard-badge" style="color:${badgeColor};">${badgeText}</span><span>第 ${card.pageNumber} 页 · ${escapeHtml(card.filename)}</span></div>
        ${thumbHtml}
        <div class="flashcard-prompt">${escapeHtml(card.annotation.text)}</div>
        <div class="flashcard-tip">先独立思考 10 秒，再点击「翻转看解析」核对思路</div>
      `;
    } else {
      d.flashcardFront.innerHTML = `
        <div class="flashcard-meta"><span class="flashcard-badge" style="color:${badgeColor};">${badgeText}</span><span>第 ${card.pageNumber} 页 · ${escapeHtml(card.filename)}</span></div>
        ${thumbHtml}
        <div class="flashcard-prompt">请回想这处笔记对应的核心补充要点或延伸用法</div>
        <div class="flashcard-tip">点击「翻转看解析」核对蓝补充内容</div>
      `;
    }

    const followups = Array.isArray(card.annotation.followups) ? card.annotation.followups : [];
    const fuHtml = followups.length
      ? `<div class="flashcard-followups">${followups
          .map(
            (m) =>
              `<div class="flashcard-fu-row"><strong>${m.role === "user" ? "追问" : "AI 解答"}：</strong>${escapeHtml(m.text)}</div>`
          )
          .join("")}</div>`
      : `<div class="flashcard-tip">可在画布选中此条批注继续追问 AI，追问记录会自动同步到这里。</div>`;

    d.flashcardBack.innerHTML = `
      <div class="flashcard-meta"><span class="flashcard-badge" style="color:${badgeColor};">参考答案与上下文</span><span>第 ${card.pageNumber} 页 · ${escapeHtml(card.filename)}</span></div>
      <div class="flashcard-answer">${escapeHtml(card.annotation.text)}</div>
      ${fuHtml}
    `;
    // 卡片背面底部附加三态掌握度打卡条
    const masteryBar = this._buildMasteryBar(card.pageIndex, card.annotation, () => {
      if (this.onlyUnmastered && card.annotation.mastery === "mastered") {
        this.cardFlipped = false;
      }
      this._renderMistakesTab();
      this._renderCurrentFlashcard();
      this._renderGrowthTab();
    });
    d.flashcardBack.appendChild(masteryBar);

    d.flashcardFront.classList.toggle("hidden", this.cardFlipped);
    d.flashcardBack.classList.toggle("hidden", !this.cardFlipped);
  }

  /** 渲染 Tab 3：绿鼓励成长统计墙（含 V3.0 掌握率进度条与 AI 耗时/Token 统计） */
  _renderGrowthTab() {
    const d = this.dom;
    const { pageCount, totalAnnotations, totalFreehand, counts, masteryCounts, encouragements } = this.data;
    const u = this.usageStats || {
      calls: 0,
      totalElapsedMs: 0,
      inputTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      hasEstimated: false,
    };
    const totalSec = (u.totalElapsedMs / 1000).toFixed(1);
    const tokLabel =
      u.totalTokens >= 1000
        ? `${u.hasEstimated ? "~" : ""}${(u.totalTokens / 1000).toFixed(1)}k`
        : `${u.hasEstimated && u.totalTokens > 0 ? "~" : ""}${u.totalTokens}`;

    const denom = Math.max(1, totalAnnotations);
    const masteredPct = Math.round(((masteryCounts?.mastered || 0) / denom) * 100);
    const fuzzyPct = Math.round(((masteryCounts?.fuzzy || 0) / denom) * 100);
    const newPct = Math.max(0, 100 - masteredPct - fuzzyPct);

    if (d.growthMasteryProgress) {
      d.growthMasteryProgress.innerHTML = `
        <div class="mastery-progress-head">
          <span>学习掌握率：<strong>${totalAnnotations > 0 ? masteredPct : 0}%</strong></span>
          <span class="mastery-progress-legend">
            <span class="m-dot is-mastered"></span>已掌握 ${masteryCounts?.mastered || 0}（${totalAnnotations > 0 ? masteredPct : 0}%）
            <span class="m-dot is-fuzzy"></span>模糊 ${masteryCounts?.fuzzy || 0}（${totalAnnotations > 0 ? fuzzyPct : 0}%）
            <span class="m-dot is-new"></span>待巩固 ${masteryCounts?.new || 0}（${totalAnnotations > 0 ? newPct : 0}%）
          </span>
        </div>
        <div class="mastery-progress-track">
          <div class="mastery-seg is-mastered" style="width:${totalAnnotations > 0 ? masteredPct : 0}%;"></div>
          <div class="mastery-seg is-fuzzy" style="width:${totalAnnotations > 0 ? fuzzyPct : 0}%;"></div>
          <div class="mastery-seg is-new" style="width:${totalAnnotations > 0 ? newPct : 0}%;"></div>
        </div>
      `;
    }

    d.growthStatsGrid.innerHTML = `
      <div class="stat-card"><div class="stat-num">${pageCount}</div><div class="stat-label">累计笔记页</div></div>
      <div class="stat-card"><div class="stat-num">${totalAnnotations}</div><div class="stat-label">四色批注总数</div></div>
      <div class="stat-card"><div class="stat-num">${totalFreehand}</div><div class="stat-label">自由手绘笔迹</div></div>
      <div class="stat-card"><div class="stat-num" style="color:#15803D;">${encouragements.length}</div><div class="stat-label">收获绿鼓励</div></div>
      <div class="stat-card"><div class="stat-num">${u.calls}</div><div class="stat-label">AI 调用次数（${totalSec}s）</div></div>
      <div class="stat-card"><div class="stat-num">${tokLabel}</div><div class="stat-label">Token（入 ${u.inputTokens} / 出 ${u.outputTokens}）</div></div>
    `;

    const maxCount = Math.max(1, ...CATEGORY_ORDER.map((c) => counts[c] || 0));
    const barsHtml = CATEGORY_ORDER.map((cat) => {
      const meta = DEFAULT_CATEGORIES[cat];
      const count = counts[cat] || 0;
      const pct = Math.round((count / maxCount) * 100);
      return `
        <div class="dist-row">
          <span class="dist-label" style="color:${meta.color};">${meta.label}</span>
          <div class="dist-track"><div class="dist-bar" style="width:${pct}%;background:${meta.color};"></div></div>
          <span class="dist-val">${count} 条</span>
        </div>
      `;
    }).join("");
    d.growthDistribution.innerHTML = barsHtml;

    if (encouragements.length === 0) {
      d.encouragementWall.innerHTML = `<div class="review-empty">继续认真记笔记吧，每一次上传分析收获的「绿鼓励」都会珍藏在这面成长墙上！</div>`;
      return;
    }

    const frag = document.createDocumentFragment();
    for (const item of encouragements) {
      const quote = document.createElement("div");
      quote.className = "encouragement-card";
      quote.innerHTML = `
        <p class="encouragement-quote">“${escapeHtml(item.annotation.text)}”</p>
        <div class="encouragement-meta">来自第 ${item.pageNumber} 页 · ${escapeHtml(item.filename)}</div>
      `;
      frag.appendChild(quote);
    }
    d.encouragementWall.replaceChildren(frag);
  }
}
