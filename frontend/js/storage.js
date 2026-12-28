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
 * 将当前多页笔记本快照保存到 IndexedDB
 * 返回是否成功写入（降级或配额不足时静默返回 false）
 */
export async function saveNotebookToDB(snapshot) {
  const db = await openNotebookDB();
  if (!db) return false;

  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      const record = {
        id: RECORD_KEY,
        version: "3.0",
        app: "InkMate",
        savedAt: new Date().toISOString(),
        activePageIndex: Number(snapshot?.activePageIndex ?? 0),
        fontPreset: String(snapshot?.fontPreset || "kaiti"),
        showArrows: Boolean(snapshot?.showArrows),
        usageStats: snapshot?.usageStats || null,
        pages: Array.isArray(snapshot?.pages) ? snapshot.pages : [],
      };
      store.put(record);
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = () => {
        db.close();
        resolve(false);
      };
      tx.onabort = () => {
        db.close();
        resolve(false);
      };
    } catch {
      try {
        db.close();
      } catch {
        // 忽略关闭异常
      }
      resolve(false);
    }
  });
}

/**
 * 从 IndexedDB 恢复上次保存的多页笔记本
 */
export async function loadNotebookFromDB() {
  const db = await openNotebookDB();
  if (!db) return null;

  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const store = tx.objectStore(STORE_NAME);
      const req = store.get(RECORD_KEY);
      req.onsuccess = () => {
        const data = req.result || null;
        db.close();
        if (!data || !Array.isArray(data.pages) || data.pages.length === 0) {
          resolve(null);
          return;
        }
        resolve(data);
      };
      req.onerror = () => {
        db.close();
        resolve(null);
      };
    } catch {
      try {
        db.close();
      } catch {
        // 忽略关闭异常
      }
      resolve(null);
    }
  });
}

/**
 * 清空 IndexedDB 中缓存的当前笔记本记录
 */
export async function clearNotebookDB() {
  const db = await openNotebookDB();
  if (!db) return false;

  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(RECORD_KEY);
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = () => {
        db.close();
        resolve(false);
      };
    } catch {
      try {
        db.close();
      } catch {
        // 忽略关闭异常
      }
      resolve(false);
    }
  });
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
    usageStats: parsed.usageStats && typeof parsed.usageStats === "object" ? parsed.usageStats : null,
    pages: validPages,
  };
}
