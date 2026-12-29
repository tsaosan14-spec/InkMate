/**
 * 墨伴 InkMate V2.0 高清离屏单页 PNG / 透明层剪贴板复制 / 整本多页 PDF 导出模块
 *
 * 复用 renderer.js 的真钢笔可变宽笔锋多边形、荧光笔平滑曲线、英文整词不腰斩与防单字孤行排版算法，
 * 支持：
 * 1. 单页合成图 PNG -> 墨伴_批注合成.png
 * 2. 单页透明纯批注层 PNG -> 墨伴_纯批注层.png
 * 3. 一键复制透明层 PNG 到系统剪贴板
 * 4. 脱离 DOM 离屏合成任意笔记页（renderPageToDataUrl）并调用 POST /api/export/pdf 导出 墨伴_整本批注.pdf
 */

import {
  getFontFamilyByPreset,
  isAnnotationOutsideImage,
  resolveHighlighterStyle,
  resolveMarkStrokeColor,
} from "./state.js";
import {
  TEXT_SOFT_HALO_COLOR,
  drawCalligraphyStroke,
  drawSmoothPointsOnCanvas,
  getRenderScale,
  getStrokeWidthPx,
  layoutWrappedText,
  normalizedToPixelPoints,
} from "./renderer.js";

/** 离线加载任意 URL / DataURL 为 HTMLImageElement */
function loadImageElement(src) {
  return new Promise((resolve, reject) => {
    if (!src) {
      reject(new Error("缺少页面原图地址"));
      return;
    }
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("无法加载页面原图，请确认图片完整"));
    img.src = src;
  });
}

/** V1.8.1 导出引导线判定：仅在 arrowMode === "all" 或显式 showArrows === true 时绘制，默认 "selected"/"none" 导出纯净无满屏杂线 */
function shouldDrawArrowOnExport(_ann, { showArrows = false, arrowMode = null } = {}) {
  if (arrowMode === "all") return true;
  if (arrowMode === "none" || arrowMode === "selected") return false;
  return Boolean(showArrows);
}

/**
 * V1.8.0 计算包含图外画布批注在内的完整离屏导出像素包围盒
 * 当存在超出原图 [0, imgW] × [0, imgH] 的批注时，自动在外侧无缝扩展暖纸边栏绝不裁切
 */
function computeExpandedExportBounds(
  pageLike,
  imgW,
  imgH,
  { fontPreset = "kaiti", compareOriginal = false } = {}
) {
  let minX = 0;
  let minY = 0;
  let maxX = imgW;
  let maxY = imgH;

  if (!compareOriginal) {
    const scale = getRenderScale(imgW, imgH);
    const fontFamily = getFontFamilyByPreset(fontPreset);
    const layerVis = pageLike.visibleLayers || pageLike.layerVisibility || {};
    const annotations = Array.isArray(pageLike.annotations) ? pageLike.annotations : [];
    const pad = Math.round(28 * scale);

    for (const ann of annotations) {
      if (ann.visible === false || layerVis[ann.category] === false) continue;
      const layout = layoutWrappedText(ann, imgW, imgH, fontFamily);
      minX = Math.min(minX, layout.boxX - pad);
      minY = Math.min(minY, layout.boxY - pad);
      maxX = Math.max(maxX, layout.boxX + layout.boxW + pad);
      maxY = Math.max(maxY, layout.boxY + layout.boxH + pad);
    }
  }

  const offsetX = Math.max(0, Math.round(-minX));
  const offsetY = Math.max(0, Math.round(-minY));
  const canvasW = Math.max(imgW, Math.round(maxX + offsetX));
  const canvasH = Math.max(imgH, Math.round(maxY + offsetY));
  const hasOutside = offsetX > 0 || offsetY > 0 || canvasW > imgW || canvasH > imgH;

  return { canvasW, canvasH, offsetX, offsetY, hasOutside };
}

/**
 * 在离屏 Canvas 2D 上下文中绘制指定页（或当前 state）的全部可见自由手绘笔迹与四色批注
 */
function drawPageAnnotationsOnCanvas(
  ctx,
  pageLike,
  width,
  height,
  {
    fontPreset = "kaiti",
    transparentBg = false,
    compareOriginal = false,
    showArrows = false,
    arrowMode = null,
  } = {}
) {
  if (compareOriginal) {
    return 0;
  }

  const scale = getRenderScale(width, height);
  const fontFamily = getFontFamilyByPreset(fontPreset);
  const isDarkBg = Boolean(pageLike?.isDarkBg || pageLike?.image?.isDarkBg);
  const layerVis = pageLike.visibleLayers || pageLike.layerVisibility || {};
  const annotations = Array.isArray(pageLike.annotations) ? pageLike.annotations : [];
  const freehandList = Array.isArray(pageLike.freehandStrokes) ? pageLike.freehandStrokes : [];

  let drawnCount = 0;

  // 1. 先绘制可见图层的自由手绘笔迹（V1.9.0 暗底自动切 screen 霓虹荧光笔 + 发光，白纸用 multiply 荧光笔）
  for (const fh of freehandList) {
    if (layerVis[fh.category] === false) continue;
    if (!Array.isArray(fh.points) || fh.points.length < 2) continue;

    if (fh.tool === "highlighter") {
      const hl = resolveHighlighterStyle(fh.color, fh.category, isDarkBg, fh.colorKey);
      ctx.save();
      if (!transparentBg) {
        ctx.globalCompositeOperation = hl.blendMode;
      }
      ctx.strokeStyle = hl.color;
      ctx.lineWidth = Math.max(12, (fh.width || 24) * scale);
      ctx.globalAlpha = hl.opacity;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      if (hl.glow) {
        ctx.shadowColor = hl.color;
        ctx.shadowBlur = Math.max(5, 8 * scale);
      }
      drawSmoothPointsOnCanvas(ctx, fh.points, width, height);
      ctx.restore();
    } else {
      const penColor = resolveMarkStrokeColor(fh.color, fh.category, isDarkBg, fh.colorKey);
      const pixelPts = normalizedToPixelPoints(fh.points, width, height);
      drawCalligraphyStroke(
        ctx,
        pixelPts,
        getStrokeWidthPx(fh, scale),
        penColor,
        fh.opacity ?? 0.94
      );
    }
    drawnCount += 1;
  }

  // 2. 再绘制可见的四色结构化批注（暗底原图上的红圈/下划线自动提亮，图外文字保持深墨水色）
  const visibleItems = annotations.filter(
    (ann) => ann.visible !== false && layerVis[ann.category] !== false
  );

  for (const ann of visibleItems) {
    const drawArrowForAnn = shouldDrawArrowOnExport(ann, { showArrows, arrowMode });
    const markColor = resolveMarkStrokeColor(ann.color, ann.category, isDarkBg);
    if (Array.isArray(ann.strokes)) {
      for (const stroke of ann.strokes) {
        if (!Array.isArray(stroke.points) || stroke.points.length < 2) continue;
        if (!drawArrowForAnn && String(stroke.kind || "").startsWith("arrow")) {
          continue;
        }
        const basePxWidth = getStrokeWidthPx(stroke, scale);
        const opacity = stroke.opacity ?? 0.92;

        if (stroke.taper !== false) {
          const pixelPts = normalizedToPixelPoints(stroke.points, width, height);
          drawCalligraphyStroke(ctx, pixelPts, basePxWidth, markColor, opacity);
        } else {
          ctx.save();
          ctx.strokeStyle = markColor;
          ctx.lineWidth = basePxWidth;
          ctx.globalAlpha = opacity;
          ctx.lineCap = "round";
          ctx.lineJoin = "round";
          drawSmoothPointsOnCanvas(ctx, stroke.points, width, height);
          ctx.restore();
        }
      }
    }

    // 彻底无大底框：以深墨水实心手写字 + 极克制暖白纸面柔光直接写在纸上
    const layout = layoutWrappedText(ann, width, height, fontFamily);
    ctx.save();
    ctx.translate(layout.cx, layout.cy);
    ctx.rotate(((ann.rotation || 0) * Math.PI) / 180);
    ctx.translate(-layout.cx, -layout.cy);

    ctx.font = `600 ${layout.fontSize}px ${layout.fontFamily}`;
    ctx.textBaseline = "alphabetic";
    ctx.textAlign = "left";
    ctx.fillStyle = ann.color;
    ctx.shadowColor = TEXT_SOFT_HALO_COLOR;
    ctx.shadowBlur = Math.max(2, 3 * scale);
    ctx.shadowOffsetX = 0;
    ctx.shadowOffsetY = 0;

    const textX = layout.boxX + layout.padX;
    const baseTextY = layout.boxY + layout.padY + layout.fontSize * 0.86;

    layout.lines.forEach((line, index) => {
      const y = baseTextY + index * layout.lineHeight;
      ctx.fillText(line, textX, y);
    });

    ctx.restore();
    drawnCount += 1;
  }

  return drawnCount;
}

/** 将 Canvas 转为指定格式的 Blob（支持 image/png 与 image/jpeg） */
function canvasToBlob(canvas, mimeType = "image/png", quality = 1.0) {
  return new Promise((resolve, reject) => {
    if (typeof canvas.toBlob === "function") {
      canvas.toBlob(
        (blob) => {
          if (!blob) {
            reject(new Error("生成导出图片数据失败"));
            return;
          }
          resolve(blob);
        },
        mimeType,
        quality
      );
      return;
    }
    try {
      const dataUrl = canvas.toDataURL(mimeType, quality);
      const binary = atob(dataUrl.split(",")[1]);
      const arr = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i += 1) {
        arr[i] = binary.charCodeAt(i);
      }
      resolve(new Blob([arr], { type: mimeType }));
    } catch (err) {
      reject(err);
    }
  });
}

/** 将 Canvas 转为 PNG Blob */
function canvasToPngBlob(canvas) {
  return canvasToBlob(canvas, "image/png", 1.0);
}

/** 触发任意 Blob 下载 */
export function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

/** 创建仅含当前可见批注的透明离屏 Canvas（支持图外自动扩边） */
function buildOverlayCanvas(state, imgElement) {
  const imgW = imgElement?.naturalWidth || state.image.width;
  const imgH = imgElement?.naturalHeight || state.image.height;
  const bounds = computeExpandedExportBounds(state, imgW, imgH, {
    fontPreset: state.fontPreset,
    compareOriginal: state.compareOriginal,
  });

  const canvas = document.createElement("canvas");
  canvas.width = bounds.canvasW;
  canvas.height = bounds.canvasH;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, bounds.canvasW, bounds.canvasH);
  ctx.save();
  ctx.translate(bounds.offsetX, bounds.offsetY);
  const drawnCount = drawPageAnnotationsOnCanvas(ctx, state, imgW, imgH, {
    fontPreset: state.fontPreset,
    transparentBg: true,
    compareOriginal: state.compareOriginal,
    showArrows: Boolean(state.showArrows),
    arrowMode: state.arrowMode || "selected",
  });
  ctx.restore();

  return { canvas, width: bounds.canvasW, height: bounds.canvasH, drawnCount };
}

/**
 * V1.6.0 / V1.8.0 通用离屏单页渲染为 Blob（支持图外自动扩展暖纸批注边栏、高清 PNG 与轻量 1600px JPEG）
 */
export async function renderPageToBlob(
  page,
  {
    includeBase = true,
    format = "png",
    maxSide = 0,
    quality = 0.88,
    fontPreset = "kaiti",
    showArrows = false,
    arrowMode = null,
    compareOriginal = false,
  } = {}
) {
  if (!page) {
    throw new Error("请先上传笔记图片");
  }

  const imgSrc = page.imageUrl || page.imageDataUrl || page.image?.objectUrl || "";
  let img = null;
  let natW = page.imageWidth || page.image?.width || 1200;
  let natH = page.imageHeight || page.image?.height || 1600;

  if (includeBase || imgSrc) {
    img = await loadImageElement(imgSrc);
    natW = img.naturalWidth || natW;
    natH = img.naturalHeight || natH;
  }

  const isJpeg = format === "jpeg" || format === "jpg";
  const mimeType = isJpeg ? "image/jpeg" : "image/png";
  const effectiveMaxSide = Number(maxSide) > 0 ? Number(maxSide) : 0;

  // 先按原始比例计算含图外批注的完整包围盒，再按 maxSide 等比缩放，确保绝不裁掉任何图外批注
  const rawBounds = computeExpandedExportBounds(page, natW, natH, {
    fontPreset,
    compareOriginal,
  });
  const longEdge = Math.max(rawBounds.canvasW, rawBounds.canvasH);
  const ratio = effectiveMaxSide && longEdge > effectiveMaxSide ? effectiveMaxSide / longEdge : 1;

  const imgW = Math.max(1, Math.round(natW * ratio));
  const imgH = Math.max(1, Math.round(natH * ratio));
  const offsetX = Math.round(rawBounds.offsetX * ratio);
  const offsetY = Math.round(rawBounds.offsetY * ratio);
  const canvasW = Math.max(imgW, Math.round(rawBounds.canvasW * ratio));
  const canvasH = Math.max(imgH, Math.round(rawBounds.canvasH * ratio));

  const canvas = document.createElement("canvas");
  canvas.width = canvasW;
  canvas.height = canvasH;
  const ctx = canvas.getContext("2d");

  if (includeBase || isJpeg) {
    ctx.fillStyle = rawBounds.hasOutside ? "#FAF6EE" : "#FFFFFF";
    ctx.fillRect(0, 0, canvasW, canvasH);
  } else {
    ctx.clearRect(0, 0, canvasW, canvasH);
  }

  ctx.save();
  ctx.translate(offsetX, offsetY);
  if (includeBase && img) {
    ctx.drawImage(img, 0, 0, imgW, imgH);
    if (rawBounds.hasOutside) {
      ctx.strokeStyle = "rgba(180, 165, 142, 0.45)";
      ctx.lineWidth = Math.max(1, Math.round(ratio * 1.5));
      ctx.strokeRect(0, 0, imgW, imgH);
    }
  }

  const drawnCount = drawPageAnnotationsOnCanvas(ctx, page, imgW, imgH, {
    fontPreset,
    transparentBg: !includeBase && !isJpeg,
    compareOriginal,
    showArrows: Boolean(showArrows),
    arrowMode: arrowMode || (showArrows ? "all" : "selected"),
  });
  ctx.restore();

  const blob = await canvasToBlob(canvas, mimeType, isJpeg ? quality : 1.0);
  const ext = isJpeg ? "jpg" : "png";
  const filename = includeBase
    ? `墨伴_批注合成.${ext}`
    : `墨伴_纯批注层.${ext}`;

  return { blob, width: canvasW, height: canvasH, drawnCount, mimeType, filename };
}

/**
 * V1.6.0 / V1.8.0 一键复制带批注完整合成图 PNG 到系统剪贴板（含图外扩展边栏）
 */
export async function copyMergedPngToClipboard(
  page,
  { fontPreset = "kaiti", showArrows = false, arrowMode = null, compareOriginal = false } = {}
) {
  if (!page) {
    throw new Error("请先上传笔记图片");
  }
  if (
    !navigator.clipboard ||
    typeof navigator.clipboard.write !== "function" ||
    typeof window.ClipboardItem !== "function"
  ) {
    throw new Error("当前浏览器环境不支持直接复制合成图，请使用「导出预览与画质」或「导出合成图 PNG」下载");
  }

  const { blob, width, height, drawnCount } = await renderPageToBlob(page, {
    includeBase: true,
    format: "png",
    maxSide: 0,
    fontPreset,
    showArrows,
    arrowMode,
    compareOriginal,
  });

  try {
    await navigator.clipboard.write([new window.ClipboardItem({ "image/png": blob })]);
  } catch {
    throw new Error("剪贴板写入被拒绝（请确认在 localhost / HTTPS 页面操作），可点击「下载图片」保存使用");
  }

  return { width, height, drawnCount };
}

/**
 * 通用离屏单页合成函数：脱离 DOM 将任意笔记页的原图 + 四色批注（含图外批注边栏）高清合成为 DataURL
 */
export async function renderPageToDataUrl(
  page,
  {
    includeBase = true,
    mimeType = "image/jpeg",
    quality = 0.9,
    fontPreset = "kaiti",
    maxSide = 2200,
    showArrows = false,
    arrowMode = null,
  } = {}
) {
  if (!page) {
    throw new Error("无效的页面对象");
  }

  const imgSrc = page.imageUrl || page.imageDataUrl;
  const img = await loadImageElement(imgSrc);
  const natW = img.naturalWidth || page.imageWidth || 1200;
  const natH = img.naturalHeight || page.imageHeight || 1600;

  const rawBounds = computeExpandedExportBounds(page, natW, natH, {
    fontPreset,
    compareOriginal: false,
  });
  const longEdge = Math.max(rawBounds.canvasW, rawBounds.canvasH);
  const ratio = maxSide && longEdge > maxSide ? maxSide / longEdge : 1;

  const imgW = Math.max(1, Math.round(natW * ratio));
  const imgH = Math.max(1, Math.round(natH * ratio));
  const offsetX = Math.round(rawBounds.offsetX * ratio);
  const offsetY = Math.round(rawBounds.offsetY * ratio);
  const canvasW = Math.max(imgW, Math.round(rawBounds.canvasW * ratio));
  const canvasH = Math.max(imgH, Math.round(rawBounds.canvasH * ratio));

  const canvas = document.createElement("canvas");
  canvas.width = canvasW;
  canvas.height = canvasH;
  const ctx = canvas.getContext("2d");

  const isJpeg = mimeType === "image/jpeg";
  if (isJpeg || includeBase) {
    ctx.fillStyle = rawBounds.hasOutside ? "#FAF6EE" : "#FFFFFF";
    ctx.fillRect(0, 0, canvasW, canvasH);
  } else {
    ctx.clearRect(0, 0, canvasW, canvasH);
  }

  ctx.save();
  ctx.translate(offsetX, offsetY);
  if (includeBase) {
    ctx.drawImage(img, 0, 0, imgW, imgH);
  }

  drawPageAnnotationsOnCanvas(ctx, page, imgW, imgH, {
    fontPreset,
    transparentBg: !includeBase && !isJpeg,
    compareOriginal: false,
    showArrows,
    arrowMode: arrowMode || (showArrows ? "all" : "selected"),
  });
  ctx.restore();

  return canvas.toDataURL(mimeType, quality);
}

/**
 * 导出 1：单页合成图 PNG（原图原始分辨率 + 图外自动扩展暖纸批注边栏 + 可见四色批注与自由笔迹）
 */
export async function exportMergedPng(state, imgElement) {
  if (!state.image || !imgElement || !imgElement.naturalWidth) {
    throw new Error("请先上传笔记图片");
  }

  const imgW = imgElement.naturalWidth || state.image.width;
  const imgH = imgElement.naturalHeight || state.image.height;
  const bounds = computeExpandedExportBounds(state, imgW, imgH, {
    fontPreset: state.fontPreset,
    compareOriginal: state.compareOriginal,
  });

  const canvas = document.createElement("canvas");
  canvas.width = bounds.canvasW;
  canvas.height = bounds.canvasH;
  const ctx = canvas.getContext("2d");

  ctx.fillStyle = bounds.hasOutside ? "#FAF6EE" : "#FFFFFF";
  ctx.fillRect(0, 0, bounds.canvasW, bounds.canvasH);
  ctx.save();
  ctx.translate(bounds.offsetX, bounds.offsetY);
  ctx.drawImage(imgElement, 0, 0, imgW, imgH);
  const drawnCount = drawPageAnnotationsOnCanvas(ctx, state, imgW, imgH, {
    fontPreset: state.fontPreset,
    transparentBg: false,
    compareOriginal: state.compareOriginal,
    showArrows: Boolean(state.showArrows),
    arrowMode: state.arrowMode || "selected",
  });
  ctx.restore();

  const blob = await canvasToPngBlob(canvas);
  triggerBlobDownload(blob, "墨伴_批注合成.png");
  return { width: bounds.canvasW, height: bounds.canvasH, drawnCount };
}

/**
 * 导出 2：单页纯批注层 PNG（透明背景 + 当前可见四色批注与自由笔迹）
 */
export async function exportOverlayPng(state, imgElement) {
  if (!state.image) {
    throw new Error("请先上传笔记图片");
  }

  const { canvas, width, height, drawnCount } = buildOverlayCanvas(state, imgElement);
  const blob = await canvasToPngBlob(canvas);
  triggerBlobDownload(blob, "墨伴_纯批注层.png");
  return { width, height, drawnCount };
}

/**
 * 导出 3：一键复制透明背景纯批注层 PNG 到系统剪贴板
 */
export async function copyOverlayPngToClipboard(state, imgElement) {
  if (!state.image) {
    throw new Error("请先上传笔记图片");
  }

  if (
    !navigator.clipboard ||
    typeof navigator.clipboard.write !== "function" ||
    typeof window.ClipboardItem !== "function"
  ) {
    throw new Error("当前浏览器环境不支持直接复制透明 PNG，请点击「纯批注层 PNG」下载使用");
  }

  const { canvas, width, height, drawnCount } = buildOverlayCanvas(state, imgElement);
  const blob = await canvasToPngBlob(canvas);

  try {
    await navigator.clipboard.write([new window.ClipboardItem({ "image/png": blob })]);
  } catch {
    throw new Error("剪贴板写入被拒绝（请确认在 localhost / HTTPS 页面操作），可改用「纯批注层 PNG」下载");
  }

  return { width, height, drawnCount };
}

/**
 * 导出 4：V2.0 整本多页高清 PDF（逐页离屏合成后调用后端 POST /api/export/pdf）
 */
export async function exportNotebookToPdf(
  pages,
  fontPreset = "kaiti",
  onProgress = null,
  { showArrows = false, arrowMode = null } = {}
) {
  if (!Array.isArray(pages) || pages.length === 0) {
    throw new Error("当前没有可导出的笔记页面");
  }
  if (pages.length > 50) {
    throw new Error("单次最多导出 50 页 PDF，请删减部分页面后重试");
  }

  const encodedPages = [];
  for (let i = 0; i < pages.length; i += 1) {
    const page = pages[i];
    if (typeof onProgress === "function") {
      onProgress(i + 1, pages.length);
    }
    const dataUrl = await renderPageToDataUrl(page, {
      includeBase: true,
      mimeType: "image/jpeg",
      quality: 0.9,
      fontPreset,
      maxSide: 2200,
      showArrows,
      arrowMode,
    });
    encodedPages.push({
      filename: page.filename || `page_${i + 1}.jpg`,
      data_url: dataUrl,
    });
  }

  const res = await fetch("/api/export/pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: "墨伴_整本批注",
      pages: encodedPages,
    }),
  });

  if (!res.ok) {
    let detail = `导出 PDF 失败（HTTP ${res.status}）`;
    try {
      const errJson = await res.json();
      if (errJson?.detail) detail = errJson.detail;
    } catch {
      // 忽略非 JSON 错误体
    }
    throw new Error(detail);
  }

  const pdfBlob = await res.blob();
  triggerBlobDownload(pdfBlob, "墨伴_整本批注.pdf");
  return { pageCount: pages.length };
}
