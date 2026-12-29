/**
 * 墨伴 InkMate V2.0 本地持久化（IndexedDB）与 .inkmate.json 工程文件读写模块
 *
 * 职责：
 * 1. 封装轻量异步 IndexedDB（库名 inkmate_v2_db，表名 notebooks，key "current_notebook"），
 *    在无痕模式或禁用 IndexedDB 环境下自动优雅降级，绝不抛未捕获异常；
 * 2. 提供离屏图片安全压缩（长边 <= 2000px JPEG 0.88），避免高分手机实拍图撑爆本地存储；
 * 3. 提供 .inkmate.json 工程文件的导出打包与导入校验解析。
 */

const DB_NAME = "inkmate_v2_db";
const DB_VERSION = 1;
const STORE_NAME = "notebooks";
const RECORD_KEY = "current_notebook";
const INDEX_KEY = "notebooks_index";
const DEFAULT_NOTEBOOK_ID = "nb_default";
const DEFAULT_NOTEBOOK_NAME = "默认笔记本";

function notebookDataKey(notebookId) {
  return `notebook_${String(notebookId || DEFAULT_NOTEBOOK_ID)}`;
}

function createDefaultIndex(pageCount = 0) {
  return {
    activeNotebookId: DEFAULT_NOTEBOOK_ID,
    notebooks: [
      {
        id: DEFAULT_NOTEBOOK_ID,
        name: DEFAULT_NOTEBOOK_NAME,
        updatedAt: Date.now(),
        pageCount: Math.max(0, Number(pageCount) || 0),
      },
    ],
  };
}

function idbGet(db, key) {
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const req = tx.objectStore(STORE_NAME).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

function idbPut(db, record) {
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(record);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
      tx.onabort = () => resolve(false);
    } catch {
      resolve(false);
    }
  });
}

function idbDelete(db, key) {
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(key);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
      tx.onabort = () => resolve(false);
    } catch {
      resolve(false);
    }
  });
}

function normalizeNotebooksIndex(raw) {
  const list = Array.isArray(raw?.notebooks)
    ? raw.notebooks
        .filter((item) => item && typeof item.id === "string" && item.id.trim())
        .map((item) => ({
          id: item.id.trim(),
          name: String(item.name || "未命名笔记本").trim().slice(0, 24) || "未命名笔记本",
          updatedAt: Number(item.updatedAt) || Date.now(),
          pageCount: Math.max(0, Number(item.pageCount) || 0),
        }))
    : [];
  if (list.length === 0) {
    return createDefaultIndex(0);
  }
  const activeId = list.some((n) => n.id === raw?.activeNotebookId)
    ? raw.activeNotebookId
    : list[0].id;
  return { notebooks: list, activeNotebookId: activeId };
}

/**
 * 首次加载时检测旧键 "current_notebook" 并 100% 无损迁移为首个「默认笔记本」("nb_default")
 */
async function ensureNotebooksIndex(db) {
  const existing = await idbGet(db, INDEX_KEY);
  if (existing && Array.isArray(existing.notebooks) && existing.notebooks.length > 0) {
    return normalizeNotebooksIndex(existing);
  }

  const legacy = await idbGet(db, RECORD_KEY);
  const legacyPages = Array.isArray(legacy?.pages) ? legacy.pages : [];
  const migratedIndex = createDefaultIndex(legacyPages.length);

  if (legacy && legacyPages.length > 0) {
    await idbPut(db, {
      ...legacy,
      id: notebookDataKey(DEFAULT_NOTEBOOK_ID),
      notebookId: DEFAULT_NOTEBOOK_ID,
      name: DEFAULT_NOTEBOOK_NAME,
    });
  }

  await idbPut(db, {
    id: INDEX_KEY,
    activeNotebookId: migratedIndex.activeNotebookId,
    notebooks: migratedIndex.notebooks,
    updatedAt: Date.now(),
  });
  return migratedIndex;
}

/** 打开或初始化 IndexedDB 连接（不可用时返回 null） */
function openNotebookDB() {
  return new Promise((resolve) => {
    if (typeof indexedDB === "undefined") {
      resolve(null);
      return;
    }
    try {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME, { keyPath: "id" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

/**
 * V1.6.0 读取多笔记本索引列表（自动兼容并无损迁移旧键 "current_notebook"）
 */
export async function listNotebooksMeta() {
  const db = await openNotebookDB();
  if (!db) return createDefaultIndex(0);
  try {
    return await ensureNotebooksIndex(db);
  } catch {
    return createDefaultIndex(0);
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * V1.6.0 持久化多笔记本索引与当前激活本 ID（用于新建/重命名/切换）
 */
export async function saveNotebooksIndex(notebooks, activeNotebookId) {
  const db = await openNotebookDB();
  if (!db) return false;
  try {
    const normalized = normalizeNotebooksIndex({ notebooks, activeNotebookId });
    return await idbPut(db, {
      id: INDEX_KEY,
      activeNotebookId: normalized.activeNotebookId,
      notebooks: normalized.notebooks,
      updatedAt: Date.now(),
    });
  } catch {
    return false;
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * V1.6.0 按笔记本 ID 读取该本完整页面快照（对默认本兜底兼容旧键 "current_notebook"）
 */
export async function loadNotebookById(notebookId = DEFAULT_NOTEBOOK_ID) {
  const db = await openNotebookDB();
  if (!db) return null;
  try {
    await ensureNotebooksIndex(db);
    const id = String(notebookId || DEFAULT_NOTEBOOK_ID);
    let data = await idbGet(db, notebookDataKey(id));
    if (!data && id === DEFAULT_NOTEBOOK_ID) {
      data = await idbGet(db, RECORD_KEY);
    }
    if (!data || !Array.isArray(data.pages) || data.pages.length === 0) {
      return null;
    }
    return data;
  } catch {
    return null;
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * V1.6.0 按笔记本 ID 保存完整快照，并同步更新 notebooks_index 页数与时间
 */
export async function saveNotebookById(notebookId = DEFAULT_NOTEBOOK_ID, snapshot = null, { name } = {}) {
  const db = await openNotebookDB();
  if (!db) return false;
  try {
    const id = String(notebookId || DEFAULT_NOTEBOOK_ID);
    const indexObj = await ensureNotebooksIndex(db);
    const pages = Array.isArray(snapshot?.pages) ? snapshot.pages : [];

    const record = {
      id: notebookDataKey(id),
      notebookId: id,
      version: "3.0",
      app: "InkMate",
      savedAt: new Date().toISOString(),
      activePageIndex: Number(snapshot?.activePageIndex ?? 0),
      fontPreset: String(snapshot?.fontPreset || "kaiti"),
      showArrows: Boolean(snapshot?.showArrows),
      arrowMode:
        snapshot?.arrowMode === "all" || snapshot?.arrowMode === "none"
          ? snapshot.arrowMode
          : snapshot?.showArrows
            ? "all"
            : "selected",
      usageStats: snapshot?.usageStats || null,
      pages,
    };
    const ok = await idbPut(db, record);

    const now = Date.now();
    const list = [...indexObj.notebooks];
    const hitIdx = list.findIndex((n) => n.id === id);
    if (hitIdx >= 0) {
      list[hitIdx] = {
        ...list[hitIdx],
        name: name ? String(name).trim().slice(0, 24) || list[hitIdx].name : list[hitIdx].name,
        updatedAt: now,
        pageCount: pages.length,
      };
    } else {
      list.push({
        id,
        name: String(name || "新笔记本").trim().slice(0, 24) || "新笔记本",
        updatedAt: now,
        pageCount: pages.length,
      });
    }
    await idbPut(db, {
      id: INDEX_KEY,
      activeNotebookId: id,
      notebooks: list,
      updatedAt: now,
    });
    return ok;
  } catch {
    return false;
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * V1.6.0 按笔记本 ID 删除数据记录并从索引移除（保证至少保留 1 本）
 */
export async function deleteNotebookById(notebookId) {
  const db = await openNotebookDB();
  if (!db) return createDefaultIndex(0);
  try {
    const id = String(notebookId || "");
    const indexObj = await ensureNotebooksIndex(db);
    if (indexObj.notebooks.length <= 1) {
      return indexObj;
    }
    await idbDelete(db, notebookDataKey(id));
    if (id === DEFAULT_NOTEBOOK_ID) {
      await idbDelete(db, RECORD_KEY);
    }
    const nextList = indexObj.notebooks.filter((n) => n.id !== id);
    const nextActiveId =
      indexObj.activeNotebookId === id ? nextList[0].id : indexObj.activeNotebookId;
    const nextIndex = normalizeNotebooksIndex({
      notebooks: nextList,
      activeNotebookId: nextActiveId,
    });
    await idbPut(db, {
      id: INDEX_KEY,
      activeNotebookId: nextIndex.activeNotebookId,
      notebooks: nextIndex.notebooks,
      updatedAt: Date.now(),
    });
    return nextIndex;
  } catch {
    return createDefaultIndex(0);
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * 将当前多页笔记本快照保存到 IndexedDB（兼容旧单本接口，自动映射到当前默认本）
 */
export async function saveNotebookToDB(snapshot, notebookId = DEFAULT_NOTEBOOK_ID) {
  return saveNotebookById(notebookId, snapshot);
}

/**
 * 从 IndexedDB 恢复上次保存的多页笔记本（兼容旧单本接口，自动加载当前激活本）
 */
export async function loadNotebookFromDB() {
  const meta = await listNotebooksMeta();
  return loadNotebookById(meta.activeNotebookId);
}

/**
 * 清空 IndexedDB 中指定笔记本（默认当前激活本）的页面内容
 */
export async function clearNotebookDB(notebookId = null) {
  const db = await openNotebookDB();
  if (!db) return false;
  try {
    const indexObj = await ensureNotebooksIndex(db);
    const targetId = String(notebookId || indexObj.activeNotebookId || DEFAULT_NOTEBOOK_ID);
    await idbDelete(db, notebookDataKey(targetId));
    if (targetId === DEFAULT_NOTEBOOK_ID) {
      await idbDelete(db, RECORD_KEY);
    }
    const nextList = indexObj.notebooks.map((n) =>
      n.id === targetId ? { ...n, pageCount: 0, updatedAt: Date.now() } : n
    );
    await idbPut(db, {
      id: INDEX_KEY,
      activeNotebookId: indexObj.activeNotebookId,
      notebooks: nextList,
      updatedAt: Date.now(),
    });
    return true;
  } catch {
    return false;
  } finally {
    try {
      db.close();
    } catch {
      // 忽略关闭异常
    }
  }
}

/**
 * 将图片 URL/ObjectURL 离线压缩为长边 <= 2000px 的 JPEG 0.88 DataURL
 * 用于 IndexedDB 持久化与 .inkmate.json 工程导出，兼顾清晰度与体积
 */
export function compressImageUrlToDataUrl(imageUrl, { maxSide = 2000, quality = 0.88 } = {}) {
  return new Promise((resolve, reject) => {
    if (!imageUrl) {
      reject(new Error("缺少图片地址"));
      return;
    }
    const img = new Image();
    img.onload = () => {
      try {
        const srcW = img.naturalWidth || img.width || 1000;
        const srcH = img.naturalHeight || img.height || 1000;
        const longEdge = Math.max(srcW, srcH);
        const ratio = longEdge > maxSide ? maxSide / longEdge : 1;
        const dstW = Math.max(1, Math.round(srcW * ratio));
        const dstH = Math.max(1, Math.round(srcH * ratio));

        const canvas = document.createElement("canvas");
        canvas.width = dstW;
        canvas.height = dstH;
        const ctx = canvas.getContext("2d");
        // 先铺白底避免透明 PNG 转 JPEG 出现黑底
        ctx.fillStyle = "#FFFFFF";
        ctx.fillRect(0, 0, dstW, dstH);
        ctx.drawImage(img, 0, 0, dstW, dstH);

        const dataUrl = canvas.toDataURL("image/jpeg", quality);
        resolve({ dataUrl, width: srcW, height: srcH });
      } catch (err) {
        reject(err);
      }
    };
    img.onerror = () => reject(new Error("压缩图片失败：无法解码原图"));
    img.src = imageUrl;
  });
}

/**
 * 导出标准 .inkmate.json 工程文件（墨伴_笔记工程.inkmate.json）
 */
export function exportProjectFile(snapshot) {
  if (!snapshot || !Array.isArray(snapshot.pages) || snapshot.pages.length === 0) {
    throw new Error("当前没有可保存的笔记页面");
  }

  const payload = {
    version: "3.0",
    app: "InkMate",
    exportedAt: new Date().toISOString(),
    activePageIndex: Number(snapshot.activePageIndex ?? 0),
    fontPreset: String(snapshot.fontPreset || "kaiti"),
    showArrows: Boolean(snapshot.showArrows),
    arrowMode:
      snapshot.arrowMode === "all" || snapshot.arrowMode === "none"
        ? snapshot.arrowMode
        : snapshot.showArrows
          ? "all"
          : "selected",
    usageStats: snapshot.usageStats || null,
    pages: snapshot.pages,
  };

  const jsonText = JSON.stringify(payload, null, 2);
  const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "墨伴_笔记工程.inkmate.json";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
  return payload.pages.length;
}

/**
 * 读取并校验导入的 .inkmate.json 工程文件
 */
export async function parseProjectFile(file) {
  if (!file) {
    throw new Error("未选择工程文件");
  }

  let rawText;
  try {
    rawText = await file.text();
  } catch {
    throw new Error("无法读取所选工程文件");
  }

  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    throw new Error("工程文件格式无效（不是合法的 JSON 文件）");
  }

  if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.pages)) {
    throw new Error("工程文件缺少有效的 pages 页面数组");
  }

  const validPages = [];
  for (let i = 0; i < parsed.pages.length; i += 1) {
    const p = parsed.pages[i];
    if (!p || typeof p !== "object") continue;
    const imgSrc = String(p.imageDataUrl || p.imageUrl || "").trim();
    if (!imgSrc || (!imgSrc.startsWith("data:image/") && !imgSrc.startsWith("blob:"))) {
      continue;
    }

    validPages.push({
      id: String(p.id || `page_import_${Date.now()}_${i}`),
      filename: String(p.filename || `第${i + 1}页.jpg`),
      pageSummary: String(p.pageSummary || p.page_summary || "").replace(/\s+/g, " ").trim().slice(0, 18),
      imageDataUrl: imgSrc.startsWith("data:image/") ? imgSrc : "",
      imageUrl: imgSrc,
      imageId: String(p.imageId || ""),
      imageWidth: Math.max(100, Number(p.imageWidth) || 1200),
      imageHeight: Math.max(100, Number(p.imageHeight) || 1600),
      gridRows: Number(p.gridRows) || 64,
      gridCols: Number(p.gridCols) || 48,
      annotations: Array.isArray(p.annotations) ? p.annotations : [],
      freehandStrokes: Array.isArray(p.freehandStrokes) ? p.freehandStrokes : [],
      layerVisibility:
        p.layerVisibility && typeof p.layerVisibility === "object"
          ? {
              correction: p.layerVisibility.correction !== false,
              supplement: p.layerVisibility.supplement !== false,
              encouragement: p.layerVisibility.encouragement !== false,
              inspiration: p.layerVisibility.inspiration !== false,
            }
          : {
              correction: true,
              supplement: true,
              encouragement: true,
              inspiration: true,
            },
      subject: String(p.subject || "general"),
      style: String(p.style || "gentle"),
      customHint: String(p.customHint || "").slice(0, 120),
      lastRunMode: String(p.lastRunMode || "mock"),
      lastRunModel: String(p.lastRunModel || ""),
      createdAt: Number(p.createdAt) || Date.now(),
    });
  }

  if (validPages.length === 0) {
    throw new Error("工程文件中未包含任何有效笔记页面数据");
  }

  const activeIdx = Math.max(
    0,
    Math.min(Number(parsed.activePageIndex) || 0, validPages.length - 1)
  );

  return {
    version: String(parsed.version || "2.0"),
    app: String(parsed.app || "InkMate"),
    activePageIndex: activeIdx,
    fontPreset: String(parsed.fontPreset || "kaiti"),
    showArrows: Boolean(parsed.showArrows),
    arrowMode:
      parsed.arrowMode === "all" || parsed.arrowMode === "none"
        ? parsed.arrowMode
        : parsed.showArrows
          ? "all"
          : "selected",
    usageStats: parsed.usageStats && typeof parsed.usageStats === "object" ? parsed.usageStats : null,
    pages: validPages,
  };
}
