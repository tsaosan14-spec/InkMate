"""零依赖 Windows 原生词级 OCR 服务（基于 Windows.Media.Ocr.OcrEngine）。

核心能力：
1. 纯 Pillow 预处理：EXIF 方向校正、深色截图自动反色（白底黑字）+ 轻度对比度增强、
   小图自动 LANCZOS 等比放大至长边 ~1700px（显著提升英文小字词级识别率）；
2. 通过系统自带 PowerShell 5.1 调用 WinRT `Windows.Media.Ocr.OcrEngine`，
   使用 `-EncodedCommand`（UTF-16LE Base64）与环境变量传参，彻底避免路径中文与引号转义问题；
3. 同进程中英文语言包智能择优：默认先跑用户首选语言，若整图明显为纯英文而系统装有 `en-US`，
   自动在同进程快速复跑 `en-US`（约 +80ms），消灭中文引擎把英文误切成生僻字的痛点；
4. 输出按行中心 y 从上到下排序的归一化 `[0, 1]` `OcrLine` / `OcrWord` 结构；
   非 Windows 平台、缺语言包或超时异常均优雅静默返回 `[]`，绝不阻断主流程。
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps

from app.core.models import Rect


@dataclass
class OcrWord:
    """单个 OCR 识别词及其归一化 [0, 1] 像素边界框。"""

    text: str
    rect: Rect


@dataclass
class OcrLine:
    """单行 OCR 识别结果（含行号、完整行文本、联合矩形及逐词边界框）。"""

    index: int
    text: str
    rect: Rect
    words: list[OcrWord] = field(default_factory=list)


# Windows PowerShell 5.1 WinRT OCR 脚本（从环境变量 INKMATE_OCR_PATH 读取临时 PNG 路径）
_PS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ImgPath = $env:INKMATE_OCR_PATH
if ([string]::IsNullOrWhiteSpace($ImgPath) -or -not (Test-Path -LiteralPath $ImgPath)) {
    Write-Output '[]'
    exit 0
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRt($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

function Convert-OcrResult($Res) {
    $linesOut = @()
    foreach ($ln in @($Res.Lines)) {
        $wordsOut = @()
        foreach ($w in @($ln.Words)) {
            $r = $w.BoundingRect
            $wordsOut += [PSCustomObject]@{
                text = [string]$w.Text
                x = [double]$r.X
                y = [double]$r.Y
                w = [double]$r.Width
                h = [double]$r.Height
            }
        }
        $linesOut += [PSCustomObject]@{
            text = [string]$ln.Text
            words = $wordsOut
        }
    }
    return $linesOut
}

$file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

    $available = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages)
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine -and $available.Count -gt 0) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($available[0])
    }
    if ($null -eq $engine) {
        Write-Output '[]'
        exit 0
    }

    $resPrimary = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $primaryText = [string]$resPrimary.Text
    $bestRes = $resPrimary

    # 若主语言非英文，但识别内容以英文字母为主，则在同进程复跑 en-US 引擎避免英文切词乱码
    $primaryTag = ''
    if ($null -ne $engine.RecognizerLanguage) {
        $primaryTag = [string]$engine.RecognizerLanguage.LanguageTag
    }
    if (-not $primaryTag.ToLower().StartsWith('en')) {
        $enLang = $available | Where-Object { $_.LanguageTag.ToLower().StartsWith('en') } | Select-Object -First 1
        if ($null -ne $enLang) {
            $asciiLetters = ([regex]::Matches($primaryText, '[A-Za-z]')).Count
            $cjkChars = ([regex]::Matches($primaryText, '[\u4e00-\u9fff]')).Count
            if ($asciiLetters -ge 16 -and $cjkChars -lt ($asciiLetters * 0.22)) {
                $enEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($enLang)
                if ($null -ne $enEngine) {
                    $resEn = Await-WinRt ($enEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                    $enLetters = ([regex]::Matches([string]$resEn.Text, '[A-Za-z]')).Count
                    if ($enLetters -ge ($asciiLetters * 0.85)) {
                        $bestRes = $resEn
                    }
                }
            }
        }
    }

    $payload = Convert-OcrResult $bestRes
    ConvertTo-Json -InputObject @($payload) -Depth 5 -Compress
} finally {
    if ($null -ne $stream) {
        $stream.Dispose()
    }
}
"""

_ENCODED_PS_OCR_SCRIPT = base64.b64encode(_PS_OCR_SCRIPT.encode("utf-16le")).decode("ascii")


def _detect_dark_bg_rgb(img: Image.Image) -> bool:
    """快速判断预处理前图像是否为深色模式 / 黑底白字。"""
    thumb = img.resize((96, 96), Image.Resampling.BILINEAR).convert("L")
    arr = np.asarray(thumb, dtype=np.float32)
    return float(np.median(arr)) < 95.0 and float(np.percentile(arr, 70)) < 118.0


def _preprocess_for_ocr(
    image_bytes: bytes,
    is_dark_bg: bool | None = None,
) -> tuple[Image.Image, int, int]:
    """EXIF 校正、深色图自动反色增强，并将小图等比放大至长边 ~1700px 以提升词级 OCR 精度。"""
    with Image.open(io.BytesIO(image_bytes)) as raw:
        img = ImageOps.exif_transpose(raw).convert("RGB")

    dark = _detect_dark_bg_rgb(img) if is_dark_bg is None else bool(is_dark_bg)
    if dark:
        # 黑底白字反色为高对比白底黑字，Windows.Media.Ocr 识别率成倍提升
        img = ImageOps.invert(img)

    # 轻度自适应对比度增强，让偏灰铅笔/弱光文字笔画更锐利
    img = ImageOps.autocontrast(img, cutoff=1)

    w, h = img.size
    longest = max(w, h)
    if longest < 1600:
        scale = 1700.0 / float(max(1, longest))
        new_w = max(32, int(round(w * scale)))
        new_h = max(32, int(round(h * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    elif longest > 2400:
        scale = 2200.0 / float(longest)
        new_w = max(32, int(round(w * scale)))
        new_h = max(32, int(round(h * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    return img, img.size[0], img.size[1]


def extract_ocr_lines(
    image_bytes: bytes,
    *,
    is_dark_bg: bool | None = None,
    timeout_sec: float = 8.0,
) -> list[OcrLine]:
    """调用本机 Windows 原生 OCR 提取全页行与词级归一化坐标（非 Windows 或异常优雅返回 []）。"""
    if not image_bytes or sys.platform != "win32":
        return []

    tmp_path = ""
    try:
        proc_img, proc_w, proc_h = _preprocess_for_ocr(image_bytes, is_dark_bg=is_dark_bg)
        if proc_w <= 0 or proc_h <= 0:
            return []

        fd, tmp_path = tempfile.mkstemp(prefix="inkmate_ocr_", suffix=".png")
        os.close(fd)
        proc_img.save(tmp_path, format="PNG")

        env = os.environ.copy()
        env["INKMATE_OCR_PATH"] = tmp_path

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                _ENCODED_PS_OCR_SCRIPT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.5, float(timeout_sec)),
            env=env,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            return []

        stdout = (proc.stdout or "").strip()
        if not stdout:
            return []

        # 防止控制台前置意外文本干扰 JSON 解析，定位首个 '[' 或 '{'
        json_start = min(
            (i for i in (stdout.find("["), stdout.find("{")) if i != -1),
            default=-1,
        )
        if json_start == -1:
            return []
        raw_data = json.loads(stdout[json_start:])
        if isinstance(raw_data, dict):
            raw_lines = [raw_data]
        elif isinstance(raw_data, list):
            raw_lines = raw_data
        else:
            return []

        parsed_lines: list[OcrLine] = []
        inv_w = 1.0 / float(proc_w)
        inv_h = 1.0 / float(proc_h)

        for entry in raw_lines:
            if not isinstance(entry, dict):
                continue
            raw_words = entry.get("words")
            if isinstance(raw_words, dict):
                raw_words = [raw_words]
            if not isinstance(raw_words, list):
                raw_words = []

            words: list[OcrWord] = []
            for w_obj in raw_words:
                if not isinstance(w_obj, dict):
                    continue
                w_text = str(w_obj.get("text", "")).strip()
                if not w_text:
                    continue
                try:
                    wx = max(0.0, min(1.0, float(w_obj["x"]) * inv_w))
                    wy = max(0.0, min(1.0, float(w_obj["y"]) * inv_h))
                    ww = max(0.002, min(1.0 - wx, float(w_obj["w"]) * inv_w))
                    wh = max(0.004, min(1.0 - wy, float(w_obj["h"]) * inv_h))
                except (KeyError, TypeError, ValueError):
                    continue
                words.append(
                    OcrWord(
                        text=w_text,
                        rect=Rect(round(wx, 4), round(wy, 4), round(ww, 4), round(wh, 4)),
                    )
                )

            if not words:
                continue

            # 行内词按 x 从左到右排序，构造联合行框
            words.sort(key=lambda w: (w.rect.x, w.rect.y))
            lx0 = min(w.rect.x for w in words)
            ly0 = min(w.rect.y for w in words)
            lx1 = max(w.rect.x2 for w in words)
            ly1 = max(w.rect.y2 for w in words)
            line_text = str(entry.get("text", "")).strip() or " ".join(w.text for w in words)
            line_rect = Rect(
                round(lx0, 4),
                round(ly0, 4),
                round(max(0.004, lx1 - lx0), 4),
                round(max(0.006, ly1 - ly0), 4),
            )
            parsed_lines.append(OcrLine(index=0, text=line_text, rect=line_rect, words=words))

        # 按行中心 y 从上到下（同行按左到右）排序并赋连续行号 index = 0, 1, 2...
        parsed_lines.sort(key=lambda ln: (ln.rect.cy, ln.rect.x))
        for idx, ln in enumerate(parsed_lines):
            ln.index = idx
        return parsed_lines
    except Exception:
        return []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
