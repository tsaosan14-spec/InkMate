"""墨伴 InkMate 后端语法、运行配置安全、前后端接口契约与静态闭合检查测试。

验证范围：
1. backend/app/ 下所有 .py 文件 py_compile 全部通过；
2. .gitignore 已忽略 .env / .env.local、.env.example 存在且无真实密钥、requirements.txt 含 google-genai；
3. load_runtime_config() 热读优先级（.env > os.environ > 默认值）、占位符过滤及 /api/health 零密钥泄露；
4. /api/notes/analyze 的 mode 参数（auto / gemini / mock）行为：无 Key 显式 gemini 返回 400、auto 自动降级 mock；
5. 后端 API 路由、Pydantic Schema、核心领域模型与前端 JS 调用之间的路径、字段及四色深墨水值完全一致；
6. frontend/index.html、css 与 js 中的 DOM ID、ES Module 导出/导入、自适应缩放与零外链全部合规闭合；
7. THIRD_PARTY_LICENSES.md 与 README.md 存在且合规与启动说明完整。
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
import os
import py_compile
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, UploadFile
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
BACKEND_APP_DIR = BACKEND_DIR / "app"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
FRONTEND_JS_DIR = FRONTEND_DIR / "js"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.notes import analyze_note, health_check
from app.config import CATEGORY_META, STYLE_PRESETS, SUBJECT_PRESETS, load_runtime_config


def _extract_pydantic_fields(schema_path: Path) -> dict[str, set[str]]:
    """使用 AST 解析 schemas/annotation.py 中每个 Pydantic 类的字段集合。"""
    tree = ast.parse(schema_path.read_text(encoding="utf-8"), filename=str(schema_path))
    result: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            fields: set[str] = set()
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    fields.add(item.target.id)
            result[node.name] = fields
    return result


def _extract_dataclass_fields(models_path: Path) -> dict[str, set[str]]:
    """使用 AST 解析 core/models.py 中各 dataclass 的字段集合。"""
    tree = ast.parse(models_path.read_text(encoding="utf-8"), filename=str(models_path))
    result: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            fields: set[str] = set()
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    fields.add(item.target.id)
            result[node.name] = fields
    return result


def _extract_js_exports(js_text: str) -> set[str]:
    """提取 JS 文件中所有命名导出的符号名。"""
    exports: set[str] = set()
    for m in re.finditer(
        r"\bexport\s+(?:async\s+)?(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)",
        js_text,
    ):
        exports.add(m.group(1))
    for m in re.finditer(r"\bexport\s*\{([^}]+)\}", js_text):
        for part in m.group(1).split(","):
            part = part.strip()
            if not part:
                continue
            if " as " in part:
                exports.add(part.split(" as ", 1)[1].strip())
            else:
                exports.add(part)
    return exports


class TestContracts(unittest.TestCase):
    """后端语法、配置安全、前后端契约、DOM/ES Module 闭合与合规文档测试。"""

    def test_backend_py_compile_all(self) -> None:
        """校验 backend/app/ 下所有 .py 文件 py_compile 全部通过。"""
        py_files = sorted(BACKEND_APP_DIR.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 11, "backend/app 下 Python 文件数量异常偏少")

        for py_file in py_files:
            with self.subTest(file=str(py_file.relative_to(PROJECT_ROOT))):
                py_compile.compile(str(py_file), doraise=True)

    def test_gitignore_env_example_and_requirements(self) -> None:
        """校验 .gitignore 忽略 .env、.env.example 不含真实密钥且 requirements.txt 声明 google-genai。"""
        gitignore_path = PROJECT_ROOT / ".gitignore"
        env_example_path = PROJECT_ROOT / ".env.example"
        req_path = BACKEND_DIR / "requirements.txt"

        self.assertTrue(gitignore_path.is_file(), "缺少 .gitignore")
        self.assertTrue(env_example_path.is_file(), "缺少 .env.example")
        self.assertTrue(req_path.is_file(), "缺少 backend/requirements.txt")

        ignore_lines = {
            line.strip()
            for line in gitignore_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        self.assertIn(".env", ignore_lines, ".gitignore 必须忽略 .env")
        self.assertIn(".env.local", ignore_lines, ".gitignore 必须忽略 .env.local")

        example_text = env_example_path.read_text(encoding="utf-8")
        self.assertIn("GEMINI_API_KEY=", example_text)
        self.assertIn("INKMATE_ANNOTATOR_MODE=", example_text)
        self.assertIn("GEMINI_MODEL=gemini-3.5-flash-lite", example_text)
        # 严禁在 .env.example 中出现真实密钥值
        key_match = re.search(r"^GEMINI_API_KEY=(.*)$", example_text, flags=re.MULTILINE)
        self.assertIsNotNone(key_match)
        assert key_match is not None
        self.assertEqual(key_match.group(1).strip(), "", ".env.example 中 GEMINI_API_KEY 必须为空")

        req_text = req_path.read_text(encoding="utf-8")
        self.assertIn("google-genai>=3.8.0", req_text)

    def test_runtime_config_hot_reload_and_health_no_key_leak(self) -> None:
        """校验 load_runtime_config 热读逻辑、默认极速模型、优先级与 /api/health 零密钥泄露。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_env = Path(tmpdir) / ".env"
            tmp_env.write_text(
                "# 注释行\n"
                "GEMINI_API_KEY=your_api_key\n"
                "INKMATE_ANNOTATOR_MODE=gemini\n",
                encoding="utf-8",
            )

            # 1. 占位符密钥应判为未配置，自动降级为 mock，且默认模型为 gemini-3.5-flash-lite
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "", "INKMATE_ANNOTATOR_MODE": "", "GEMINI_MODEL": ""},
                clear=False,
            ):
                cfg = load_runtime_config(env_path=tmp_env)
            self.assertEqual(cfg["configured_mode"], "gemini")
            self.assertFalse(cfg["gemini_configured"])
            self.assertEqual(cfg["effective_mode"], "mock")
            self.assertEqual(cfg["gemini_model"], "gemini-3.5-flash-lite")

            # 2. 修改同一 .env 文件后立即热生效，且 .env 优先级高于 os.environ
            fake_secret = "AIzaSy-TEST-ONLY-SECRET-VALUE-99999"
            tmp_env.write_text(
                f'GEMINI_API_KEY="{fake_secret}"\n'
                "INKMATE_ANNOTATOR_MODE=gemini # 行尾注释\n"
                "GEMINI_MODEL=gemini-4-hydrogen\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "os-env-should-not-override", "GEMINI_MODEL": "os-model"},
                clear=False,
            ):
                cfg2 = load_runtime_config(env_path=tmp_env)
            self.assertTrue(cfg2["gemini_configured"])
            self.assertEqual(cfg2["gemini_api_key"], fake_secret)
            self.assertEqual(cfg2["effective_mode"], "gemini")
            self.assertEqual(cfg2["gemini_model"], "gemini-4-hydrogen")

            # 3. 校验 /api/health 绝不泄露 API Key 原文（含 GEMINI 与 OPENAI）且返回双档/多源字段
            fake_openai_secret = "sk-TEST-ONLY-OPENAI-SECRET-88888"
            cfg2["openai_api_key"] = fake_openai_secret
            cfg2["openai_configured"] = True
            with patch("app.api.notes.load_runtime_config", return_value=cfg2):
                health = health_check()
            serialized = json.dumps(health, ensure_ascii=False)
            self.assertNotIn(fake_secret, serialized, "/api/health 严禁泄露 GEMINI_API_KEY 原文")
            self.assertNotIn(fake_openai_secret, serialized, "/api/health 严禁泄露 OPENAI_API_KEY 原文")
            self.assertNotIn("gemini_api_key", health)
            self.assertNotIn("openai_api_key", health)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["mode"], "gemini")
            self.assertEqual(health["configured_mode"], "gemini")
            self.assertTrue(health["gemini_configured"])
            self.assertEqual(health["gemini_model"], "gemini-4-hydrogen")
            self.assertIn("gemini_deep_model", health)
            self.assertTrue(health["openai_configured"])
            self.assertIn("openai_model", health)
            self.assertEqual(health["categories"], CATEGORY_META)
            self.assertEqual(health["subjects"], SUBJECT_PRESETS)
            self.assertEqual(health["styles"], STYLE_PRESETS)
            self.assertEqual(set(SUBJECT_PRESETS.keys()), {"general", "english", "math", "cs", "humanities"})
            self.assertEqual(set(STYLE_PRESETS.keys()), {"gentle", "strict", "exam"})

    def test_analyze_mode_switching_and_graceful_fallback(self) -> None:
        """校验 /api/notes/analyze 的 mode、subject、style、custom_hint 参数及兜底行为。"""
        buf = io.BytesIO()
        Image.new("RGB", (400, 500), (255, 255, 255)).save(buf, format="PNG")
        png_bytes = buf.getvalue()

        unconfigured_cfg = {
            "configured_mode": "gemini",
            "gemini_api_key": "",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "effective_mode": "mock",
        }

        async def _run_checks() -> None:
            # 1. mode=auto 且未配置 Key -> 自动降级为 mock 并附带 notice，同时透传合法 subject/style
            upload_auto = UploadFile(
                file=io.BytesIO(png_bytes),
                filename="note.png",
                headers={"content-type": "image/png"},
            )
            with patch("app.api.notes.load_runtime_config", return_value=unconfigured_cfg):
                res_auto = await analyze_note(
                    file=upload_auto,
                    mode="auto",
                    subject="english",
                    style="strict",
                    custom_hint="重点查时态和搭配",
                )
            self.assertEqual(res_auto["mode"], "mock")
            self.assertEqual(res_auto["model"], "mock")
            self.assertEqual(res_auto["subject"], "english")
            self.assertEqual(res_auto["style"], "strict")
            self.assertIsNotNone(res_auto["notice"])
            self.assertIn("GEMINI_API_KEY", res_auto["notice"])

            # 2. 非法 subject/style 自动安全回退为 general / gentle，超长 custom_hint 不崩溃
            upload_invalid = UploadFile(
                file=io.BytesIO(png_bytes),
                filename="note.png",
                headers={"content-type": "image/png"},
            )
            with patch("app.api.notes.load_runtime_config", return_value=unconfigured_cfg):
                res_invalid = await analyze_note(
                    file=upload_invalid,
                    mode="mock",
                    subject="not_a_subject",
                    style="not_a_style",
                    custom_hint="要求\n" * 80,
                )
            self.assertEqual(res_invalid["subject"], "general")
            self.assertEqual(res_invalid["style"], "gentle")
            self.assertGreaterEqual(len(res_invalid["annotations"]), 4)

            # 3. 显式 mode=gemini 且未配置 Key -> 返回 HTTP 400 中文提示
            upload_gemini = UploadFile(
                file=io.BytesIO(png_bytes),
                filename="note.png",
                headers={"content-type": "image/png"},
            )
            with patch("app.api.notes.load_runtime_config", return_value=unconfigured_cfg):
                with self.assertRaises(HTTPException) as exc_ctx:
                    await analyze_note(
                        file=upload_gemini,
                        mode="gemini",
                        subject="general",
                        style="gentle",
                        custom_hint="",
                    )
            self.assertEqual(exc_ctx.exception.status_code, 400)
            self.assertIn("GEMINI_API_KEY", str(exc_ctx.exception.detail))

        asyncio.run(_run_checks())

    def test_api_routes_and_schema_contracts(self) -> None:
        """校验后端 notes.py、schemas/annotation.py、models.py 与前端 JS 的接口路径及字段一致。"""
        notes_text = (BACKEND_APP_DIR / "api" / "notes.py").read_text(encoding="utf-8")
        app_js_text = (FRONTEND_JS_DIR / "app.js").read_text(encoding="utf-8")
        state_js_text = (FRONTEND_JS_DIR / "state.js").read_text(encoding="utf-8")

        expected_routes = [
            "/api/health",
            "/api/notes/analyze",
            "/api/notes/analyze_region",
            "/api/notes/followup",
            "/api/notes/relayout",
            "/api/ink/preview",
        ]
        for route in expected_routes:
            with self.subTest(route=route):
                self.assertIn(f'"{route}"', notes_text, f"后端 notes.py 缺少路由 {route}")
                self.assertIn(f'"{route}"', app_js_text, f"前端 app.js 未调用路由 {route}")

        # 校验手机扫码秒传路由、V2.0 多页 PDF 导出路由与 V3.0 本地备份保险箱路由闭合
        mobile_py_text = (BACKEND_APP_DIR / "api" / "mobile.py").read_text(encoding="utf-8")
        export_py_text = (BACKEND_APP_DIR / "api" / "export.py").read_text(encoding="utf-8")
        backup_py_text = (BACKEND_APP_DIR / "api" / "backup.py").read_text(encoding="utf-8")
        exporter_js_text = (FRONTEND_JS_DIR / "exporter.js").read_text(encoding="utf-8")
        mobile_html_text = (FRONTEND_DIR / "mobile.html").read_text(encoding="utf-8")
        self.assertIn('"/api/mobile/session"', mobile_py_text)
        self.assertIn('"/api/mobile/session"', app_js_text)
        self.assertIn('"/api/mobile/poll/{sid}"', mobile_py_text)
        self.assertIn("/api/mobile/poll/", app_js_text)
        self.assertIn('"/api/mobile/upload/{sid}"', mobile_py_text)
        self.assertIn("/api/mobile/upload/", mobile_html_text)
        self.assertIn('"/api/export/pdf"', export_py_text)
        self.assertIn('"/api/export/pdf"', exporter_js_text)
        self.assertIn('"/api/backups"', backup_py_text)
        self.assertIn('"/api/backups"', app_js_text)
        self.assertIn('"/api/backups/{name}"', backup_py_text)
        self.assertIn("/api/backups/", app_js_text)

        # 校验上传表单字段 file / mode / subject / style / custom_hint 双向闭合
        self.assertRegex(notes_text, r"file\s*:\s*UploadFile\s*=\s*File")
        self.assertRegex(notes_text, r'mode\s*:\s*str\s*=\s*Form\("auto"\)')
        self.assertRegex(notes_text, r'subject\s*:\s*str\s*=\s*Form\("general"\)')
        self.assertRegex(notes_text, r'style\s*:\s*str\s*=\s*Form\("gentle"\)')
        self.assertRegex(notes_text, r'custom_hint\s*:\s*str\s*=\s*Form\(""\)')
        self.assertIn('formData.append("file", file)', app_js_text)
        self.assertIn('formData.append("mode",', app_js_text)
        self.assertIn('formData.append("subject",', app_js_text)
        self.assertIn('formData.append("style",', app_js_text)
        self.assertIn('formData.append("custom_hint",', app_js_text)

        # 校验 Pydantic Schema 与核心领域模型字段一一对应
        schema_fields = _extract_pydantic_fields(BACKEND_APP_DIR / "schemas" / "annotation.py")
        model_fields = _extract_dataclass_fields(BACKEND_APP_DIR / "core" / "models.py")

        self.assertEqual(schema_fields.get("RectSchema"), model_fields.get("Rect"))
        self.assertEqual(schema_fields.get("StrokeSchema"), model_fields.get("Stroke"))
        self.assertEqual(schema_fields.get("AnnotationSchema"), model_fields.get("AnnotationItem"))
        self.assertIn("paper_bounds", model_fields.get("ImageAnalysis", set()))

        self.assertEqual(
            schema_fields.get("RelayoutRequest"),
            {"image_id", "annotations", "prefer_margin_outside", "image_width", "image_height"},
        )
        self.assertEqual(
            schema_fields.get("InkPreviewRequest"),
            {"annotation_id", "category", "mark_type", "anchor", "box"},
        )

        for key in ("image_id", "annotations"):
            self.assertRegex(app_js_text, rf"\b{key}\b", f"前端 app.js 缺少 relayout 字段 {key}")
        for key in ("annotation_id", "category", "mark_type", "anchor", "box"):
            self.assertRegex(app_js_text, rf"\b{key}\s*:", f"前端 app.js 缺少 ink/preview 字段 {key}")

        expected_ann_keys = {
            "id",
            "category",
            "color",
            "text",
            "visible",
            "mark_type",
            "font_size",
            "rotation",
            "anchor",
            "box",
            "strokes",
            "source",
            "tags",
            "mastery",
            "line_text",
            "quote",
            "cloze_box",
            "cloze_hint",
        }
        self.assertEqual(schema_fields["AnnotationSchema"], expected_ann_keys)
        for key in expected_ann_keys:
            self.assertRegex(state_js_text, rf"\b{key}\b", f"前端 state.js 缺少批注字段 {key}")

        # 校验四色深墨水色值在后端 config.py 与前端 state.js 中 100% 对齐
        for cat, meta in CATEGORY_META.items():
            self.assertIn(f'"{cat}"', state_js_text)
            self.assertIn(meta["color"], state_js_text, f"前端 state.js 四色色值与后端不一致: {cat}")

    def test_frontend_dom_ids_es_modules_and_adaptive_rendering(self) -> None:
        """校验前端 DOM ID、ES Module 闭合、高清自适应缩放、去厚白描边与零外链合规。"""
        html_path = FRONTEND_DIR / "index.html"
        css_path = FRONTEND_DIR / "css" / "style.css"
        html_text = html_path.read_text(encoding="utf-8")
        css_text = css_path.read_text(encoding="utf-8")
        renderer_text = (FRONTEND_JS_DIR / "renderer.js").read_text(encoding="utf-8")
        exporter_text = (FRONTEND_JS_DIR / "exporter.js").read_text(encoding="utf-8")

        html_ids = set(re.findall(r'\bid="([^"]+)"', html_text))
        for required_id in (
            "select-analyze-mode",
            "select-subject",
            "select-style",
            "input-custom-hint",
            "btn-reanalyze",
            "select-font-preset",
            "loading-overlay",
            "loading-steps",
            "loading-elapsed",
            "btn-cancel-analyze",
            "btn-region-mode",
            "btn-tool-select",
            "btn-tool-pen",
            "btn-tool-highlighter",
            "btn-tool-eraser",
            "select-draw-category",
            "followup-section",
            "followup-thread",
            "input-followup",
            "btn-send-followup",
            "btn-mobile-sync",
            "mobile-sync-modal",
            "btn-copy-transparent",
            "pages-sidebar",
            "btn-toggle-pages",
            "btn-add-pages",
            "input-add-pages",
            "pages-list",
            "btn-clear-notebook",
            "btn-export-project",
            "btn-import-project",
            "input-import-project",
            "btn-export-pdf",
            "btn-review-center",
            "review-badge",
            "review-modal",
            "tab-btn-mistakes",
            "tab-btn-flashcards",
            "tab-btn-growth",
            "btn-export-mistakes-md",
            "btn-print-mistakes",
            "flashcard-front",
            "flashcard-back",
            "btn-flip-card",
            "btn-prev-card",
            "btn-next-card",
            "flashcard-counter",
            "btn-export-anki",
            "btn-toggle-arrows",
            "btn-rotate-page",
            "btn-crop-page",
            "input-global-search",
            "btn-clear-search",
            "quick-sticker-bar",
            "usage-pill",
            "btn-focus-mode",
            "btn-exit-focus",
            "btn-split-compare",
            "split-original-pane",
            "split-original-scroll",
            "split-original-canvas",
            "split-original-img",
            "btn-speak-annotation",
            "btn-speak-card",
            "btn-export-markdown",
            "btn-export-menu",
            "menu-export",
            "btn-project-menu",
            "menu-project",
            "btn-backup-save",
            "btn-backup-open",
            "backup-modal",
            "tag-filter-wrap",
            "tag-filter-bar",
            "btn-toggle-tags",
            "prop-tags",
            "btn-cloze-mode",
            "cloze-banner",
            "btn-cloze-hide-all",
            "btn-cloze-reveal-all",
            "btn-cloze-exit",
            "prop-mastery-group",
            "chk-only-unmastered",
            "context-menu",
            "floating-ann-bar",
            "fab-multi-count",
            "fab-font-dec",
            "fab-font-inc",
            "fab-mark-type",
            "fab-followup",
            "fab-speak",
            "fab-copy",
            "fab-toggle-visible",
            "fab-delete",
            "canvas-minimap",
            "btn-minimap-toggle",
            "minimap-body",
            "minimap-img",
            "minimap-viewport-box",
            "btn-shortcuts-help",
            "shortcuts-modal",
            "btn-close-shortcuts",
            "inspector-resizer",
            "btn-copy-merged",
            "btn-export-preview",
            "export-preview-modal",
            "btn-close-export-preview",
            "export-preview-img",
            "export-preview-meta",
            "select-export-quality",
            "select-export-content",
            "chk-export-arrows",
            "btn-preview-copy",
            "btn-preview-download",
            "btn-stroke-thin",
            "btn-stroke-medium",
            "btn-stroke-thick",
            "notebook-switcher",
            "select-notebook",
            "btn-notebook-add",
            "btn-notebook-rename",
            "btn-notebook-delete",
        ):
            self.assertIn(required_id, html_ids, f"index.html 缺少关键控件 ID: #{required_id}")

        for cat in ("correction", "supplement", "encouragement", "inspiration"):
            self.assertIn(f'data-layer="{cat}"', html_text)

        js_files = sorted(FRONTEND_JS_DIR.glob("*.js"))
        self.assertEqual(
            {f.name for f in js_files},
            {"app.js", "exporter.js", "renderer.js", "review.js", "state.js", "storage.js"},
        )

        # 校验 V1.5~V2.0 全部关键模块能力（笔锋、整词折行、5 模式互斥、多页存储、PDF 导出、复习中心与零外链）
        app_text = (FRONTEND_JS_DIR / "app.js").read_text(encoding="utf-8")
        state_text = (FRONTEND_JS_DIR / "state.js").read_text(encoding="utf-8")
        storage_text = (FRONTEND_JS_DIR / "storage.js").read_text(encoding="utf-8")
        review_text = (FRONTEND_JS_DIR / "review.js").read_text(encoding="utf-8")
        self.assertIn("inkmate_v2_db", storage_text)
        self.assertIn("saveNotebookToDB", storage_text)
        self.assertIn("loadNotebookFromDB", storage_text)
        self.assertIn("exportProjectFile", storage_text)
        self.assertIn("parseProjectFile", storage_text)
        self.assertIn("cropAnchorThumbnail", review_text)
        self.assertIn("buildMistakesMarkdown", review_text)
        self.assertIn("buildAnkiTsv", review_text)
        self.assertIn("ReviewCenterController", review_text)
        self.assertIn("renderPageToDataUrl", exporter_text)
        self.assertIn("exportNotebookToPdf", exporter_text)
        mobile_html_path = FRONTEND_DIR / "mobile.html"
        self.assertTrue(mobile_html_path.is_file(), "缺少前端手机拍照秒传页 frontend/mobile.html")
        mobile_html_text = mobile_html_path.read_text(encoding="utf-8")
        mobile_ids = set(re.findall(r'\bid="([^"]+)"', mobile_html_text))
        for m in re.finditer(r'getElementById\(\s*["\']([^"\']+)["\']\s*\)', mobile_html_text):
            self.assertIn(m.group(1), mobile_ids, f"mobile.html 缺失 DOM ID: #{m.group(1)}")

        self.assertIn("buildCalligraphyPolygonPath", renderer_text)
        self.assertIn("drawCalligraphyStroke", renderer_text)
        self.assertIn("wrapParagraphTokens", renderer_text)
        self.assertIn("ENGLISH_WORD_CHAR_RE", renderer_text)
        self.assertIn("getRenderScale", renderer_text)
        self.assertIn("getStrokeWidthPx", renderer_text)
        self.assertIn("TEXT_SOFT_HALO_COLOR", renderer_text)
        self.assertNotIn("PAPER_STICKER_FILL", renderer_text, "V2.0.1 应彻底移除批注平时的大底框填充")
        self.assertNotIn("Math.max(minBoxH", renderer_text, "V2.1 应彻底移除偏高 minBoxH 硬撑热区")
        self.assertIn("box-resize-handle", renderer_text)
        self.assertIn("resize-box", renderer_text)
        self.assertIn("crop-select-rect", renderer_text)
        self.assertIn("setHoveredAnnotation", renderer_text)
        self.assertIn("updateSelection", renderer_text)
        self.assertIn("_findMountedItemElements", renderer_text)
        self.assertIn("balanceOrphanLines", renderer_text)
        self.assertIn("cancelActiveInteraction", renderer_text)
        self.assertIn("annotation-anchor-box", renderer_text)
        self.assertIn("anchor-handle", renderer_text)
        self.assertIn("move-anchor", renderer_text)
        self.assertIn("resize-anchor", renderer_text)
        self.assertIn("region-select-rect", renderer_text)
        self.assertIn("onAnchorChange", app_text)
        self.assertIn("onBoxResizeEnd", app_text)
        self.assertIn("AbortController", app_text)
        self.assertIn("AbortError", app_text)
        self.assertIn("isDirectLeftPan", app_text)
        self.assertIn("newPointClientX - evt.clientX", app_text)
        self.assertIn("rotateCurrentPage90", app_text)
        self.assertIn("cropCurrentPageByRect", app_text)
        self.assertIn("setFocusMode", app_text)
        self.assertIn("is-split-side-by-side", app_text)
        self.assertIn("FONT_PRESETS", state_text)
        self.assertIn("getFontFamilyByPreset", state_text)
        self.assertIn("freehandStrokes", state_text)
        self.assertIn("usageStats", state_text)
        self.assertIn("recordUsage", state_text)
        self.assertIn("replacePageImage", state_text)
        self.assertIn("toggleSpeakText", review_text)
        self.assertIn("speechSynthesis", review_text)
        self.assertIn("buildNotebookMarkdown", review_text)
        self.assertIn("exportNotebookMarkdownFile", review_text)
        self.assertIn("cloze-mask-group", renderer_text)
        self.assertIn("onContextMenu", renderer_text)
        self.assertIn("pulseHighlightAnnotation", renderer_text)
        self.assertIn("annotation-pulse-ring", renderer_text)
        self.assertIn("onInteractionActiveChange", renderer_text)
        self.assertIn("openContextMenu", app_text)
        self.assertIn("closeAllDropdowns", app_text)
        self.assertIn(".cloze-mask-group", app_text)
        self.assertIn("syncFloatingAnnBar", app_text)
        self.assertIn('el.querySelector(".annotation-box-bg")', app_text)
        self.assertNotIn(".annotation-text-hit", app_text, "悬浮微工具条不得引用不存在的 .annotation-text-hit")
        self.assertIn("syncMinimap", app_text)
        self.assertIn("zoomToAtPoint", app_text)
        self.assertIn('addEventListener("paste"', app_text)
        self.assertIn("clipboardData.files", app_text)
        self.assertIn("toggleShortcutsModal", app_text)
        self.assertIn("inkPulseRing", css_text)
        # V1.5.0 ~ V1.9.0 专业画板与实测重构契约与防回归断言
        self.assertIn("V1.9.0", html_text)
        self.assertRegex(html_text, r'id="prop-rotation"[^>]*min="-8"[^>]*max="8"')
        # V1.6.0 多本持久化与旧键无损迁移
        self.assertIn("notebooks_index", storage_text)
        self.assertIn('"current_notebook"', storage_text)
        self.assertIn("listNotebooksMeta", storage_text)
        self.assertIn("loadNotebookById", storage_text)
        self.assertIn("saveNotebookById", storage_text)
        self.assertIn("deleteNotebookById", storage_text)
        self.assertIn("ensureNotebooksIndex", storage_text)
        # V1.6.0 一键复制合成图与双画质预览导出
        self.assertIn("renderPageToBlob", exporter_text)
        self.assertIn("copyMergedPngToClipboard", exporter_text)
        self.assertIn("triggerBlobDownload", exporter_text)
        # V1.6.0 自由笔 3 档粗细 + Shift 15° 直线拉直 + 套索圈选 + 多本状态
        self.assertIn("DRAW_WIDTH_LEVELS", state_text)
        self.assertIn("drawWidthLevel", state_text)
        self.assertIn("setDrawWidthLevel", state_text)
        self.assertIn("activeNotebookId", state_text)
        self.assertIn("setNotebooksMeta", state_text)
        self.assertIn("buildStraightLinePoints", renderer_text)
        self.assertIn("Math.PI / 12", renderer_text)
        self.assertIn("region-lasso-path", renderer_text)
        self.assertIn("tempLassoEl", renderer_text)
        self.assertIn("flushSaveCurrentNotebookNow", app_text)
        self.assertIn("openExportPreviewModal", app_text)
        self.assertIn("refreshExportPreview", app_text)
        self.assertIn("copyMergedPngToClipboard", app_text)
        # V1.6.0 1280px 顶栏单行不折行与新样式契约
        self.assertIn("max-width: 1420px", css_text)
        self.assertIn("white-space: nowrap;", css_text)
        self.assertIn(".stroke-width-group", css_text)
        self.assertIn(".region-lasso-path", css_text)
        self.assertIn(".notebook-switcher", css_text)
        self.assertIn(".export-preview-card", css_text)
        self.assertIn("selectedIds", state_text)
        self.assertIn("toggleSelectAnnotation", state_text)
        self.assertIn("setSelectedIds", state_text)
        self.assertIn("getSelectedAnnotations", state_text)
        self.assertIn("batchUpdateAnnotations", state_text)
        self.assertIn("batchDeleteAnnotations", state_text)
        self.assertIn("reorderPage", state_text)
        self.assertIn("setInlineEditingId", renderer_text)
        self.assertIn("box-rotate-stem", renderer_text)
        self.assertIn("box-rotate-handle", renderer_text)
        self.assertIn("rotate-box", renderer_text)
        self.assertIn("onBoxRotateEnd", renderer_text)
        self.assertIn("batch-move-box", renderer_text)
        self.assertIn("onBatchDragEnd", renderer_text)
        self.assertIn("_applySnapAndRenderGuides", renderer_text)
        self.assertIn("align-guide-line", renderer_text)
        self.assertIn("is-multi-selected", renderer_text)
        self.assertIn("application/x-inkmate-page-index", app_text)
        self.assertIn("isInternalPageDrag", app_text)
        self.assertIn("inkmate_layout_prefs", app_text)
        self.assertIn("applyInspectorWidthPx", app_text)
        self.assertIn("restoreLayoutPrefs", app_text)
        self.assertIn("is-wysiwyg", app_text)
        self.assertIn("onBoxRotateEnd", app_text)
        self.assertIn("onBatchDragEnd", app_text)
        self.assertIn("reorderPage", app_text)
        self.assertIn("batchUpdateAnnotations", app_text)
        self.assertIn("batchDeleteAnnotations", app_text)
        self.assertIn("isZoomedBeyondFit", app_text)
        # V1.5.0 热修防回归断言：rotate-box 提前于 startSvgPt 差值计算且初始化携带 startSvgPt；minimap 保留基础类名
        rotate_init_match = re.search(
            r'mode:\s*"rotate-box"[\s\S]{0,400}?startSvgPt', renderer_text
        )
        self.assertIsNotNone(
            rotate_init_match, "rotate-box 初始化 this.interaction 必须包含 startSvgPt 双保险"
        )
        move_fn_idx = renderer_text.index("_handlePointerMove(evt)")
        move_body = renderer_text[move_fn_idx:]
        self.assertLess(
            move_body.index('ds.mode === "rotate-box"'),
            move_body.index("ds.startSvgPt.x"),
            "_handlePointerMove 中 rotate-box 分支必须位于 ds.startSvgPt.x 计算之前",
        )
        self.assertIn('minimap.classList.add("canvas-minimap")', app_text)
        self.assertNotIn("minimap.className", app_text)
        self.assertIn("--inspector-width", css_text)
        self.assertIn(".inspector-resizer", css_text)
        self.assertIn(".box-rotate-handle", css_text)
        self.assertIn(".align-guide-line", css_text)
        self.assertIn(".is-inline-editing", css_text)
        self.assertIn(".is-wysiwyg", css_text)
        self.assertIn(".is-multi-selected", css_text)
        self.assertIn(".is-drag-over-before", css_text)
        self.assertIn(".fab-multi-count", css_text)
        self.assertIn("pageSummary", state_text)
        self.assertIn("normalizeTags", state_text)
        self.assertIn("clozeMode", state_text)
        self.assertIn("updateAnnotationMastery", state_text)
        self.assertRegex(state_text, r"showArrows\s*:\s*false", "默认状态应隐藏引导箭头（showArrows: false）")
        self.assertIn(".annotation-anchor-box", css_text)
        self.assertIn(".anchor-handle", css_text)
        self.assertIn("fill: transparent", css_text)
        self.assertIn(".annotation-svg.tool-mode-select", css_text)
        self.assertIn("background: transparent;", css_text)
        self.assertNotIn('"mode-select"', renderer_text, "SVG 禁止复用与顶部下拉框冲突的 mode-select 类名")
        self.assertIn('"tool-mode-select"', renderer_text)
        self.assertNotIn("paint-order: stroke", css_text, "CSS 应彻底移除发虚的 paint-order: stroke 厚白描边")
        self.assertNotIn("strokeText", exporter_text, "exporter.js 应彻底移除发虚的 ctx.strokeText 厚白描边")
        self.assertNotIn("PAPER_STICKER_FILL", exporter_text, "exporter.js 应彻底移除离屏卡片大底框")
        self.assertIn("TEXT_SOFT_HALO_COLOR", exporter_text)
        self.assertIn("showArrows", exporter_text)
        self.assertIn("getStrokeWidthPx", exporter_text)
        self.assertIn("getFontFamilyByPreset", exporter_text)
        self.assertIn("drawCalligraphyStroke", exporter_text)
        self.assertIn("copyOverlayPngToClipboard", exporter_text)

        exports_by_file = {
            js_file.resolve(): _extract_js_exports(js_file.read_text(encoding="utf-8"))
            for js_file in js_files
        }

        missing_dom_ids: list[tuple[str, str]] = []
        for js_file in js_files:
            js_text = js_file.read_text(encoding="utf-8")
            for m in re.finditer(r'getElementById\(\s*["\']([^"\']+)["\']\s*\)', js_text):
                dom_id = m.group(1)
                if dom_id not in html_ids:
                    missing_dom_ids.append((js_file.name, dom_id))

            for m in re.finditer(
                r'import\s+\{([^}]+)\}\s+from\s+["\']([^"\']+)["\']',
                js_text,
                flags=re.MULTILINE,
            ):
                imported_block, rel_path = m.group(1), m.group(2)
                target_path = (js_file.parent / rel_path).resolve()
                self.assertTrue(target_path.is_file(), f"{js_file.name} 导入路径不存在: {rel_path}")
                target_exports = exports_by_file.get(target_path, set())
                for raw_sym in imported_block.split(","):
                    raw_sym = raw_sym.strip()
                    if not raw_sym:
                        continue
                    sym = raw_sym.split(" as ", 1)[0].strip()
                    self.assertIn(sym, target_exports, f"{js_file.name} 导入了未导出符号: {sym}")

        self.assertEqual(missing_dom_ids, [], f"发现 HTML 中缺失的 DOM ID: {missing_dom_ids}")

        # 校验前端全部文件（含 mobile.html）零外部 CDN / 在线字体 / 在线图标 URL（排除标准 SVG 命名空间）
        frontend_files = [html_path, mobile_html_path, css_path, *js_files]
        url_pattern = re.compile(r"https?://[^\s\"'<>)]+")
        forbidden_urls: list[tuple[str, str]] = []
        for fpath in frontend_files:
            content = fpath.read_text(encoding="utf-8")
            for url in url_pattern.findall(content):
                if url.startswith("http://www.w3.org/2000/svg"):
                    continue
                forbidden_urls.append((fpath.name, url))
        self.assertEqual(forbidden_urls, [], f"前端禁止包含外部网络链接: {forbidden_urls}")

    def test_compliance_docs_and_readme(self) -> None:
        """检查 THIRD_PARTY_LICENSES.md 和 README.md 存在且合规与升级说明完整。"""
        licenses_path = PROJECT_ROOT / "THIRD_PARTY_LICENSES.md"
        readme_path = PROJECT_ROOT / "README.md"

        self.assertTrue(licenses_path.is_file(), "缺少 THIRD_PARTY_LICENSES.md")
        self.assertTrue(readme_path.is_file(), "缺少 README.md")

        licenses_text = licenses_path.read_text(encoding="utf-8")
        for keyword in ("PenMentor", "MIT", "page.py", "draw.py", "OCR_Grading_Agent", "零代码复制"):
            self.assertIn(keyword, licenses_text, f"THIRD_PARTY_LICENSES.md 缺少合规关键词: {keyword}")

        readme_text = readme_path.read_text(encoding="utf-8")
        for keyword in ("墨伴", "InkMate", "uvicorn", "18000", ".env", "GEMINI_API_KEY", "start_inkmate.bat", "THIRD_PARTY_LICENSES.md"):
            self.assertIn(keyword, readme_text, f"README.md 缺少关键说明内容: {keyword}")

    def test_start_inkmate_bat_launcher(self) -> None:
        """校验 Windows 双击一键启动脚本 start_inkmate.bat 存在且支持局域网 0.0.0.0:18000。"""
        bat_path = PROJECT_ROOT / "start_inkmate.bat"
        self.assertTrue(bat_path.is_file(), "项目根目录缺少 start_inkmate.bat")
        bat_text = bat_path.read_text(encoding="utf-8")
        for keyword in ("@echo off", "chcp 65001", "uvicorn", "0.0.0.0", "18000", "http://127.0.0.1:18000"):
            self.assertIn(keyword, bat_text, f"start_inkmate.bat 缺少关键命令/配置: {keyword}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
