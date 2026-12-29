/**
 * 墨伴 InkMate V1.5 四色独立 SVG 图层渲染器与手绘笔锋/交互状态机
 *
 * 职责：
 * 1. 按四色独立 <g data-layer="correction|supplement|encouragement|inspiration"> 渲染批注与自由手绘笔迹；
 * 2. 提供真钢笔可变宽笔锋多边形算法（buildCalligraphyPolygonPath / drawCalligraphyStroke），SVG 与 Canvas 导出 100% 同步；
 * 3. 提供英文整词不腰斩 + 防行首标点 + 防单字孤行折行排版（layoutWrappedText / balanceOrphanLines）；
 * 4. 统一管理 5 种完全互斥的画布指针交互模式：
 *    - select（选中、文字框拖拽、锚点平移、锚点 4 角缩放、双击内联编辑）
 *    - region（局部框选精批拉框）
 *    - pen / highlighter（自由钢笔与半透明荧光笔手绘）
 *    - eraser（自由笔迹高精度点选/划过擦除）
 *    以及外部 Space 键平移门控，零句柄游离、零事件冲突、零临时节点残留。
 */

import {
  CATEGORY_ORDER,
  DEFAULT_CATEGORIES,
  DEFAULT_FONT_SIZE,
  DRAW_WIDTH_LEVELS,
  MAX_FONT_SIZE,
  MIN_FONT_SIZE,
  clamp,
  getFontFamilyByPreset,
  isAnnotationOutsideImage,
  normalizeArrowMode,
  resolveHighlighterStyle,
  resolveMarkStrokeColor,
} from "./state.js";

const SVG_NS = "http://www.w3.org/2000/svg";

export const HANDWRITING_FONT_FAMILY =
  '"KaiTi", "STKaiti", "Kaiti SC", "BiauKai", "FangSong", "STFangsong", "Segoe Print", "Bradley Hand", cursive, serif';

// 无底框柔光配色（SVG text-shadow 与 Canvas shadowColor 共享，不画卡片大底框）
export const TEXT_SOFT_HALO_COLOR = "rgba(255, 252, 245, 0.85)";

// 锚点编辑缩放的最小归一化尺寸约束
const MIN_ANCHOR_W = 0.03;
const MIN_ANCHOR_H = 0.02;

// 折行分词与标点保护规则
const LINE_TOKEN_RE = /([A-Za-z0-9_'-]+|\s+|.)/gu;
const TRAILING_PUNCT_RE = /[，。！？、；：,.!?;:）)】》」』”’]+$/u;
const LEADING_FORBIDDEN_PUNCT_RE = /^[，。！？、；：,.!?;:）)】》」』”’]/u;
const ENGLISH_WORD_CHAR_RE = /[A-Za-z0-9_'-]/;

// 复用单个离屏 Canvas 上下文进行精确文字测量
let _measureCtx = null;
function getMeasureContext() {
  if (!_measureCtx) {
    const canvas = document.createElement("canvas");
    _measureCtx = canvas.getContext("2d");
  }
  return _measureCtx;
}

/**
 * 基于标准 1000px 纸宽的自适应缩放倍率（无上界截断，完美适配 3000×4000 等高清手机实拍图）
 */
export function getRenderScale(width, _height) {
  return Math.max(0.85, (width || 1000) / 1000);
}

/**
 * 计算高清自适应笔迹像素线宽（保证高分辨率手机照片上线条依然饱满醒目）
 */
export function getStrokeWidthPx(stroke, scale) {
  return Math.max(2.2, (stroke?.width || 2.6) * scale * 1.15);
}

/** 基于字符串种子的确定性伪随机生成器（Mulberry32 变体），避免手绘抖动乱闪 */
function createSeededRandom(seedStr) {
  let h = 2166136261 >>> 0;
  const text = String(seedStr || "inkmate");
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  let state = h >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Smoothstep 缓动函数 */
function smoothstep(edge0, edge1, x) {
  const t = clamp((x - edge0) / Math.max(1e-6, edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

/**
 * 将归一化点列转换为像素点列
 */
export function normalizedToPixelPoints(points, width, height) {
  if (!Array.isArray(points)) return [];
  return points.map(([nx, ny]) => [nx * width, ny * height]);
}

/**
 * 计算真钢笔可变宽笔锋的闭合多边形顶点（像素坐标）
 * - 起笔入锋（0.45 -> 1.05）
 * - 中段微压感自然起伏（~0.98 ± 0.08）
 * - 收笔轻提尖锋（1.0 -> 0.32）
 * - 首尾圆滑端帽收口
 */
function computeCalligraphyOutline(pixelPoints, baseWidth) {
  if (!Array.isArray(pixelPoints) || pixelPoints.length < 2) return [];
  const bw = Math.max(1.2, Number(baseWidth) || 2.6);

  // 1. 过滤近乎重合的相邻点
  const cleaned = [pixelPoints[0]];
  for (let i = 1; i < pixelPoints.length; i += 1) {
    const prev = cleaned[cleaned.length - 1];
    const curr = pixelPoints[i];
    if (Math.hypot(curr[0] - prev[0], curr[1] - prev[1]) >= 0.45) {
      cleaned.push(curr);
    }
  }
  if (cleaned.length < 2) {
    const p = pixelPoints[0];
    const q = pixelPoints[pixelPoints.length - 1];
    cleaned.push([q[0] + 0.6, q[1] + 0.1]);
  }

  // 2. 若采样点过少（如 2~4 点直线/短翼），细分为平滑多点以呈现起收笔锋
  let pts = cleaned;
  if (pts.length < 6) {
    const dense = [];
    const segSamples = Math.max(2, Math.ceil(6 / Math.max(1, pts.length - 1)));
    for (let i = 0; i < pts.length - 1; i += 1) {
      const a = pts[i];
      const b = pts[i + 1];
      for (let s = 0; s < segSamples; s += 1) {
        const u = s / segSamples;
        dense.push([a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u]);
      }
    }
    dense.push(pts[pts.length - 1]);
    pts = dense;
  }

  // 3. 计算累积弧长
  const cumLen = [0];
  for (let i = 1; i < pts.length; i += 1) {
    const seg = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    cumLen.push(cumLen[i - 1] + seg);
  }
  const totalLen = Math.max(cumLen[cumLen.length - 1], 1e-4);

  const leftSide = [];
  const rightSide = [];
  let firstTangent = [1, 0];
  let lastTangent = [1, 0];
  let firstRadius = bw * 0.25;
  let lastRadius = bw * 0.18;

  for (let i = 0; i < pts.length; i += 1) {
    const t = cumLen[i] / totalLen;

    // 计算平滑切向量（中心差分）
    let tx;
    let ty;
    if (i === 0) {
      tx = pts[1][0] - pts[0][0];
      ty = pts[1][1] - pts[0][1];
    } else if (i === pts.length - 1) {
      tx = pts[i][0] - pts[i - 1][0];
      ty = pts[i][1] - pts[i - 1][1];
    } else {
      tx = pts[i + 1][0] - pts[i - 1][0];
      ty = pts[i + 1][1] - pts[i - 1][1];
    }
    const tLen = Math.hypot(tx, ty) || 1;
    tx /= tLen;
    ty /= tLen;

    // 垂直法向量
    const nx = -ty;
    const ny = tx;

    // 可变宽钢笔笔锋包络
    let widthFactor;
    if (t < 0.14) {
      widthFactor = 0.45 + (1.05 - 0.45) * smoothstep(0, 0.14, t);
    } else if (t > 0.80) {
      widthFactor = 1.0 - (1.0 - 0.32) * smoothstep(0.80, 1.0, t);
    } else {
      const midT = (t - 0.14) / 0.66;
      widthFactor = 0.99 + 0.07 * Math.sin(midT * Math.PI * 2.5);
    }

    const halfW = (bw * widthFactor) * 0.5;
    if (i === 0) {
      firstTangent = [tx, ty];
      firstRadius = halfW;
    }
    if (i === pts.length - 1) {
      lastTangent = [tx, ty];
      lastRadius = halfW;
    }

    leftSide.push([pts[i][0] + nx * halfW, pts[i][1] + ny * halfW]);
    rightSide.push([pts[i][0] - nx * halfW, pts[i][1] - ny * halfW]);
  }

  // 4. 拼接闭合多边形轮廓（左轮廓 -> 末端圆滑尖锋 -> 右轮廓逆序 -> 起点圆滑入锋）
  const endPt = pts[pts.length - 1];
  const endTip = [
    endPt[0] + lastTangent[0] * lastRadius * 1.1,
    endPt[1] + lastTangent[1] * lastRadius * 1.1,
  ];
  const startPt = pts[0];
  const startTip = [
    startPt[0] - firstTangent[0] * firstRadius * 0.9,
    startPt[1] - firstTangent[1] * firstRadius * 0.9,
  ];

  const outline = [...leftSide, endTip];
  for (let i = rightSide.length - 1; i >= 0; i -= 1) {
    outline.push(rightSide[i]);
  }
  outline.push(startTip);
  return outline;
}

/**
 * 构建真钢笔可变宽笔锋的闭合 SVG Path（输入像素点列与基准线宽）
 */
export function buildCalligraphyPolygonPath(points, baseWidth) {
  const outline = computeCalligraphyOutline(points, baseWidth);
  if (outline.length < 3) return "";

  const n = outline.length;
  const startMidX = (outline[n - 1][0] + outline[0][0]) / 2;
  const startMidY = (outline[n - 1][1] + outline[0][1]) / 2;
  let d = `M ${startMidX.toFixed(2)} ${startMidY.toFixed(2)}`;

  for (let i = 0; i < n; i += 1) {
    const curr = outline[i];
    const next = outline[(i + 1) % n];
    const midX = (curr[0] + next[0]) / 2;
    const midY = (curr[1] + next[1]) / 2;
    d += ` Q ${curr[0].toFixed(2)} ${curr[1].toFixed(2)} ${midX.toFixed(2)} ${midY.toFixed(2)}`;
  }
  d += " Z";
  return d;
}

/**
 * 在离屏 Canvas 上绘制同一套真钢笔可变宽笔锋多边形（与 SVG 100% 一致）
 */
export function drawCalligraphyStroke(ctx, points, baseWidth, color, opacity = 0.92) {
  const outline = computeCalligraphyOutline(points, baseWidth);
  if (outline.length < 3) return;

  ctx.save();
  ctx.fillStyle = color;
  ctx.globalAlpha = opacity;
  ctx.beginPath();

  const n = outline.length;
  const startMidX = (outline[n - 1][0] + outline[0][0]) / 2;
  const startMidY = (outline[n - 1][1] + outline[0][1]) / 2;
  ctx.moveTo(startMidX, startMidY);

  for (let i = 0; i < n; i += 1) {
    const curr = outline[i];
    const next = outline[(i + 1) % n];
    const midX = (curr[0] + next[0]) / 2;
    const midY = (curr[1] + next[1]) / 2;
    ctx.quadraticCurveTo(curr[0], curr[1], midX, midY);
  }
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

/**
 * 将归一化点列转换为平滑 SVG Path（中点二次贝塞尔曲线，供荧光笔与非笔锋曲线复用）
 */
export function pointsToSmoothPath(points, width, height) {
  if (!Array.isArray(points) || points.length < 2) return "";

  const pts = points.map(([nx, ny]) => [nx * width, ny * height]);
  if (pts.length === 2) {
    return `M ${pts[0][0].toFixed(2)} ${pts[0][1].toFixed(2)} L ${pts[1][0].toFixed(2)} ${pts[1][1].toFixed(2)}`;
  }

  let d = `M ${pts[0][0].toFixed(2)} ${pts[0][1].toFixed(2)}`;
  for (let i = 1; i < pts.length - 1; i += 1) {
    const midX = (pts[i][0] + pts[i + 1][0]) / 2;
    const midY = (pts[i][1] + pts[i + 1][1]) / 2;
    d += ` Q ${pts[i][0].toFixed(2)} ${pts[i][1].toFixed(2)} ${midX.toFixed(2)} ${midY.toFixed(2)}`;
  }
  const last = pts[pts.length - 1];
  d += ` L ${last[0].toFixed(2)} ${last[1].toFixed(2)}`;
  return d;
}

/**
 * 在离屏 Canvas 上绘制同一套平滑二次贝塞尔曲线（供荧光笔与非笔锋曲线复用）
 */
export function drawSmoothPointsOnCanvas(ctx, points, width, height) {
  if (!Array.isArray(points) || points.length < 2) return;
  const pts = points.map(([nx, ny]) => [nx * width, ny * height]);

  ctx.beginPath();
  ctx.moveTo(pts[0][0], pts[0][1]);
  if (pts.length === 2) {
    ctx.lineTo(pts[1][0], pts[1][1]);
  } else {
    for (let i = 1; i < pts.length - 1; i += 1) {
      const midX = (pts[i][0] + pts[i + 1][0]) / 2;
      const midY = (pts[i][1] + pts[i + 1][1]) / 2;
      ctx.quadraticCurveTo(pts[i][0], pts[i][1], midX, midY);
    }
    const last = pts[pts.length - 1];
    ctx.lineTo(last[0], last[1]);
  }
  ctx.stroke();
}

/**
 * 防单字孤行折行平衡：
 * - 当段落折行 >= 2 行且最后一行极短（去末尾标点仅剩 1 字，或总长 <= 2 且倒数第二行 >= 6）时，
 *   自动从倒数第二行末尾匀 1~2 个字符到末行；
 * - 保护行首不落标点，同时保护不把英文单词从中间劈开。
 */
export function balanceOrphanLines(paraLines, ctx, maxTextWidth) {
  if (!Array.isArray(paraLines) || paraLines.length < 2) return paraLines;

  const result = [...paraLines];
  const lastIdx = result.length - 1;
  const prevIdx = lastIdx - 1;
  const prev = result[prevIdx];
  const last = result[lastIdx];

  if (!prev || !last) return result;

  const prevChars = Array.from(prev);
  const lastChars = Array.from(last);
  const lastCoreLen = Array.from(last.replace(TRAILING_PUNCT_RE, "")).length;

  const isOrphan =
    (lastCoreLen <= 1 && prevChars.length >= 5) ||
    (lastChars.length <= 2 && prevChars.length >= 6);

  if (!isOrphan) return result;

  const candidates = [2, 1, 3];
  for (const borrowCount of candidates) {
    if (prevChars.length - borrowCount < 4) continue;
    const splitIdx = prevChars.length - borrowCount;
    const leftEdgeChar = prevChars[splitIdx - 1];
    const rightEdgeChar = prevChars[splitIdx];

    // 严禁把一个连续英文单词从中间劈开
    if (ENGLISH_WORD_CHAR_RE.test(leftEdgeChar) && ENGLISH_WORD_CHAR_RE.test(rightEdgeChar)) {
      continue;
    }

    const moved = prevChars.slice(splitIdx).join("").trimStart();
    const nextPrev = prevChars.slice(0, splitIdx).join("").trimEnd();
    const nextLast = moved + last;

    if (!moved || !nextPrev) continue;
    if (LEADING_FORBIDDEN_PUNCT_RE.test(nextLast)) continue;
    if (ctx && ctx.measureText(nextLast).width > maxTextWidth * 1.04) continue;

    result[prevIdx] = nextPrev;
    result[lastIdx] = nextLast;
    break;
  }

  return result;
}

/**
 * 将单段文本按“英文整词不腰斩 + 防行首标点 + 防单字孤行”规则进行精确折行
 */
function wrapParagraphTokens(para, ctx, maxTextWidth) {
  const tokens = para.match(LINE_TOKEN_RE) || [];
  const paraLines = [];
  let currentLine = "";

  const pushToken = (tok) => {
    // 行首不放纯空格
    if (!currentLine && /^\s+$/.test(tok)) return;

    const candidate = currentLine + tok;
    if (!currentLine) {
      if (ctx.measureText(tok).width <= maxTextWidth) {
        currentLine = tok;
      } else {
        // 极端超长英文/URL 超过整行宽时，降级按字符折行
        for (const ch of Array.from(tok)) {
          if (currentLine && ctx.measureText(currentLine + ch).width > maxTextWidth) {
            paraLines.push(currentLine);
            currentLine = ch;
          } else {
            currentLine += ch;
          }
        }
      }
      return;
    }

    if (ctx.measureText(candidate).width <= maxTextWidth) {
      currentLine = candidate;
      return;
    }

    // 若即将换到新行开头的是行首禁排标点，且超出极微，直接粘在当前行尾避免标点掉行首
    if (LEADING_FORBIDDEN_PUNCT_RE.test(tok) && tok.length === 1) {
      if (ctx.measureText(candidate).width <= maxTextWidth * 1.08) {
        currentLine = candidate;
        return;
      }
      // 否则从当前行尾拉一个非英文中段字符陪标点一起换行
      const chars = Array.from(currentLine);
      if (chars.length >= 2) {
        const tailChar = chars[chars.length - 1];
        const beforeTail = chars[chars.length - 2];
        if (!(ENGLISH_WORD_CHAR_RE.test(beforeTail) && ENGLISH_WORD_CHAR_RE.test(tailChar))) {
          paraLines.push(chars.slice(0, -1).join("").trimEnd());
          currentLine = tailChar + tok;
          return;
        }
      }
    }

    // 正常换行：整词落到下一行开头
    paraLines.push(currentLine.trimEnd());
    currentLine = "";
    if (/^\s+$/.test(tok)) return;

    if (ctx.measureText(tok).width <= maxTextWidth) {
      currentLine = tok;
    } else {
      for (const ch of Array.from(tok)) {
        if (currentLine && ctx.measureText(currentLine + ch).width > maxTextWidth) {
          paraLines.push(currentLine);
          currentLine = ch;
        } else {
          currentLine += ch;
        }
      }
    }
  };

  for (const tok of tokens) {
    pushToken(tok);
  }
  if (currentLine) {
    paraLines.push(currentLine.trimEnd());
  }

  return balanceOrphanLines(paraLines, ctx, maxTextWidth);
}

/**
 * 自动换行排版计算（SVG 与 Canvas 导出共用）
 * 支持：英文整词不腰斩 + 行首标点避让 + 防单字孤行 + 动态本地字体预设
 */
export function layoutWrappedText(ann, width, height, fontFamily = HANDWRITING_FONT_FAMILY) {
  const scale = getRenderScale(width, height);
  const fontSize = Math.round((ann.font_size || DEFAULT_FONT_SIZE) * scale);
  const lineHeight = fontSize * 1.32;
  // V2.1 极轻盈四周留白：严格紧贴实际文字本身，彻底消灭多余大方框
  const padX = Math.max(4, 6 * scale);
  const padY = Math.max(3, 4 * scale);
  const cornerRadius = Math.max(4, 5 * scale);
  const activeFont = fontFamily || HANDWRITING_FONT_FAMILY;

  const boxX = ann.box.x * width;
  const boxY = ann.box.y * height;
  const wrapWidth = Math.max(fontSize * 4.2, ann.box.w * width);
  const maxTextWidth = Math.max(fontSize * 2.4, wrapWidth - padX * 2);

  const ctx = getMeasureContext();
  ctx.font = `600 ${fontSize}px ${activeFont}`;

  const rawText = String(ann.text || "").trim() || "（点击编辑批注）";
  const paragraphs = rawText.split(/\r?\n/);
  const lines = [];

  for (const para of paragraphs) {
    if (!para) {
      lines.push("");
      continue;
    }
    const wrapped = wrapParagraphTokens(para, ctx, maxTextWidth);
    lines.push(...wrapped);
  }

  // 精确计算实际折行后的最大行像素宽与紧凑总高，严丝合缝贴紧文字本身
  let maxLineWidth = 0;
  for (const line of lines) {
    const lineW = ctx.measureText(line).width;
    if (lineW > maxLineWidth) maxLineWidth = lineW;
  }
  const actualTextH = Math.max(lineHeight, lines.length * lineHeight);
  const boxW = Math.max(46 * scale, maxLineWidth + padX * 2);
  const boxH = actualTextH + padY * 2;

  return {
    lines,
    fontSize,
    fontFamily: activeFont,
    lineHeight,
    padX,
    padY,
    cornerRadius,
    boxX,
    boxY,
    boxW,
    boxH,
    wrapWidth,
    maxLineWidth,
    actualTextH,
    cx: boxX + boxW / 2,
    cy: boxY + boxH / 2,
    scale,
  };
}

/**
 * 选择从 box 边缘到 anchor 边缘最自然的起止连接点（图外右侧批注自动左缘→原图右缘优雅连线）
 */
function pickConnectionEndpoints(box, anchor) {
  const bcx = box.x + box.w / 2;
  const bcy = box.y + box.h / 2;
  const acx = anchor.x + anchor.w / 2;
  const acy = anchor.y + anchor.h / 2;

  // V1.8.0 图外右侧批注专用连接端口：从文字块左缘柔和指向原图锚点右缘
  if (box.x >= 0.98) {
    const start = [box.x - 0.008, bcy];
    const end = [anchor.x + anchor.w + 0.006, acy];
    return { start, end, dist: Math.hypot(end[0] - start[0], end[1] - start[1]) };
  }
  // 图外左侧批注：从文字块右缘指向原图锚点左缘
  if (box.x + box.w <= 0.02 || box.x < -0.02) {
    const start = [box.x + box.w + 0.008, bcy];
    const end = [anchor.x - 0.006, acy];
    return { start, end, dist: Math.hypot(end[0] - start[0], end[1] - start[1]) };
  }

  const boxPorts = [
    [box.x, bcy],
    [box.x + box.w, bcy],
    [bcx, box.y],
    [bcx, box.y + box.h],
  ];

  const anchorPorts = [
    [anchor.x, acy],
    [anchor.x + anchor.w, acy],
    [acx, anchor.y],
    [acx, anchor.y + anchor.h],
  ];

  let bestStart = boxPorts[0];
  let bestEnd = anchorPorts[0];
  let bestDist = Infinity;

  for (const bp of boxPorts) {
    for (const ap of anchorPorts) {
      const dist = Math.hypot(bp[0] - ap[0], bp[1] - ap[1]);
      if (dist < bestDist) {
        bestDist = dist;
        bestStart = bp;
        bestEnd = ap;
      }
    }
  }

  return { start: bestStart, end: bestEnd, dist: bestDist };
}

/**
 * 本地实时生成自然弯曲的手绘引导箭头笔迹（V1.8.0 放开坐标支持平滑延伸至图外画布）
 */
export function buildLocalArrowStrokes(box, anchor, seed = "arrow") {
  const { start, end, dist } = pickConnectionEndpoints(box, anchor);
  if (dist < 0.02) {
    return [];
  }

  const rand = createSeededRandom(`${seed}_arrow`);
  const dx = end[0] - start[0];
  const dy = end[1] - start[1];
  const len = Math.max(dist, 1e-4);

  const nx = -dy / len;
  const ny = dx / len;
  const isOutside = isAnnotationOutsideImage(box);
  const bendDir = isOutside ? (dy >= 0 ? -1 : 1) : rand() > 0.5 ? 1 : -1;
  const bendMag = clamp(len * (isOutside ? 0.11 : 0.16), 0.012, 0.055) * bendDir;

  const ctrlX = (start[0] + end[0]) / 2 + nx * bendMag;
  const ctrlY = (start[1] + end[1]) / 2 + ny * bendMag;

  const steps = 20;
  const shaftPoints = [];
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    const inv = 1 - t;
    const jitter = i === 0 || i === steps ? 0 : (rand() - 0.5) * 0.0016;
    const x = inv * inv * start[0] + 2 * inv * t * ctrlX + t * t * end[0] + nx * jitter;
    const y = inv * inv * start[1] + 2 * inv * t * ctrlY + t * t * end[1] + ny * jitter;
    shaftPoints.push([clamp(x, -0.8, 1.88), clamp(y, -0.32, 2.55)]);
  }

  const prev = shaftPoints[shaftPoints.length - 2];
  const tip = shaftPoints[shaftPoints.length - 1];
  const angle = Math.atan2(tip[1] - prev[1], tip[0] - prev[0]);
  const headLen = clamp(len * 0.075, 0.011, 0.022);
  const spread = 0.5;

  const leftWing = [
    clamp(tip[0] - headLen * Math.cos(angle - spread), -0.8, 1.88),
    clamp(tip[1] - headLen * Math.sin(angle - spread), -0.32, 2.55),
  ];
  const rightWing = [
    clamp(tip[0] - headLen * Math.cos(angle + spread), -0.8, 1.88),
    clamp(tip[1] - headLen * Math.sin(angle + spread), -0.32, 2.55),
  ];

  return [
    {
      kind: "arrow",
      points: shaftPoints,
      width: isOutside ? 2.1 : 2.5,
      opacity: isOutside ? 0.72 : 0.92,
      taper: true,
    },
    {
      kind: "arrow_head",
      points: [leftWing, tip, rightWing],
      width: isOutside ? 2.0 : 2.4,
      opacity: isOutside ? 0.78 : 0.94,
      taper: true,
    },
  ];
}

/**
 * 本地生成 5 种手绘标记笔迹（用于锚点实时拖拽缩放、手动新增或 /api/ink/preview 降级兜底）
 */
export function buildLocalMarkStrokes(markType, anchor, seed = "mark") {
  const rand = createSeededRandom(`${seed}_${markType}`);
  const { x, y, w, h } = anchor;
  const cx = x + w / 2;
  const cy = y + h / 2;

  if (markType === "underline") {
    const pts = [];
    const steps = 16;
    const baseY = y + h + 0.004;
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const arch = Math.sin(t * Math.PI) * 0.0035;
      const jitter = (rand() - 0.5) * 0.002;
      pts.push([clamp(x + w * t, 0.005, 0.995), clamp(baseY - arch + jitter, 0.005, 0.995)]);
    }
    return [{ kind: "underline", points: pts, width: 2.6, opacity: 0.93, taper: true }];
  }

  if (markType === "wavy") {
    const pts = [];
    const steps = 26;
    const baseY = y + h + 0.005;
    const amp = clamp(h * 0.14, 0.003, 0.007);
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const wave = Math.sin(t * Math.PI * 5) * amp;
      const jitter = (rand() - 0.5) * 0.0012;
      pts.push([clamp(x + w * t, 0.005, 0.995), clamp(baseY + wave + jitter, 0.005, 0.995)]);
    }
    return [{ kind: "wavy", points: pts, width: 2.5, opacity: 0.93, taper: true }];
  }

  if (markType === "check") {
    const p1 = [clamp(x + w * 0.12, 0.005, 0.995), clamp(y + h * 0.55, 0.005, 0.995)];
    const p2 = [clamp(x + w * 0.36, 0.005, 0.995), clamp(y + h * 0.92, 0.005, 0.995)];
    const p3 = [clamp(x + w * 0.88, 0.005, 0.995), clamp(y + h * 0.12, 0.005, 0.995)];
    return [{ kind: "check", points: [p1, p2, p3], width: 2.9, opacity: 0.95, taper: true }];
  }

  if (markType === "bracket") {
    const bx = clamp(x - 0.008, 0.008, 0.98);
    const curl = 0.012;
    const pts = [
      [clamp(bx + curl, 0.005, 0.995), clamp(y - 0.004, 0.005, 0.995)],
      [bx, clamp(y + h * 0.18, 0.005, 0.995)],
      [bx - 0.003, clamp(cy, 0.005, 0.995)],
      [bx, clamp(y + h * 0.82, 0.005, 0.995)],
      [clamp(bx + curl, 0.005, 0.995), clamp(y + h + 0.004, 0.005, 0.995)],
    ];
    return [{ kind: "bracket", points: pts, width: 2.6, opacity: 0.93, taper: true }];
  }

  const rx = w * 0.56;
  const ry = Math.max(h * 0.62, 0.018);
  const steps = 28;
  const pts = [];
  const startAngle = -0.35;
  const totalAngle = Math.PI * 2.12;
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    const theta = startAngle + totalAngle * t;
    const wobble = 1 + (rand() - 0.5) * 0.07;
    const px = cx + Math.cos(theta) * rx * wobble;
    const py = cy + Math.sin(theta) * ry * wobble;
    pts.push([clamp(px, 0.005, 0.995), clamp(py, 0.005, 0.995)]);
  }
  return [{ kind: "circle", points: pts, width: 2.6, opacity: 0.93, taper: true }];
}

/** 本地组合生成完整笔迹（主标记 + 引导箭头） */
export function buildLocalFullStrokes(ann) {
  const markStrokes = buildLocalMarkStrokes(ann.mark_type, ann.anchor, ann.id);
  const arrowStrokes = buildLocalArrowStrokes(ann.box, ann.anchor, ann.id);
  return [...markStrokes, ...arrowStrokes];
}

/** 保留非箭头的主标记笔迹，根据最新文字框位置实时重算弯曲箭头 */
export function rebuildArrowStrokes(existingStrokes, box, anchor, seed) {
  const markOnly = (existingStrokes || []).filter(
    (s) => s && !String(s.kind || "").startsWith("arrow")
  );
  const newArrows = buildLocalArrowStrokes(box, anchor, seed);
  return [...markOnly, ...newArrows];
}

/** 计算点 P 到线段 AB 的最短欧氏距离（像素坐标，供橡皮擦精准命中检测） */
function pointToSegmentDist(px, py, ax, ay, bx, by) {
  const abx = bx - ax;
  const aby = by - ay;
  const lenSq = abx * abx + aby * aby;
  if (lenSq < 1e-6) return Math.hypot(px - ax, py - ay);
  const t = clamp(((px - ax) * abx + (py - ay) * aby) / lenSq, 0, 1);
  return Math.hypot(px - (ax + abx * t), py - (ay + aby * t));
}

function pointToPolylineDistPx(px, py, normPoints, width, height) {
  let minD = Infinity;
  for (let i = 0; i < normPoints.length - 1; i += 1) {
    const d = pointToSegmentDist(
      px,
      py,
      normPoints[i][0] * width,
      normPoints[i][1] * height,
      normPoints[i + 1][0] * width,
      normPoints[i + 1][1] * height
    );
    if (d < minD) minD = d;
  }
  return minD;
}

/**
 * V1.6.0 自由笔 Shift 直线拉直算法：
 * 在像素坐标系下把起点到当前点吸附到 15° 整数倍角度，并均匀采样 14 个点保留钢笔起收笔锋
 */
function buildStraightLinePoints(startNorm, endNorm, width, height) {
  const sx = startNorm[0] * width;
  const sy = startNorm[1] * height;
  const ex = endNorm[0] * width;
  const ey = endNorm[1] * height;
  const dx = ex - sx;
  const dy = ey - sy;
  const len = Math.hypot(dx, dy);
  if (len < 2) {
    return [startNorm, endNorm];
  }

  const rawAngle = Math.atan2(dy, dx);
  const stepRad = Math.PI / 12; // 15°
  const snappedAngle = Math.round(rawAngle / stepRad) * stepRad;
  const snappedEx = clamp((sx + Math.cos(snappedAngle) * len) / width, 0.003, 0.997);
  const snappedEy = clamp((sy + Math.sin(snappedAngle) * len) / height, 0.003, 0.997);

  const segments = 14;
  const pts = [];
  for (let i = 0; i <= segments; i += 1) {
    const t = i / segments;
    pts.push([
      startNorm[0] + (snappedEx - startNorm[0]) * t,
      startNorm[1] + (snappedEy - startNorm[1]) * t,
    ]);
  }
  return pts;
}

/** 创建带属性的 SVG 元素 */
function createSvgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, val] of Object.entries(attrs)) {
    el.setAttribute(key, String(val));
  }
  return el;
}

/**
 * 四色独立 SVG 图层渲染器与 5 模式互斥交互控制器
 */
export class AnnotationRenderer {
  constructor(svgElement, callbacks = {}) {
    this.svg = svgElement;
    this.callbacks = callbacks;
    this.width = 1000;
    this.height = 1000;
    this.fontFamily = HANDWRITING_FONT_FAMILY;
    this.showArrows = false;
    this.arrowMode = "selected"; // V1.8.1 默认仅点选某条批注时显示该条 1 条箭头（selected | all | none）
    this.clozeMode = false; // V3.0 挖空遮罩自测模式
    this.revealedClozeSet = new Set();
    this.activeTool = "select"; // select | region | crop | pen | highlighter | eraser
    this.drawCategory = "correction";
    this.drawColorKey = "correction"; // V1.9.0 支持经典荧光黄 yellow
    this.drawWidthLevel = "medium"; // V1.6.0 自由笔 3 档粗细
    this.drawColor = "#C81E24";
    this.isDarkBg = false; // V1.9.0 暗底自动感知（驱动霓虹荧光笔与暗底亮墨色）
    this.isPanning = false;
    this.lastState = null;
    this.selectedIds = new Set(); // V1.5.0 当前选中 ID 集合（兼容单选与多选）
    this.primarySelectedId = null; // V1.8.1 当前主选中批注 ID（selected 模式下仅此条显示引导线）
    this.editingInlineId = null; // V1.5.0 原地改字防重影标记

    // 单一互斥交互状态机（同时仅存在一种活跃操作）
    this.interaction = null;
    this._pulseTimer = null;

    this._onSvgPointerDown = this._handleSvgPointerDown.bind(this);
    this._onPointerMove = this._handlePointerMove.bind(this);
    this._onPointerUp = this._handlePointerUp.bind(this);
    this._onWindowBlur = this.cancelActiveInteraction.bind(this);

    this.svg.addEventListener("pointerdown", this._onSvgPointerDown);
    window.addEventListener("pointermove", this._onPointerMove);
    window.addEventListener("pointerup", this._onPointerUp);
    window.addEventListener("pointercancel", this._onPointerUp);
    window.addEventListener("blur", this._onWindowBlur);
  }

  /** 同步工具模式与自由画笔颜色，切换时立即干净清理未结束的临时交互态 */
  syncToolState(state) {
    const nextTool = state.activeTool || "select";
    if (nextTool !== this.activeTool) {
      this.cancelActiveInteraction();
      this.activeTool = nextTool;
    }
    this.drawCategory = state.drawCategory || "correction";
    this.drawColorKey = state.drawColorKey || this.drawCategory;
    this.drawWidthLevel = DRAW_WIDTH_LEVELS[state.drawWidthLevel] ? state.drawWidthLevel : "medium";
    const catMeta = state.categories?.[this.drawCategory];
    this.drawColor =
      this.drawColorKey === "yellow" ? "#EAB308" : catMeta?.color || "#C81E24";
    this._updateSvgModeClasses();
  }

  /** 外部 Space 平移开关（开启时禁用 SVG 工具拦截并清理半途操作） */
  setPanning(panning) {
    const next = Boolean(panning);
    if (this.isPanning === next) return;
    this.isPanning = next;
    if (next) {
      this.cancelActiveInteraction();
    }
    this._updateSvgModeClasses();
  }

  _updateSvgModeClasses() {
    this.svg.classList.toggle("mode-panning", this.isPanning);
    this.svg.classList.toggle("tool-mode-select", !this.isPanning && this.activeTool === "select");
    this.svg.classList.toggle("mode-region", !this.isPanning && this.activeTool === "region");
    this.svg.classList.toggle("mode-crop", !this.isPanning && this.activeTool === "crop");
    this.svg.classList.toggle(
      "mode-draw",
      !this.isPanning && (this.activeTool === "pen" || this.activeTool === "highlighter")
    );
    this.svg.classList.toggle("mode-eraser", !this.isPanning && this.activeTool === "eraser");
  }

  /** 同色悬停联动高亮（供画布悬停与右侧批注清单双向调用） */
  setHoveredAnnotation(hoveredId) {
    const items = this.svg.querySelectorAll(".annotation-item");
    for (const itemEl of items) {
      const isHovered = Boolean(hoveredId) && itemEl.getAttribute("data-id") === hoveredId;
      itemEl.classList.toggle("is-hovered", isHovered);
    }
  }

  /** 强制取消并清理所有临时交互节点、对齐参考线、旋转气泡与脉冲光环 */
  cancelActiveInteraction() {
    this._clearPulseRings();
    this._clearAlignGuides();
    this._clearRotateBadge();
    if (!this.interaction) return;
    if (this.interaction.tempEl && this.interaction.tempEl.parentNode) {
      this.interaction.tempEl.remove();
    }
    if (this.interaction.tempLassoEl && this.interaction.tempLassoEl.parentNode) {
      this.interaction.tempLassoEl.remove();
    }
    const wasDragging = Boolean(this.interaction.moved);
    this.interaction = null;
    if (wasDragging && this.callbacks.onInteractionActiveChange) {
      this.callbacks.onInteractionActiveChange(false);
    }
  }

  /** V1.5.0 原地改字期间临时隐藏对应 SVG <text> 防止重影 */
  setInlineEditingId(id) {
    this.editingInlineId = id || null;
    const items = this.svg.querySelectorAll(".annotation-item");
    for (const itemEl of items) {
      const isEditing = Boolean(this.editingInlineId) && itemEl.getAttribute("data-id") === this.editingInlineId;
      itemEl.classList.toggle("is-inline-editing", isEditing);
    }
  }

  /** V1.5.0 清理智能磁吸对齐参考线 */
  _clearAlignGuides() {
    const overlay = this.svg.querySelector('g[data-overlay="interaction"]');
    if (overlay) {
      overlay.querySelectorAll(".align-guide-line").forEach((el) => el.remove());
    }
  }

  /** V1.5.0 清理旋转角度提示气泡 */
  _clearRotateBadge() {
    const overlay = this.svg.querySelector('g[data-overlay="interaction"]');
    if (overlay) {
      overlay.querySelectorAll(".rotate-angle-badge").forEach((el) => el.remove());
    }
  }

  /** V1.5.0 旋转拖动时在交互层渲染清爽实时角度气泡 */
  _renderRotateBadge(cx, topY, deg, scale) {
    this._clearRotateBadge();
    const layers = this._ensureLayers();
    const badgeW = Math.max(46, 52 * scale);
    const badgeH = Math.max(20, 22 * scale);
    const fontSize = Math.round(Math.max(11, 12 * scale));
    const bx = clamp(cx - badgeW / 2, 6, Math.max(6, this.width - badgeW - 6));
    const by = clamp(topY - badgeH - 10 * scale, 6, Math.max(6, this.height - badgeH - 6));

    const g = createSvgEl("g", { class: "rotate-angle-badge" });
    const bg = createSvgEl("rect", {
      class: "rotate-angle-badge-bg",
      x: bx.toFixed(2),
      y: by.toFixed(2),
      width: badgeW.toFixed(2),
      height: badgeH.toFixed(2),
      rx: (badgeH / 2).toFixed(2),
      ry: (badgeH / 2).toFixed(2),
    });
    const txt = createSvgEl("text", {
      class: "rotate-angle-badge-text",
      x: (bx + badgeW / 2).toFixed(2),
      y: (by + badgeH / 2 + fontSize * 0.35).toFixed(2),
      "font-size": String(fontSize),
    });
    txt.textContent = deg === 0 ? "0°" : `${deg > 0 ? "+" : ""}${deg.toFixed(1)}°`;
    g.appendChild(bg);
    g.appendChild(txt);
    layers._overlay.appendChild(g);
  }

  /** V1.8.1 按三态 arrowMode 判断单条批注是否显示曲线引导线（默认 selected 一次仅显示选中那 1 条） */
  _shouldShowArrowForAnnotation(annOrId) {
    const mode = normalizeArrowMode(this.arrowMode, this.showArrows);
    if (mode === "none") return false;
    if (mode === "all") return true;
    const annId = typeof annOrId === "string" ? annOrId : annOrId?.id;
    return Boolean(annId && this.primarySelectedId && annId === this.primarySelectedId);
  }

  /** V1.5.0 计算单条拖动时的磁吸对齐位置并渲染纤细青灰虚线参考线（Alt 键可临时跳过） */
  _applySnapAndRenderGuides(ds, rawX, rawY, altKey) {
    this._clearAlignGuides();
    if (altKey || !this.lastState) {
      return { x: rawX, y: rawY };
    }

    const SNAP_THRESHOLD = 0.008;
    const boxW = ds.visualNormW || ds.originBox.w;
    const boxH = ds.visualNormH || ds.originBox.h;
    const myXs = [
      { value: rawX, offset: 0 },
      { value: rawX + boxW / 2, offset: boxW / 2 },
      { value: rawX + boxW, offset: boxW },
    ];
    const myYs = [
      { value: rawY, offset: 0 },
      { value: rawY + boxH / 2, offset: boxH / 2 },
      { value: rawY + boxH, offset: boxH },
    ];

    let bestDx = Infinity;
    let snappedX = rawX;
    let guideX = null;

    let bestDy = Infinity;
    let snappedY = rawY;
    let guideY = null;

    const visibleLayers = this.lastState.visibleLayers || {};
    const anns = this.lastState.annotations || [];

    for (const other of anns) {
      if (!other || other.id === ds.id) continue;
      if (other.visible === false || visibleLayers[other.category] === false) continue;

      const otherLayout = layoutWrappedText(other, this.width, this.height, this.fontFamily);
      const ox = other.box.x;
      const oy = other.box.y;
      const ow = otherLayout.boxW / this.width;
      const oh = otherLayout.boxH / this.height;

      const otherXs = [ox, ox + ow / 2, ox + ow];
      for (const mx of myXs) {
        for (const tx of otherXs) {
          const diff = Math.abs(mx.value - tx);
          if (diff <= SNAP_THRESHOLD && diff < bestDx) {
            bestDx = diff;
            snappedX = clamp(tx - mx.offset, -0.55, 1.62);
            guideX = {
              x: tx,
              y1: Math.min(rawY, oy) - 0.02,
              y2: Math.max(rawY + boxH, oy + oh) + 0.02,
            };
          }
        }
      }

      const otherYs = [oy, oy + oh / 2, oy + oh];
      for (const my of myYs) {
        for (const ty of otherYs) {
          const diff = Math.abs(my.value - ty);
          if (diff <= SNAP_THRESHOLD && diff < bestDy) {
            bestDy = diff;
            snappedY = clamp(ty - my.offset, -0.1, 1.08);
            guideY = {
              y: ty,
              x1: Math.min(rawX, ox) - 0.02,
              x2: Math.max(rawX + boxW, ox + ow) + 0.02,
            };
          }
        }
      }
    }

    if (guideX || guideY) {
      const layers = this._ensureLayers();
      const dash = `${(5 * ds.scale).toFixed(1)} ${(4 * ds.scale).toFixed(1)}`;
      const strokeW = Math.max(1.1, 1.3 * ds.scale).toFixed(2);
      if (guideX) {
        const line = createSvgEl("line", {
          class: "align-guide-line",
          x1: (guideX.x * this.width).toFixed(2),
          y1: (clamp(guideX.y1, -0.1, 1.1) * this.height).toFixed(2),
          x2: (guideX.x * this.width).toFixed(2),
          y2: (clamp(guideX.y2, -0.1, 1.1) * this.height).toFixed(2),
          "stroke-width": strokeW,
          "stroke-dasharray": dash,
        });
        layers._overlay.appendChild(line);
      }
      if (guideY) {
        const line = createSvgEl("line", {
          class: "align-guide-line",
          x1: (clamp(guideY.x1, -0.58, 1.68) * this.width).toFixed(2),
          y1: (guideY.y * this.height).toFixed(2),
          x2: (clamp(guideY.x2, -0.58, 1.68) * this.width).toFixed(2),
          y2: (guideY.y * this.height).toFixed(2),
          "stroke-width": strokeW,
          "stroke-dasharray": dash,
        });
        layers._overlay.appendChild(line);
      }
    }

    return { x: snappedX, y: snappedY };
  }

  /** 清理所有呼吸脉冲定位光环与计时器，防止 DOM 泄漏 */
  _clearPulseRings() {
    if (this._pulseTimer) {
      clearTimeout(this._pulseTimer);
      this._pulseTimer = null;
    }
    const overlay = this.svg.querySelector('g[data-overlay="interaction"]');
    if (overlay) {
      overlay.querySelectorAll(".annotation-pulse-ring").forEach((el) => el.remove());
    }
  }

  /**
   * V1.4.0 点击右侧列表后，在对应批注锚点与文字区渲染柔和呼吸脉冲光环（1.05s 后自动清理）
   */
  pulseHighlightAnnotation(id) {
    if (!id || !this.lastState) return;
    const ann = (this.lastState.annotations || []).find((a) => a.id === id);
    if (!ann) return;

    this._clearPulseRings();
    const layers = this._ensureLayers();
    const scale = getRenderScale(this.width, this.height);
    const pad = 8 * scale;

    // 1. 锚点区域呼吸脉冲环
    const ax = ann.anchor.x * this.width - pad;
    const ay = ann.anchor.y * this.height - pad;
    const aw = ann.anchor.w * this.width + pad * 2;
    const ah = ann.anchor.h * this.height + pad * 2;
    const anchorRing = createSvgEl("rect", {
      class: "annotation-pulse-ring",
      x: ax.toFixed(2),
      y: ay.toFixed(2),
      width: aw.toFixed(2),
      height: ah.toFixed(2),
      rx: (8 * scale).toFixed(2),
      ry: (8 * scale).toFixed(2),
      stroke: ann.color,
      "stroke-width": Math.max(3, 3.6 * scale).toFixed(2),
    });
    layers._overlay.appendChild(anchorRing);

    // 2. 批注文字区同步呼吸脉冲环
    const layout = layoutWrappedText(ann, this.width, this.height, this.fontFamily);
    const boxRing = createSvgEl("rect", {
      class: "annotation-pulse-ring",
      x: (layout.boxX - pad * 0.7).toFixed(2),
      y: (layout.boxY - pad * 0.7).toFixed(2),
      width: (layout.boxW + pad * 1.4).toFixed(2),
      height: (layout.boxH + pad * 1.4).toFixed(2),
      rx: (layout.cornerRadius + 4 * scale).toFixed(2),
      ry: (layout.cornerRadius + 4 * scale).toFixed(2),
      stroke: ann.color,
      "stroke-width": Math.max(2.6, 3.0 * scale).toFixed(2),
    });
    layers._overlay.appendChild(boxRing);

    this._pulseTimer = setTimeout(() => {
      this._clearPulseRings();
    }, 1100);
  }

  /** 确保 4 个独立颜色图层与顶部临时交互层按固定顺序存在 */
  _ensureLayers() {
    const layers = {};
    for (const cat of CATEGORY_ORDER) {
      let g = this.svg.querySelector(`g[data-layer="${cat}"]`);
      if (!g) {
        g = createSvgEl("g", { "data-layer": cat });
        this.svg.appendChild(g);
      }
      layers[cat] = g;
    }
    let overlay = this.svg.querySelector('g[data-overlay="interaction"]');
    if (!overlay) {
      overlay = createSvgEl("g", { "data-overlay": "interaction" });
      this.svg.appendChild(overlay);
    }
    layers._overlay = overlay;
    return layers;
  }

  /** 将客户端屏幕坐标转换为 SVG 原始像素坐标（精确兼容任意 CSS 缩放） */
  _clientToSvgPoint(clientX, clientY) {
    const ctm = this.svg.getScreenCTM();
    if (!ctm) return { x: 0, y: 0 };
    const pt = this.svg.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const local = pt.matrixTransform(ctm.inverse());
    return { x: local.x, y: local.y };
  }

  /**
   * V1.9.0 前端真像素级图外防碰撞护盾：
   * 用 layoutWrappedText 精确测量每条可见图外批注的真实像素高度，分别对左栏与右栏自上而下推挤，
   * 保证无论图多扁、连点几次 A+、换字体或改长文字，左右图外批注 100% 物理零重叠！
   */
  _resolveOutsideCollisions(state, scale) {
    const anns = Array.isArray(state?.annotations) ? state.annotations : [];
    if (anns.length < 2 || state.compareOriginal) return;

    const minGapPx = Math.max(14, 15 * scale);
    const leftCol = [];
    const rightCol = [];

    for (const ann of anns) {
      if (!ann || ann.visible === false) continue;
      if (state.visibleLayers?.[ann.category] === false) continue;
      const bx = Number(ann.box?.x ?? 0);
      const bw = Number(ann.box?.w ?? 0.25);
      if (bx >= 0.96) {
        rightCol.push(ann);
      } else if (bx + bw <= 0.04 || bx < -0.02) {
        leftCol.push(ann);
      }
    }

    const resolveColumn = (colAnns) => {
      if (colAnns.length < 2) return;
      colAnns.sort((a, b) => a.box.y - b.box.y);

      let prevBottomPx = -Infinity;
      for (const ann of colAnns) {
        const layout = layoutWrappedText(ann, this.width, this.height, this.fontFamily);
        let topPx = ann.box.y * this.height;
        const realNormH = clamp(layout.boxH / this.height, 0.025, 1.35);
        let moved = false;

        if (prevBottomPx > -Infinity && topPx < prevBottomPx + minGapPx) {
          topPx = prevBottomPx + minGapPx;
          const nextY = clamp(topPx / this.height, -0.25, 2.45);
          if (Math.abs(nextY - ann.box.y) > 1e-4) {
            ann.box.y = nextY;
            moved = true;
          }
          topPx = ann.box.y * this.height;
        }

        if (Math.abs(realNormH - ann.box.h) > 0.005) {
          ann.box.h = realNormH;
        }
        if (moved) {
          ann.strokes = rebuildArrowStrokes(ann.strokes, ann.box, ann.anchor, ann.id);
        }
        prevBottomPx = topPx + layout.boxH;
      }
    };

    resolveColumn(rightCol);
    resolveColumn(leftCol);
  }

  /** 完整同步渲染全部四色图层（批注 + 自由手绘笔迹） */
  render(state) {
    if (!state.image) return;
    this.lastState = state;
    this.cancelActiveInteraction();

    this.width = state.image.width || 1000;
    this.height = state.image.height || 1000;
    this.isDarkBg = Boolean(state.image.isDarkBg);
    this.fontFamily = getFontFamilyByPreset(state.fontPreset);
    this.showArrows = Boolean(state.showArrows);
    this.arrowMode = normalizeArrowMode(state.arrowMode, this.showArrows);
    this.primarySelectedId = state.selectedId || null;
    this.clozeMode = Boolean(state.clozeMode);
    this.revealedClozeSet = new Set(state.revealedClozeIds || []);
    this.syncToolState(state);
    this.svg.setAttribute("viewBox", `0 0 ${this.width} ${this.height}`);

    const layers = this._ensureLayers();
    for (const cat of CATEGORY_ORDER) {
      const layerEl = layers[cat];
      const layerVisible = !state.compareOriginal && state.visibleLayers[cat] !== false;
      layerEl.style.display = layerVisible ? "" : "none";
      layerEl.replaceChildren();
    }
    layers._overlay.replaceChildren();

    const scale = getRenderScale(this.width, this.height);
    // V1.9.0 绘制前先执行真像素防碰撞护盾，确保左右图外批注物理 100% 零重叠
    this._resolveOutsideCollisions(state, scale);

    // 1. 先在各色图层绘制自由手绘荧光笔与钢笔笔迹
    const freehandList = Array.isArray(state.freehandStrokes) ? state.freehandStrokes : [];
    for (const fh of freehandList) {
      const targetLayer = layers[fh.category] || layers.correction;
      const fhEl = this._buildFreehandElement(fh, scale);
      if (fhEl) targetLayer.appendChild(fhEl);
    }

    const selIds =
      Array.isArray(state.selectedIds) && state.selectedIds.length > 0
        ? state.selectedIds
        : state.selectedId
          ? [state.selectedId]
          : [];
    this.selectedIds = new Set(selIds);
    const isMulti = this.selectedIds.size >= 2;

    // 2. 绘制四色结构化批注（挖空模式下对未揭晓项覆盖磨砂暖纸遮罩并隐藏答案防剧透）
    for (const ann of state.annotations) {
      const targetLayer = layers[ann.category] || layers.supplement;
      if (this.clozeMode && ann.visible !== false && !this.revealedClozeSet.has(ann.id)) {
        const maskEl = this._buildClozeMaskGroup(ann, scale, state.categories);
        targetLayer.appendChild(maskEl);
      } else {
        const isSelected = !this.clozeMode && this.selectedIds.has(ann.id);
        const itemGroup = this._buildAnnotationGroup(ann, isSelected, isMulti, scale);
        if (this.clozeMode) {
          itemGroup.classList.add("is-cloze-revealed");
        }
        if (this.editingInlineId && ann.id === this.editingInlineId) {
          itemGroup.classList.add("is-inline-editing");
        }
        targetLayer.appendChild(itemGroup);
      }
    }
  }

  /** V1.8.0 构建词级精准挖空自测贴纸（仅遮住核心关键词/可替换词，不盖整行整段笔记） */
  _buildClozeMaskGroup(ann, scale, categories) {
    let targetRect;
    if (ann.cloze_box && typeof ann.cloze_box === "object") {
      targetRect = {
        x: clamp(ann.cloze_box.x, 0.005, 0.96),
        y: clamp(ann.cloze_box.y, 0.005, 0.96),
        w: clamp(ann.cloze_box.w, 0.032, 0.34),
        h: clamp(ann.cloze_box.h, 0.02, 0.12),
      };
    } else {
      // 旧数据兜底：在 anchor 内收紧为一个紧凑词块（绝不盖整行！）
      const tightW = clamp(Math.min(ann.anchor.w, 0.16), 0.05, 0.16);
      const tightH = clamp(Math.min(ann.anchor.h, 0.042), 0.024, 0.042);
      const cx = ann.anchor.x + Math.min(ann.anchor.w * 0.45, tightW * 0.6);
      const cy = ann.anchor.y + ann.anchor.h / 2;
      targetRect = {
        x: clamp(cx - tightW / 2, 0.006, Math.max(0.006, 0.994 - tightW)),
        y: clamp(cy - tightH / 2, 0.006, Math.max(0.006, 0.994 - tightH)),
        w: tightW,
        h: tightH,
      };
    }

    const padX = 0.004;
    const padY = 0.003;
    const nx = clamp(targetRect.x - padX, 0.004, 0.97);
    const ny = clamp(targetRect.y - padY, 0.004, 0.97);
    const nw = clamp(targetRect.w + padX * 2, 0.042, 0.994 - nx);
    const nh = clamp(targetRect.h + padY * 2, 0.024, 0.994 - ny);

    const x = nx * this.width;
    const y = ny * this.height;
    const w = nw * this.width;
    const h = nh * this.height;
    const radius = Math.max(5, 5.5 * scale);
    const shortHint = String(ann.cloze_hint || "").trim() || "点击揭晓";
    const fontSize = Math.round(clamp(Math.min(13 * scale, h * 0.56, (w * 0.86) / Math.max(3, shortHint.length)), 9.5 * scale, 14.5 * scale));

    const g = createSvgEl("g", {
      class: "cloze-mask-group",
      "data-cloze-id": ann.id,
      "data-category": ann.category,
    });

    const rect = createSvgEl("rect", {
      class: "cloze-mask-rect",
      x: x.toFixed(2),
      y: y.toFixed(2),
      width: w.toFixed(2),
      height: h.toFixed(2),
      rx: radius.toFixed(2),
      ry: radius.toFixed(2),
      stroke: ann.color,
      "stroke-width": Math.max(1.4, 1.6 * scale).toFixed(2),
      "stroke-dasharray": `${(5 * scale).toFixed(1)} ${(3.5 * scale).toFixed(1)}`,
    });
    g.appendChild(rect);

    const label = createSvgEl("text", {
      class: "cloze-mask-label",
      x: (x + w / 2).toFixed(2),
      y: (y + h / 2 + fontSize * 0.35).toFixed(2),
      fill: ann.color,
      "font-size": fontSize,
      "text-anchor": "middle",
    });
    label.textContent = shortHint;
    g.appendChild(label);

    // 阻止冒泡，防止触发画布左键拖拽平移
    g.addEventListener("pointerdown", (evt) => {
      evt.stopPropagation();
    });
    g.addEventListener("click", (evt) => {
      evt.stopPropagation();
      if (this.callbacks.onClozeToggle) {
        this.callbacks.onClozeToggle(ann.id);
      }
    });

    return g;
  }

  /** 构建单条自由手绘笔迹节点（V1.9.0 暗底自动切霓虹荧光笔 screen 滤色 + 暗底亮墨钢笔） */
  _buildFreehandElement(fh, scale) {
    if (!Array.isArray(fh.points) || fh.points.length < 2) return null;
    if (fh.tool === "highlighter") {
      const d = pointsToSmoothPath(fh.points, this.width, this.height);
      if (!d) return null;
      const hl = resolveHighlighterStyle(fh.color, fh.category, this.isDarkBg, fh.colorKey);
      const attrs = {
        class: `freehand-stroke-item freehand-highlighter-path${this.isDarkBg ? " is-dark-screen" : ""}`,
        "data-freehand-id": fh.id,
        d,
        stroke: hl.color,
        "stroke-width": Math.max(12, (fh.width || 24) * scale).toFixed(2),
        "stroke-opacity": hl.opacity,
      };
      if (hl.glow) {
        attrs.style = `filter: drop-shadow(0 0 4px ${hl.color});`;
      }
      return createSvgEl("path", attrs);
    }

    const penColor = resolveMarkStrokeColor(fh.color, fh.category, this.isDarkBg, fh.colorKey);
    const pixelPts = normalizedToPixelPoints(fh.points, this.width, this.height);
    const d = buildCalligraphyPolygonPath(pixelPts, getStrokeWidthPx(fh, scale));
    if (!d) return null;
    return createSvgEl("path", {
      class: "freehand-stroke-item freehand-pen-path",
      "data-freehand-id": fh.id,
      d,
      fill: penColor,
      "fill-opacity": fh.opacity ?? 0.94,
      stroke: "none",
    });
  }

  /**
   * 仅更新单选或多选态高亮，不重建 SVG DOM 节点；
   * V1.8.1 在默认 "selected" 点选单箭头模式下，同步立即刷新全部批注的引导线显隐（一次只亮 1 条，取消选中 0 条！）
   */
  updateSelection(selectedIdsOrId, primarySelectedId = undefined) {
    const selList = Array.isArray(selectedIdsOrId)
      ? selectedIdsOrId.filter(Boolean)
      : selectedIdsOrId
        ? [selectedIdsOrId]
        : [];
    const selSet = new Set(selList);
    this.selectedIds = selSet;
    this.primarySelectedId =
      primarySelectedId !== undefined
        ? primarySelectedId || null
        : selList.length > 0
          ? selList[selList.length - 1]
          : null;
    const isMulti = selSet.size >= 2;

    const scale = getRenderScale(this.width, this.height);
    const annById = new Map((this.lastState?.annotations || []).map((a) => [a.id, a]));
    const mode = normalizeArrowMode(this.arrowMode, this.showArrows);
    const items = this.svg.querySelectorAll(".annotation-item");
    for (const itemEl of items) {
      const id = itemEl.getAttribute("data-id");
      const isSelected = Boolean(id) && selSet.has(id);
      itemEl.classList.toggle("is-selected", isSelected);
      itemEl.classList.toggle("is-multi-selected", isSelected && isMulti);
      const bgRect = itemEl.querySelector(".annotation-box-bg");
      if (bgRect) {
        if (isSelected) {
          const color = itemEl.getAttribute("data-color") || "#3D5A58";
          bgRect.setAttribute("stroke", color);
          bgRect.setAttribute("stroke-width", Math.max(1.5, 1.7 * scale).toFixed(2));
          bgRect.setAttribute("stroke-dasharray", `${(6 * scale).toFixed(1)} ${(4 * scale).toFixed(1)}`);
        } else {
          // 未选中时彻底恢复透明无框状态
          bgRect.removeAttribute("stroke");
          bgRect.removeAttribute("stroke-width");
          bgRect.removeAttribute("stroke-dasharray");
        }
      }

      // 关键联动：selected 模式下点选或取消选中时，立即同步刷新各条批注引导线，绝不残留旧箭头
      if (mode === "selected" && id && annById.has(id)) {
        const strokesGroup = itemEl.querySelector(".annotation-strokes");
        const ann = annById.get(id);
        if (strokesGroup && ann) {
          const markColor = resolveMarkStrokeColor(ann.color, ann.category, this.isDarkBg);
          this._populateStrokesGroup(
            strokesGroup,
            ann.strokes,
            markColor,
            scale,
            this._shouldShowArrowForAnnotation(ann)
          );
        }
      }
    }
  }

  /** 按批注 ID 从当前已挂载的 SVG 树中查找最新元素句柄 */
  _findMountedItemElements(id) {
    const items = this.svg.querySelectorAll(".annotation-item");
    for (const itemEl of items) {
      if (itemEl.getAttribute("data-id") === id) {
        return {
          groupEl: itemEl,
          strokesGroupEl: itemEl.querySelector(".annotation-strokes"),
          anchorEditorEl: itemEl.querySelector(".annotation-anchor-editor"),
          textGroupEl: itemEl.querySelector(".annotation-text-group"),
        };
      }
    }
    return null;
  }

  /** 同步锚点编辑虚线框与 4 角圆形缩放控制柄的位置 */
  _syncAnchorEditorGeometry(anchorEditorEl, anchor, scale) {
    if (!anchorEditorEl) return;
    const x = anchor.x * this.width;
    const y = anchor.y * this.height;
    const w = anchor.w * this.width;
    const h = anchor.h * this.height;

    const anchorBox = anchorEditorEl.querySelector(".annotation-anchor-box");
    if (anchorBox) {
      anchorBox.setAttribute("x", x.toFixed(2));
      anchorBox.setAttribute("y", y.toFixed(2));
      anchorBox.setAttribute("width", w.toFixed(2));
      anchorBox.setAttribute("height", h.toFixed(2));
      anchorBox.setAttribute("rx", (4 * scale).toFixed(2));
      anchorBox.setAttribute("ry", (4 * scale).toFixed(2));
    }

    const handleCoords = {
      nw: [x, y],
      ne: [x + w, y],
      sw: [x, y + h],
      se: [x + w, y + h],
    };
    const handleRadius = Math.max(5.5, 6.0 * scale);
    for (const [name, [cx, cy]] of Object.entries(handleCoords)) {
      const circle = anchorEditorEl.querySelector(`.anchor-handle[data-handle="${name}"]`);
      if (circle) {
        circle.setAttribute("cx", cx.toFixed(2));
        circle.setAttribute("cy", cy.toFixed(2));
        circle.setAttribute("r", handleRadius.toFixed(2));
      }
    }
  }

  /** 同步文字组内部的紧贴热区框、折行 <tspan> 与右侧宽度拉伸柄几何 */
  _syncTextGroupLayout(textGroupEl, ann, scale) {
    if (!textGroupEl) return null;
    const layout = layoutWrappedText(ann, this.width, this.height, this.fontFamily);
    textGroupEl.setAttribute(
      "transform",
      `rotate(${ann.rotation || 0} ${layout.cx.toFixed(2)} ${layout.cy.toFixed(2)})`
    );

    const bgRect = textGroupEl.querySelector(".annotation-box-bg");
    if (bgRect) {
      bgRect.setAttribute("x", layout.boxX.toFixed(2));
      bgRect.setAttribute("y", layout.boxY.toFixed(2));
      bgRect.setAttribute("width", layout.boxW.toFixed(2));
      bgRect.setAttribute("height", layout.boxH.toFixed(2));
      bgRect.setAttribute("rx", layout.cornerRadius.toFixed(2));
      bgRect.setAttribute("ry", layout.cornerRadius.toFixed(2));
    }

    const textEl = textGroupEl.querySelector(".annotation-text-label");
    if (textEl) {
      textEl.setAttribute("x", (layout.boxX + layout.padX).toFixed(2));
      textEl.setAttribute("y", (layout.boxY + layout.padY + layout.fontSize * 0.86).toFixed(2));
      textEl.setAttribute("font-size", String(layout.fontSize));
      textEl.setAttribute("font-family", layout.fontFamily);
      textEl.replaceChildren();
      layout.lines.forEach((line, index) => {
        const tspan = createSvgEl("tspan", {
          x: (layout.boxX + layout.padX).toFixed(2),
          dy: index === 0 ? "0" : layout.lineHeight.toFixed(2),
        });
        tspan.textContent = line || " ";
        textEl.appendChild(tspan);
      });
    }

    // V1.8.0 右下角精致 L 型直角抓手几何同步（取代呆板右侧竖条）
    const cornerHandle = textGroupEl.querySelector(".box-corner-handle");
    if (cornerHandle) {
      const arm = Math.max(9.5, 11.5 * scale);
      const r = Math.max(3, 3.6 * scale);
      const rx = layout.boxX + layout.boxW + 1.5 * scale;
      const ry = layout.boxY + layout.boxH + 1.5 * scale;
      const d = `M ${rx.toFixed(2)} ${(ry - arm).toFixed(2)} L ${rx.toFixed(2)} ${(ry - r).toFixed(2)} Q ${rx.toFixed(2)} ${ry.toFixed(2)} ${(rx - r).toFixed(2)} ${ry.toFixed(2)} L ${(rx - arm).toFixed(2)} ${ry.toFixed(2)}`;
      cornerHandle.setAttribute("d", d);
      cornerHandle.setAttribute("stroke-width", Math.max(2.6, 3.1 * scale).toFixed(2));
    }
    const cornerHit = textGroupEl.querySelector(".box-corner-hit");
    if (cornerHit) {
      const hitSize = Math.max(18, 22 * scale);
      const rx = layout.boxX + layout.boxW + 2 * scale;
      const ry = layout.boxY + layout.boxH + 2 * scale;
      cornerHit.setAttribute("x", (rx - hitSize * 0.72).toFixed(2));
      cornerHit.setAttribute("y", (ry - hitSize * 0.72).toFixed(2));
      cornerHit.setAttribute("width", hitSize.toFixed(2));
      cornerHit.setAttribute("height", hitSize.toFixed(2));
    }

    // V1.5.0 顶部中央磁吸旋转短竖线与圆形旋转手柄几何同步
    const stemLen = Math.max(15, 18 * scale);
    const rotateCx = layout.boxX + layout.boxW / 2;
    const rotateCy = layout.boxY - stemLen;
    const rotateStem = textGroupEl.querySelector(".box-rotate-stem");
    if (rotateStem) {
      rotateStem.setAttribute("x1", rotateCx.toFixed(2));
      rotateStem.setAttribute("y1", layout.boxY.toFixed(2));
      rotateStem.setAttribute("x2", rotateCx.toFixed(2));
      rotateStem.setAttribute("y2", rotateCy.toFixed(2));
    }
    const rotateHandle = textGroupEl.querySelector(".box-rotate-handle");
    if (rotateHandle) {
      rotateHandle.setAttribute("cx", rotateCx.toFixed(2));
      rotateHandle.setAttribute("cy", rotateCy.toFixed(2));
      rotateHandle.setAttribute("r", Math.max(5.0, 5.6 * scale).toFixed(2));
    }

    return layout;
  }

  /** 构建单条批注对应的 SVG <g> 节点 */
  _buildAnnotationGroup(ann, isSelected, isMulti, scale) {
    const group = createSvgEl("g", {
      class: `annotation-item${isSelected ? " is-selected" : ""}${isSelected && isMulti ? " is-multi-selected" : ""}${ann.visible === false ? " is-hidden-item" : ""}`,
      "data-id": ann.id,
      "data-category": ann.category,
      "data-color": ann.color,
    });

    // 1. 手绘笔迹层（暗底原图上的红圈/下划线/波浪自动提亮为高对比暗底亮色，图外文字保持深墨水色）
    const markColor = resolveMarkStrokeColor(ann.color, ann.category, this.isDarkBg);
    const strokesGroup = createSvgEl("g", {
      class: "annotation-strokes",
      style: `color:${markColor};`,
    });
    this._populateStrokesGroup(
      strokesGroup,
      ann.strokes,
      markColor,
      scale,
      this._shouldShowArrowForAnnotation(ann)
    );
    group.appendChild(strokesGroup);

    // 2. 选中态锚点可编辑框（支持平移与 4 角缩放，未选中时由 CSS 隐藏）
    const anchorEditor = createSvgEl("g", { class: "annotation-anchor-editor" });
    const anchorBox = createSvgEl("rect", {
      class: "annotation-anchor-box",
      stroke: ann.color,
      "stroke-width": Math.max(1.5, 1.7 * scale).toFixed(2),
      "stroke-dasharray": `${(5 * scale).toFixed(1)} ${(3.5 * scale).toFixed(1)}`,
    });
    anchorEditor.appendChild(anchorBox);

    const handleNames = ["nw", "ne", "sw", "se"];
    const handleEls = {};
    for (const handleName of handleNames) {
      const handleCircle = createSvgEl("circle", {
        class: "anchor-handle",
        "data-handle": handleName,
        stroke: ann.color,
        "stroke-width": Math.max(1.6, 1.8 * scale).toFixed(2),
      });
      anchorEditor.appendChild(handleCircle);
      handleEls[handleName] = handleCircle;
    }
    this._syncAnchorEditorGeometry(anchorEditor, ann.anchor, scale);
    group.appendChild(anchorEditor);

    // 3. 手写批注文字块（严格紧贴实际文字热区 + 选中态右侧宽度拉伸柄）
    const textGroup = createSvgEl("g", { class: "annotation-text-group" });

    const bgRect = createSvgEl("rect", { class: "annotation-box-bg" });
    if (isSelected) {
      bgRect.setAttribute("stroke", ann.color);
      bgRect.setAttribute("stroke-width", Math.max(1.5, 1.7 * scale).toFixed(2));
      bgRect.setAttribute("stroke-dasharray", `${(6 * scale).toFixed(1)} ${(4 * scale).toFixed(1)}`);
    }
    textGroup.appendChild(bgRect);

    const textFillColor =
      this.isDarkBg && !isAnnotationOutsideImage(ann.box)
        ? resolveMarkStrokeColor(ann.color, ann.category, true)
        : ann.color;
    const textEl = createSvgEl("text", {
      class: "annotation-text-label",
      fill: textFillColor,
    });
    textGroup.appendChild(textEl);

    // V1.8.0 右下角精致 L 型直角抓手（取代呆板右侧竖条，支持同时调宽与联动字号，双挂 box-resize-handle 兼容）
    const boxCornerVisual = createSvgEl("path", {
      class: "box-resize-handle box-corner-handle",
      stroke: ann.color,
      fill: "none",
    });
    textGroup.appendChild(boxCornerVisual);

    const boxCornerHit = createSvgEl("rect", {
      class: "box-corner-hit",
      fill: "transparent",
    });
    textGroup.appendChild(boxCornerHit);

    // V1.5.0 文字框正上方磁吸旋转短竖线与圆形旋转手柄（仅单选态由 CSS 显示）
    const boxRotateStem = createSvgEl("line", {
      class: "box-rotate-stem",
      stroke: ann.color,
      "stroke-width": Math.max(1.3, 1.5 * scale).toFixed(2),
    });
    textGroup.appendChild(boxRotateStem);

    const boxRotateHandle = createSvgEl("circle", {
      class: "box-rotate-handle",
      stroke: ann.color,
      "stroke-width": Math.max(1.6, 1.8 * scale).toFixed(2),
    });
    textGroup.appendChild(boxRotateHandle);

    this._syncTextGroupLayout(textGroup, ann, scale);
    group.appendChild(textGroup);

    // 悬停同色联动高亮：无箭头时悬停文字即可让对应原图标记轻柔提亮
    group.addEventListener("pointerenter", () => {
      if (this.activeTool !== "select" || this.isPanning) return;
      group.classList.add("is-hovered");
    });
    group.addEventListener("pointerleave", () => {
      group.classList.remove("is-hovered");
    });

    // 仅在选择模式下响应批注选中（多选点击子元素时由子元素自行决定是否保持多选组）
    group.addEventListener("pointerdown", (evt) => {
      if (this.isPanning || this.activeTool !== "select") return;
      evt.stopPropagation();
      if (this.clozeMode) return;
      if (evt.shiftKey) {
        if (this.callbacks.onSelect) {
          this.callbacks.onSelect(ann.id, { shiftKey: true });
        }
        return;
      }
      if (this.selectedIds.size >= 2 && this.selectedIds.has(ann.id)) {
        return;
      }
      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id, { shiftKey: false });
      }
    });

    group.addEventListener("click", (evt) => {
      if (!this.clozeMode || this.isPanning) return;
      evt.stopPropagation();
      if (this.callbacks.onClozeToggle) {
        this.callbacks.onClozeToggle(ann.id);
      }
    });

    // 拖动锚点虚线框：实时平移锚点并重绘手绘标记与引导箭头
    anchorBox.addEventListener("pointerdown", (evt) => {
      if (evt.button !== 0 || this.isPanning || this.activeTool !== "select") return;
      evt.stopPropagation();
      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id);
      }

      const mounted = this._findMountedItemElements(ann.id);
      const startSvgPt = this._clientToSvgPoint(evt.clientX, evt.clientY);
      this.interaction = {
        mode: "move-anchor",
        id: ann.id,
        annSnapshot: {
          ...ann,
          box: { ...ann.box },
          anchor: { ...ann.anchor },
          strokes: ann.strokes,
        },
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        startSvgPt,
        originAnchor: { ...ann.anchor },
        currentAnchor: { ...ann.anchor },
        currentStrokes: ann.strokes,
        moved: false,
        groupEl: mounted?.groupEl || group,
        strokesGroupEl: mounted?.strokesGroupEl || strokesGroup,
        anchorEditorEl: mounted?.anchorEditorEl || anchorEditor,
        textGroupEl: mounted?.textGroupEl || textGroup,
        scale,
      };
    });

    // 拖动 4 角圆形控制柄：实时缩放锚点尺寸并重绘手绘标记与引导箭头
    for (const handleName of handleNames) {
      handleEls[handleName].addEventListener("pointerdown", (evt) => {
        if (evt.button !== 0 || this.isPanning || this.activeTool !== "select") return;
        evt.stopPropagation();
        if (this.callbacks.onSelect) {
          this.callbacks.onSelect(ann.id);
        }

        const mounted = this._findMountedItemElements(ann.id);
        const startSvgPt = this._clientToSvgPoint(evt.clientX, evt.clientY);
        this.interaction = {
          mode: "resize-anchor",
          handle: handleName,
          id: ann.id,
          annSnapshot: {
            ...ann,
            box: { ...ann.box },
            anchor: { ...ann.anchor },
            strokes: ann.strokes,
          },
          startClientX: evt.clientX,
          startClientY: evt.clientY,
          startSvgPt,
          originAnchor: { ...ann.anchor },
          currentAnchor: { ...ann.anchor },
          currentStrokes: ann.strokes,
          moved: false,
          groupEl: mounted?.groupEl || group,
          strokesGroupEl: mounted?.strokesGroupEl || strokesGroup,
          anchorEditorEl: mounted?.anchorEditorEl || anchorEditor,
          textGroupEl: mounted?.textGroupEl || textGroup,
          scale,
        };
      });
    }

    // V1.8.0 按住右下角 L 型角标：水平实时调宽折行，明显垂直拖拽时顺滑联动字号（14~36px）
    const startCornerResize = (evt) => {
      if (evt.button !== 0 || this.isPanning || this.activeTool !== "select" || this.clozeMode) return;
      evt.stopPropagation();
      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id, { shiftKey: false });
      }

      const mounted = this._findMountedItemElements(ann.id);
      const startSvgPt = this._clientToSvgPoint(evt.clientX, evt.clientY);
      this.interaction = {
        mode: "resize-box",
        id: ann.id,
        annSnapshot: {
          ...ann,
          box: { ...ann.box },
          anchor: { ...ann.anchor },
          strokes: ann.strokes,
        },
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        startSvgPt,
        originBox: { ...ann.box },
        originFontSize: ann.font_size || DEFAULT_FONT_SIZE,
        currentBox: { ...ann.box },
        currentFontSize: ann.font_size || DEFAULT_FONT_SIZE,
        currentStrokes: ann.strokes,
        moved: false,
        groupEl: mounted?.groupEl || group,
        strokesGroupEl: mounted?.strokesGroupEl || strokesGroup,
        textGroupEl: mounted?.textGroupEl || textGroup,
        scale,
      };
    };
    boxCornerVisual.addEventListener("pointerdown", startCornerResize);
    boxCornerHit.addEventListener("pointerdown", startCornerResize);

    // V1.5.0 按住顶部旋转小手柄：围绕文字框中心实时旋转（-8° ~ +8°，|deg|<=0.7° 磁吸回正 0°）
    boxRotateHandle.addEventListener("pointerdown", (evt) => {
      if (evt.button !== 0 || this.isPanning || this.activeTool !== "select" || this.clozeMode) {
        return;
      }
      evt.stopPropagation();
      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id, { shiftKey: false });
      }

      const mounted = this._findMountedItemElements(ann.id);
      const startSvgPt = this._clientToSvgPoint(evt.clientX, evt.clientY);
      const layout = layoutWrappedText(ann, this.width, this.height, this.fontFamily);
      const startAngle = Math.atan2(startSvgPt.y - layout.cy, startSvgPt.x - layout.cx);

      this.interaction = {
        mode: "rotate-box",
        id: ann.id,
        annSnapshot: {
          ...ann,
          box: { ...ann.box },
          anchor: { ...ann.anchor },
        },
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        startSvgPt,
        centerX: layout.cx,
        centerY: layout.cy,
        badgeTopY: layout.boxY - Math.max(15, 18 * scale),
        startAngle,
        originRotation: ann.rotation || 0,
        currentRotation: ann.rotation || 0,
        moved: false,
        textGroupEl: mounted?.textGroupEl || textGroup,
        scale,
      };
    });

    // 仅在文字块上按住可拖拽移动位置（支持 Shift 多选及已多选成组平滑平移）
    textGroup.addEventListener("pointerdown", (evt) => {
      if (evt.button !== 0 || this.isPanning || this.activeTool !== "select" || this.clozeMode) {
        return;
      }
      evt.stopPropagation();

      if (evt.shiftKey) {
        if (this.callbacks.onSelect) {
          this.callbacks.onSelect(ann.id, { shiftKey: true });
        }
        return;
      }

      const startSvgPt = this._clientToSvgPoint(evt.clientX, evt.clientY);

      // 多选态下按住组内任意批注：保留多选集合并启动整组同步拖拽
      if (this.selectedIds.size >= 2 && this.selectedIds.has(ann.id) && this.lastState) {
        const items = [];
        for (const candidate of this.lastState.annotations || []) {
          if (!this.selectedIds.has(candidate.id)) continue;
          const mounted = this._findMountedItemElements(candidate.id);
          if (!mounted?.textGroupEl) continue;
          items.push({
            id: candidate.id,
            annSnapshot: {
              ...candidate,
              box: { ...candidate.box },
              anchor: { ...candidate.anchor },
              strokes: candidate.strokes,
            },
            originBox: { ...candidate.box },
            currentBox: { ...candidate.box },
            currentStrokes: candidate.strokes,
            originLayout: layoutWrappedText(candidate, this.width, this.height, this.fontFamily),
            textGroupEl: mounted.textGroupEl,
            strokesGroupEl: mounted.strokesGroupEl,
          });
        }
        if (items.length >= 2) {
          this.interaction = {
            mode: "batch-move-box",
            id: ann.id,
            items,
            startClientX: evt.clientX,
            startClientY: evt.clientY,
            startSvgPt,
            moved: false,
            scale,
          };
          return;
        }
      }

      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id, { shiftKey: false });
      }

      const mounted = this._findMountedItemElements(ann.id);
      const originLayout = layoutWrappedText(ann, this.width, this.height, this.fontFamily);
      this.interaction = {
        mode: "move-box",
        id: ann.id,
        annSnapshot: {
          ...ann,
          box: { ...ann.box },
          anchor: { ...ann.anchor },
          strokes: ann.strokes,
        },
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        startSvgPt,
        originBox: { ...ann.box },
        currentBox: { ...ann.box },
        currentStrokes: ann.strokes,
        originLayout,
        visualNormW: originLayout.boxW / this.width,
        visualNormH: originLayout.boxH / this.height,
        moved: false,
        groupEl: mounted?.groupEl || group,
        strokesGroupEl: mounted?.strokesGroupEl || strokesGroup,
        textGroupEl: mounted?.textGroupEl || textGroup,
        scale,
      };
    });

    // V3.0 画布右键快捷菜单（仅非挖空自测模式）
    textGroup.addEventListener("contextmenu", (evt) => {
      if (this.clozeMode) return;
      evt.preventDefault();
      evt.stopPropagation();
      if (this.callbacks.onSelect) {
        this.callbacks.onSelect(ann.id, { shiftKey: false });
      }
      if (this.callbacks.onContextMenu) {
        this.callbacks.onContextMenu(ann.id, evt.clientX, evt.clientY);
      }
    });

    // 双击文字块进入原位所见即所得快速编辑（仅选择模式且非挖空自测）
    textGroup.addEventListener("dblclick", (evt) => {
      if (this.isPanning || this.activeTool !== "select" || this.clozeMode) return;
      evt.stopPropagation();
      if (this.callbacks.onDoubleClick) {
        const rect = (bgRect || textGroup).getBoundingClientRect();
        this.callbacks.onDoubleClick(ann.id, rect);
      }
    });

    return group;
  }

  /** 将笔迹列表渲染进指定的 <g class="annotation-strokes">（支持按条控制引导线显隐） */
  _populateStrokesGroup(container, strokes, color, scale, showArrowForItem = false) {
    container.replaceChildren();
    if (!Array.isArray(strokes)) return;

    for (const stroke of strokes) {
      if (!Array.isArray(stroke.points) || stroke.points.length < 2) continue;
      if (!showArrowForItem && String(stroke.kind || "").startsWith("arrow")) {
        continue;
      }
      const basePxWidth = getStrokeWidthPx(stroke, scale);
      const opacity = stroke.opacity ?? 0.92;

      if (stroke.taper !== false) {
        const pixelPts = normalizedToPixelPoints(stroke.points, this.width, this.height);
        const polyD = buildCalligraphyPolygonPath(pixelPts, basePxWidth);
        if (polyD) {
          const polyPath = createSvgEl("path", {
            class: "annotation-stroke-polygon",
            "data-kind": stroke.kind || "line",
            d: polyD,
            fill: color,
            "fill-opacity": opacity,
            stroke: "none",
          });
          container.appendChild(polyPath);
          continue;
        }
      }

      const d = pointsToSmoothPath(stroke.points, this.width, this.height);
      if (!d) continue;
      const path = createSvgEl("path", {
        class: "annotation-stroke-path",
        "data-kind": stroke.kind || "line",
        d,
        stroke: color,
        "stroke-width": basePxWidth.toFixed(2),
        "stroke-opacity": opacity,
      });
      container.appendChild(path);
    }
  }

  /** SVG 根级指针按下：统一调度非 select 模式（region / pen / highlighter / eraser） */
  _handleSvgPointerDown(evt) {
    if (evt.button !== 0 || this.isPanning || this.activeTool === "select") return;
    evt.stopPropagation();

    const scale = getRenderScale(this.width, this.height);
    const startPt = this._clientToSvgPoint(evt.clientX, evt.clientY);
    const startNormX = clamp(startPt.x / this.width, 0.005, 0.995);
    const startNormY = clamp(startPt.y / this.height, 0.005, 0.995);
    const layers = this._ensureLayers();

    if (this.activeTool === "region") {
      // V1.6.0 魔术手绘套索圈选：自由套索路径 + 柔和紧致外接框同步提示
      const lassoEl = createSvgEl("path", {
        class: "region-lasso-path",
        d: `M ${(startNormX * this.width).toFixed(2)} ${(startNormY * this.height).toFixed(2)}`,
        "stroke-width": Math.max(2.2, 2.5 * scale).toFixed(2),
        "stroke-dasharray": `${(7 * scale).toFixed(1)} ${(4.5 * scale).toFixed(1)}`,
      });
      const rectEl = createSvgEl("rect", {
        class: "region-select-rect",
        x: (startNormX * this.width).toFixed(2),
        y: (startNormY * this.height).toFixed(2),
        width: "0",
        height: "0",
        "stroke-width": Math.max(1.5, 1.8 * scale).toFixed(2),
        "stroke-dasharray": `${(6 * scale).toFixed(1)} ${(5 * scale).toFixed(1)}`,
      });
      layers._overlay.appendChild(rectEl);
      layers._overlay.appendChild(lassoEl);

      this.interaction = {
        mode: "region",
        startNorm: [startNormX, startNormY],
        lassoPoints: [[startNormX, startNormY]],
        lastPx: [startPt.x, startPt.y],
        currentBox: { x: startNormX, y: startNormY, w: 0, h: 0 },
        tempEl: rectEl,
        tempLassoEl: lassoEl,
        scale,
      };
      return;
    }

    if (this.activeTool === "crop") {
      const rectEl = createSvgEl("rect", {
        class: "crop-select-rect",
        x: (startNormX * this.width).toFixed(2),
        y: (startNormY * this.height).toFixed(2),
        width: "0",
        height: "0",
        "stroke-width": Math.max(2, 2.2 * scale).toFixed(2),
        "stroke-dasharray": `${(8 * scale).toFixed(1)} ${(5 * scale).toFixed(1)}`,
      });
      layers._overlay.appendChild(rectEl);

      this.interaction = {
        mode: "crop",
        startNorm: [startNormX, startNormY],
        currentBox: { x: startNormX, y: startNormY, w: 0, h: 0 },
        tempEl: rectEl,
      };
      return;
    }

    if (this.activeTool === "pen" || this.activeTool === "highlighter") {
      const tool = this.activeTool;
      const isHighlighter = tool === "highlighter";
      const widthSpec = DRAW_WIDTH_LEVELS[this.drawWidthLevel] || DRAW_WIDTH_LEVELS.medium;
      const strokeBaseW = isHighlighter ? widthSpec.highlighter : widthSpec.pen;
      const hlStyle = resolveHighlighterStyle(
        this.drawColor,
        this.drawCategory,
        this.isDarkBg,
        this.drawColorKey
      );
      const penColor = resolveMarkStrokeColor(
        this.drawColor,
        this.drawCategory,
        this.isDarkBg,
        this.drawColorKey
      );
      const previewAttrs = {
        class: isHighlighter
          ? `freehand-highlighter-path${this.isDarkBg ? " is-dark-screen" : ""}`
          : "freehand-pen-path",
        d: "",
        fill: isHighlighter ? "none" : penColor,
        "fill-opacity": isHighlighter ? "0" : "0.94",
        stroke: isHighlighter ? hlStyle.color : "none",
        "stroke-width": isHighlighter ? Math.max(12, strokeBaseW * scale).toFixed(2) : "0",
        "stroke-opacity": isHighlighter ? String(hlStyle.opacity) : "0",
      };
      if (isHighlighter && hlStyle.glow) {
        previewAttrs.style = `filter: drop-shadow(0 0 4px ${hlStyle.color});`;
      }
      const previewEl = createSvgEl("path", previewAttrs);
      layers._overlay.appendChild(previewEl);

      this.interaction = {
        mode: "draw",
        tool,
        category: this.drawCategory,
        colorKey: this.drawColorKey,
        color: this.drawColor,
        width: strokeBaseW,
        opacity: isHighlighter ? hlStyle.opacity : 0.94,
        startNorm: [startNormX, startNormY],
        points: [[startNormX, startNormY]],
        previewPoints: null,
        straightActive: false,
        lastPx: [startPt.x, startPt.y],
        tempEl: previewEl,
        scale,
      };
      return;
    }

    if (this.activeTool === "eraser") {
      this.interaction = {
        mode: "erase",
        erasedIds: new Set(),
        scale,
      };
      this._tryEraseAtPoint(startPt.x, startPt.y, scale);
    }
  }

  /** 在橡皮擦模式下检测并即时隐藏命中的自由笔迹（松手统一入历史栈） */
  _tryEraseAtPoint(px, py, scale) {
    if (!this.interaction || this.interaction.mode !== "erase" || !this.lastState) return;
    const freehandList = this.lastState.freehandStrokes || [];
    for (const fh of freehandList) {
      if (this.interaction.erasedIds.has(fh.id)) continue;
      if (this.lastState.visibleLayers?.[fh.category] === false) continue;

      const strokeWidthPx =
        fh.tool === "highlighter"
          ? Math.max(12, (fh.width || 24) * scale)
          : getStrokeWidthPx(fh, scale);
      const hitRadius = Math.max(12 * scale, strokeWidthPx * 0.9);
      const dist = pointToPolylineDistPx(px, py, fh.points, this.width, this.height);
      if (dist <= hitRadius) {
        this.interaction.erasedIds.add(fh.id);
        const domNode = this.svg.querySelector(`[data-freehand-id="${fh.id}"]`);
        if (domNode) {
          domNode.style.opacity = "0.12";
        }
      }
    }
  }

  /** 指针移动分发：严格按单一 interaction.mode 互斥执行 */
  _handlePointerMove(evt) {
    if (!this.interaction) return;
    const ds = this.interaction;
    const nowPt = this._clientToSvgPoint(evt.clientX, evt.clientY);

    if (ds.mode === "region") {
      const distPx = Math.hypot(nowPt.x - ds.lastPx[0], nowPt.y - ds.lastPx[1]);
      if (distPx < Math.max(3, 3.5 * ds.scale)) return;

      ds.lastPx = [nowPt.x, nowPt.y];
      const nx = clamp(nowPt.x / this.width, 0.005, 0.995);
      const ny = clamp(nowPt.y / this.height, 0.005, 0.995);
      ds.lassoPoints.push([nx, ny]);

      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (const [px, py] of ds.lassoPoints) {
        if (px < minX) minX = px;
        if (py < minY) minY = py;
        if (px > maxX) maxX = px;
        if (py > maxY) maxY = py;
      }
      ds.currentBox = {
        x: minX,
        y: minY,
        w: Math.max(0, maxX - minX),
        h: Math.max(0, maxY - minY),
      };

      ds.tempEl.setAttribute("x", (ds.currentBox.x * this.width).toFixed(2));
      ds.tempEl.setAttribute("y", (ds.currentBox.y * this.height).toFixed(2));
      ds.tempEl.setAttribute("width", (ds.currentBox.w * this.width).toFixed(2));
      ds.tempEl.setAttribute("height", (ds.currentBox.h * this.height).toFixed(2));

      if (ds.tempLassoEl) {
        const smoothD = pointsToSmoothPath(ds.lassoPoints, this.width, this.height);
        ds.tempLassoEl.setAttribute("d", smoothD ? `${smoothD} Z` : "");
      }
      return;
    }

    if (ds.mode === "crop") {
      const nx = clamp(nowPt.x / this.width, 0.005, 0.995);
      const ny = clamp(nowPt.y / this.height, 0.005, 0.995);
      const x = Math.min(ds.startNorm[0], nx);
      const y = Math.min(ds.startNorm[1], ny);
      const w = Math.abs(nx - ds.startNorm[0]);
      const h = Math.abs(ny - ds.startNorm[1]);
      ds.currentBox = { x, y, w, h };

      ds.tempEl.setAttribute("x", (x * this.width).toFixed(2));
      ds.tempEl.setAttribute("y", (y * this.height).toFixed(2));
      ds.tempEl.setAttribute("width", (w * this.width).toFixed(2));
      ds.tempEl.setAttribute("height", (h * this.height).toFixed(2));
      return;
    }

    if (ds.mode === "draw") {
      const nx = clamp(nowPt.x / this.width, 0.003, 0.997);
      const ny = clamp(nowPt.y / this.height, 0.003, 0.997);
      let renderPoints;

      if (evt.shiftKey) {
        // V1.6.0 按住 Shift 自动将起点到当前点拉成 15° 吸附直线
        ds.straightActive = true;
        ds.previewPoints = buildStraightLinePoints(ds.startNorm, [nx, ny], this.width, this.height);
        renderPoints = ds.previewPoints;
      } else {
        ds.straightActive = false;
        ds.previewPoints = null;
        const distPx = Math.hypot(nowPt.x - ds.lastPx[0], nowPt.y - ds.lastPx[1]);
        if (distPx < Math.max(2.2, 2.5 * ds.scale)) return;
        ds.lastPx = [nowPt.x, nowPt.y];
        ds.points.push([nx, ny]);
        renderPoints = ds.points;
      }

      if (ds.tool === "highlighter") {
        ds.tempEl.setAttribute("d", pointsToSmoothPath(renderPoints, this.width, this.height));
      } else {
        const pixelPts = normalizedToPixelPoints(renderPoints, this.width, this.height);
        ds.tempEl.setAttribute(
          "d",
          buildCalligraphyPolygonPath(pixelPts, getStrokeWidthPx(ds, ds.scale))
        );
      }
      return;
    }

    if (ds.mode === "erase") {
      this._tryEraseAtPoint(nowPt.x, nowPt.y, ds.scale);
      return;
    }

    // 以下四种均为 select 模式下的拖拽（文字框移动/文字框拉伸/锚点平移/锚点缩放）
    const screenDist = Math.hypot(evt.clientX - ds.startClientX, evt.clientY - ds.startClientY);
    if (!ds.moved && screenDist < 3) return;
    if (!ds.moved) {
      ds.moved = true;
      if (this.callbacks.onInteractionActiveChange) {
        this.callbacks.onInteractionActiveChange(true);
      }
    }

    // 旋转操作仅依赖角度差，提前于 deltaNormX 分发（同时已在初始化写入 startSvgPt 双保险）
    if (ds.mode === "rotate-box") {
      const nowAngle = Math.atan2(nowPt.y - ds.centerY, nowPt.x - ds.centerX);
      let deltaDeg = ((nowAngle - ds.startAngle) * 180) / Math.PI;
      while (deltaDeg > 180) deltaDeg -= 360;
      while (deltaDeg < -180) deltaDeg += 360;
      const rawDeg = clamp(ds.originRotation + deltaDeg, -8, 8);
      // 接近水平（|deg| <= 0.7°）时轻轻磁吸回正 0°
      const snappedDeg = Math.abs(rawDeg) <= 0.7 ? 0 : Math.round(rawDeg * 10) / 10;
      ds.currentRotation = snappedDeg;
      ds.textGroupEl.setAttribute(
        "transform",
        `rotate(${snappedDeg} ${ds.centerX.toFixed(2)} ${ds.centerY.toFixed(2)})`
      );
      this._renderRotateBadge(ds.centerX, ds.badgeTopY, snappedDeg, ds.scale);
      return;
    }

    const deltaNormX = (nowPt.x - ds.startSvgPt.x) / this.width;
    const deltaNormY = (nowPt.y - ds.startSvgPt.y) / this.height;

    if (ds.mode === "move-anchor") {
      const nextAnchor = {
        ...ds.originAnchor,
        x: clamp(ds.originAnchor.x + deltaNormX, 0.01, Math.max(0.01, 0.99 - ds.originAnchor.w)),
        y: clamp(ds.originAnchor.y + deltaNormY, 0.01, Math.max(0.01, 0.99 - ds.originAnchor.h)),
      };
      ds.currentAnchor = nextAnchor;
      this._syncAnchorEditorGeometry(ds.anchorEditorEl, nextAnchor, ds.scale);

      const nextStrokes = buildLocalFullStrokes({
        ...ds.annSnapshot,
        anchor: nextAnchor,
      });
      ds.currentStrokes = nextStrokes;
      this._populateStrokesGroup(
        ds.strokesGroupEl,
        nextStrokes,
        ds.annSnapshot.color,
        ds.scale,
        this._shouldShowArrowForAnnotation(ds.id)
      );
      return;
    }

    if (ds.mode === "resize-anchor") {
      const origLeft = ds.originAnchor.x;
      const origTop = ds.originAnchor.y;
      const origRight = origLeft + ds.originAnchor.w;
      const origBottom = origTop + ds.originAnchor.h;

      let left = origLeft;
      let right = origRight;
      let top = origTop;
      let bottom = origBottom;

      if (ds.handle === "nw" || ds.handle === "sw") {
        left = clamp(origLeft + deltaNormX, 0.01, origRight - MIN_ANCHOR_W);
      } else {
        right = clamp(origRight + deltaNormX, origLeft + MIN_ANCHOR_W, 0.99);
      }

      if (ds.handle === "nw" || ds.handle === "ne") {
        top = clamp(origTop + deltaNormY, 0.01, origBottom - MIN_ANCHOR_H);
      } else {
        bottom = clamp(origBottom + deltaNormY, origTop + MIN_ANCHOR_H, 0.99);
      }

      const nextAnchor = {
        x: left,
        y: top,
        w: Math.max(MIN_ANCHOR_W, right - left),
        h: Math.max(MIN_ANCHOR_H, bottom - top),
      };
      ds.currentAnchor = nextAnchor;
      this._syncAnchorEditorGeometry(ds.anchorEditorEl, nextAnchor, ds.scale);

      const nextStrokes = buildLocalFullStrokes({
        ...ds.annSnapshot,
        anchor: nextAnchor,
      });
      ds.currentStrokes = nextStrokes;
      this._populateStrokesGroup(
        ds.strokesGroupEl,
        nextStrokes,
        ds.annSnapshot.color,
        ds.scale,
        this._shouldShowArrowForAnnotation(ds.id)
      );
      return;
    }

    if (ds.mode === "resize-box") {
      const maxAllowedW = Math.min(0.68, Math.max(0.09, 1.72 - ds.originBox.x));
      const nextW = clamp(ds.originBox.w + deltaNormX, 0.09, maxAllowedW);
      const deltaPxY = nowPt.y - ds.startSvgPt.y;
      const fontThreshold = 14 * ds.scale;
      let nextFontSize = ds.originFontSize || DEFAULT_FONT_SIZE;
      if (Math.abs(deltaPxY) >= fontThreshold) {
        const effDy = deltaPxY > 0 ? deltaPxY - fontThreshold : deltaPxY + fontThreshold;
        nextFontSize = clamp(
          Math.round(nextFontSize + effDy / (9 * ds.scale)),
          MIN_FONT_SIZE,
          MAX_FONT_SIZE
        );
      }
      ds.currentFontSize = nextFontSize;

      const tempBox = {
        ...ds.originBox,
        w: nextW,
      };
      const updatedLayout = this._syncTextGroupLayout(
        ds.textGroupEl,
        { ...ds.annSnapshot, box: tempBox, font_size: nextFontSize },
        ds.scale
      );
      const tightH = updatedLayout
        ? clamp(updatedLayout.boxH / this.height, 0.02, 0.9)
        : ds.originBox.h;
      const nextBox = {
        ...tempBox,
        h: tightH,
      };
      ds.currentBox = nextBox;

      const nextStrokes = rebuildArrowStrokes(
        ds.annSnapshot.strokes,
        nextBox,
        ds.annSnapshot.anchor,
        ds.id
      );
      ds.currentStrokes = nextStrokes;
      this._populateStrokesGroup(
        ds.strokesGroupEl,
        nextStrokes,
        ds.annSnapshot.color,
        ds.scale,
        this._shouldShowArrowForAnnotation(ds.id)
      );
      return;
    }

    if (ds.mode === "batch-move-box") {
      let minDx = -Infinity;
      let maxDx = Infinity;
      let minDy = -Infinity;
      let maxDy = Infinity;
      for (const item of ds.items) {
        minDx = Math.max(minDx, -0.72 - item.originBox.x);
        maxDx = Math.min(maxDx, 1.75 - item.originBox.x);
        minDy = Math.max(minDy, -0.25 - item.originBox.y);
        maxDy = Math.min(maxDy, 2.45 - item.originBox.y);
      }
      const dx = clamp(deltaNormX, minDx, maxDx);
      const dy = clamp(deltaNormY, minDy, maxDy);
      const shiftPxX = dx * this.width;
      const shiftPxY = dy * this.height;

      for (const item of ds.items) {
        const nextBox = {
          ...item.originBox,
          x: clamp(item.originBox.x + dx, -0.72, 1.75),
          y: clamp(item.originBox.y + dy, -0.25, 2.45),
        };
        item.currentBox = nextBox;
        const rot = item.annSnapshot.rotation || 0;
        item.textGroupEl.setAttribute(
          "transform",
          `translate(${shiftPxX.toFixed(2)} ${shiftPxY.toFixed(2)}) rotate(${rot} ${item.originLayout.cx.toFixed(2)} ${item.originLayout.cy.toFixed(2)})`
        );
        const nextStrokes = rebuildArrowStrokes(
          item.annSnapshot.strokes,
          nextBox,
          item.annSnapshot.anchor,
          item.id
        );
        item.currentStrokes = nextStrokes;
        if (item.strokesGroupEl) {
          this._populateStrokesGroup(
            item.strokesGroupEl,
            nextStrokes,
            resolveMarkStrokeColor(item.annSnapshot.color, item.annSnapshot.category, this.isDarkBg),
            ds.scale,
            this._shouldShowArrowForAnnotation(item.id)
          );
        }
      }
      return;
    }

    // mode === "move-box"（允许自由拖到左/右/下任意图外画布或图内，实时刷新引导线与对齐参考线）
    const rawX = clamp(ds.originBox.x + deltaNormX, -0.72, 1.75);
    const rawY = clamp(ds.originBox.y + deltaNormY, -0.25, 2.45);
    const snapped = this._applySnapAndRenderGuides(ds, rawX, rawY, Boolean(evt.altKey));

    const nextBox = {
      ...ds.originBox,
      x: snapped.x,
      y: snapped.y,
    };
    ds.currentBox = nextBox;

    const shiftPxX = (nextBox.x - ds.originBox.x) * this.width;
    const shiftPxY = (nextBox.y - ds.originBox.y) * this.height;
    const originLayout =
      ds.originLayout || layoutWrappedText(ds.annSnapshot, this.width, this.height, this.fontFamily);
    const rot = ds.annSnapshot.rotation || 0;
    ds.textGroupEl.setAttribute(
      "transform",
      `translate(${shiftPxX.toFixed(2)} ${shiftPxY.toFixed(2)}) rotate(${rot} ${originLayout.cx.toFixed(2)} ${originLayout.cy.toFixed(2)})`
    );

    const nextStrokes = rebuildArrowStrokes(
      ds.annSnapshot.strokes,
      nextBox,
      ds.annSnapshot.anchor,
      ds.id
    );
    ds.currentStrokes = nextStrokes;
    this._populateStrokesGroup(
      ds.strokesGroupEl,
      nextStrokes,
      resolveMarkStrokeColor(ds.annSnapshot.color, ds.annSnapshot.category, this.isDarkBg),
      ds.scale,
      this._shouldShowArrowForAnnotation(ds.id)
    );
  }

  /** 松手结束交互：干净清理临时预览、参考线与旋转气泡并提交回调 */
  _handlePointerUp() {
    if (!this.interaction) return;
    const ds = this.interaction;
    this.interaction = null;

    this._clearAlignGuides();
    this._clearRotateBadge();
    if (ds.tempEl && ds.tempEl.parentNode) {
      ds.tempEl.remove();
    }
    if (ds.tempLassoEl && ds.tempLassoEl.parentNode) {
      ds.tempLassoEl.remove();
    }

    if (ds.mode === "region") {
      if (ds.currentBox.w >= 0.03 && ds.currentBox.h >= 0.02 && this.callbacks.onRegionSelected) {
        this.callbacks.onRegionSelected(ds.currentBox);
      } else if (this.callbacks.onRegionCancelled) {
        this.callbacks.onRegionCancelled();
      }
      return;
    }

    if (ds.mode === "crop") {
      if (ds.currentBox.w >= 0.08 && ds.currentBox.h >= 0.08 && this.callbacks.onCropSelected) {
        this.callbacks.onCropSelected(ds.currentBox);
      } else if (this.callbacks.onCropCancelled) {
        this.callbacks.onCropCancelled();
      }
      return;
    }

    if (ds.mode === "draw") {
      const finalPoints = ds.straightActive && ds.previewPoints ? ds.previewPoints : ds.points;
      if (finalPoints.length >= 2 && this.callbacks.onFreehandComplete) {
        this.callbacks.onFreehandComplete({
          category: ds.category,
          colorKey: ds.colorKey || ds.category,
          color: ds.color,
          tool: ds.tool,
          width: ds.width,
          opacity: ds.opacity,
          points: finalPoints,
        });
      }
      return;
    }

    if (ds.mode === "erase") {
      if (ds.erasedIds.size > 0 && this.callbacks.onFreehandErase) {
        this.callbacks.onFreehandErase(Array.from(ds.erasedIds));
      }
      return;
    }

    if (!ds.moved) return;

    if (this.callbacks.onInteractionActiveChange) {
      this.callbacks.onInteractionActiveChange(false);
    }

    if (ds.mode === "rotate-box") {
      if (this.callbacks.onBoxRotateEnd) {
        this.callbacks.onBoxRotateEnd(ds.id, ds.currentRotation);
      }
      return;
    }

    if (ds.mode === "batch-move-box") {
      if (this.callbacks.onBatchDragEnd) {
        const updates = ds.items.map((item) => ({
          id: item.id,
          box: item.currentBox,
          strokes: item.currentStrokes,
        }));
        this.callbacks.onBatchDragEnd(updates);
      }
      return;
    }

    if (ds.mode === "move-anchor" || ds.mode === "resize-anchor") {
      if (this.callbacks.onAnchorChange) {
        this.callbacks.onAnchorChange(ds.id, ds.currentAnchor, ds.currentStrokes);
      }
      return;
    }

    if (ds.mode === "resize-box") {
      if (this.callbacks.onBoxResizeEnd) {
        this.callbacks.onBoxResizeEnd(
          ds.id,
          ds.currentBox,
          ds.currentStrokes,
          ds.currentFontSize
        );
      }
      return;
    }

    if (this.callbacks.onDragEnd) {
      this.callbacks.onDragEnd(ds.id, ds.currentBox, ds.currentStrokes);
    }
  }
}
