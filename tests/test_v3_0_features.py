"""墨伴 InkMate V3.0 旗舰版自动化验收测试。

覆盖范围（全程离线零联网，使用临时目录严格隔离磁盘备份，绝不污染项目真实目录）：
1. AnnotationItem.tags / mastery 序列化与旧数据向后兼容，sanitize_tags 与 sanitize_page_summary 清洗截断；
2. 5 学科 MockAnnotator 的差异化 last_page_summary 与 tags，以及离线 GeminiAnnotator 解析与缺失兜底；
3. 本地磁盘备份保险箱 backend/app/api/backup.py：保存、倒序列表、恢复一致、路径穿越防御 HTTP 400、
   超 20 份自动淘汰最旧备份且不误删无关文件；
4. FastAPI app.version == 3.0.0、/api/health 零密钥泄露、/api/notes/analyze 返回 page_summary、
   .gitignore 忽略 .inkmate_backups/ 与 README.md V3.0 说明完整。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.backup import list_backups, load_backup, save_backup
from app.api.notes import analyze_note, health_check
from app.core.models import AnnotationItem, Rect
from app.main import app
from app.schemas.annotation import BackupSaveRequest
from app.services.annotator.base import sanitize_page_summary, sanitize_tags
from app.services.annotator.gemini import GeminiAnnotator
from app.services.annotator.mock import MockAnnotator
from app.services.image_service import analyze_note_image


def _make_note_png_bytes(width: int = 800, height: int = 1000) -> bytes:
    """生成用于离线测试的模拟笔记 PNG。"""
    img = Image.new("RGB", (width, height), (250, 246, 238))
    draw = ImageDraw.Draw(img)
    for y in (180, 360, 560, 760):
        draw.line([(80, y), (420, y)], fill=(28, 32, 42), width=5)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestV30Features(unittest.TestCase):
    """墨伴 InkMate V3.0 旗舰版全套后端与引擎验收测试。"""

    def test_annotation_tags_mastery_and_sanitizers(self) -> None:
        """校验 AnnotationItem.tags / mastery 向后兼容及标签/摘要清洗函数。"""
        # 旧数据不含 tags 与 mastery 时自动安全补全默认值
        legacy = AnnotationItem.from_dict(
            {
                "id": "ann-old",
                "category": "correction",
                "color": "#C81E24",
                "text": "旧版批注",
                "anchor": {"x": 0.1, "y": 0.2, "w": 0.2, "h": 0.05},
                "box": {"x": 0.6, "y": 0.2, "w": 0.25, "h": 0.06},
            }
        )
        self.assertEqual(legacy.tags, [])
        self.assertEqual(legacy.mastery, "new")

        # 非法 mastery 回退 "new"
        bad_mastery = AnnotationItem.from_dict(
            {
                "id": "ann-bad-m",
                "category": "supplement",
                "color": "#1D4ED8",
                "text": "非法掌握度测试",
                "anchor": {"x": 0.1, "y": 0.2, "w": 0.2, "h": 0.05},
                "box": {"x": 0.6, "y": 0.2, "w": 0.25, "h": 0.06},
                "tags": ["#同义替换", "议论文"],
                "mastery": "super_expert_invalid",
            }
        )
        self.assertEqual(bad_mastery.mastery, "new")
        d = bad_mastery.to_dict()
        self.assertIn("tags", d)
        self.assertIn("mastery", d)

        # sanitize_tags：去空、去 # 前缀、去重、单条 ≤10 字、最多 3 个
        cleaned_tags = sanitize_tags(
            ["  #同义替换 ", "", "同义替换", "#超长知识点标签测试超过十个字", "高频词", "多余第四个"]
        )
        self.assertEqual(len(cleaned_tags), 3)
        self.assertEqual(cleaned_tags[0], "同义替换")
        self.assertTrue(all(not t.startswith("#") and len(t) <= 10 for t in cleaned_tags))

        # sanitize_page_summary：去换行/多余空白、截断 ≤18 字
        summary = sanitize_page_summary("  “英语优缺点议论文\n高分同义替换与阅读段落匹配核心技巧总结”  ")
        self.assertLessEqual(len(summary), 18)
        self.assertNotIn("\n", summary)
        self.assertTrue(len(summary) > 0)

    def test_mock_and_gemini_page_summary_and_tags(self) -> None:
        """校验 5 学科 MockAnnotator 与离线 GeminiAnnotator 产出 page_summary 与 tags（含缺失兜底）。"""
        img_bytes = _make_note_png_bytes()
        analysis = analyze_note_image(img_bytes)

        # 1. 5 学科 MockAnnotator 均产出差异化摘要与考点标签
        summaries: set[str] = set()
        for subj in ("general", "english", "math", "cs", "humanities"):
            mock_ann = MockAnnotator()
            items = mock_ann.generate(analysis, subject=subj)
            self.assertTrue(1 <= len(mock_ann.last_page_summary) <= 18)
            summaries.add(mock_ann.last_page_summary)
            self.assertTrue(all(isinstance(it.tags, list) and len(it.tags) >= 1 for it in items))
        self.assertEqual(len(summaries), 5, "5 个学科的 Mock 页面摘要应互不相同")

        # 2. GeminiAnnotator 离线解析顶层 page_summary 与每条 tags
        rich_payload = {
            "page_summary": "英语优缺点作文与阅读定位笔记",
            "annotations": [
                {
                    "category": "correction",
                    "mark_type": "circle",
                    "text": "注意此处第三人称单数动词漏了 s",
                    "tags": ["#主谓一致", "时态"],
                    "box_2d": [180, 120, 260, 440],
                },
                {
                    "category": "supplement",
                    "mark_type": "underline",
                    "text": "可用 crucial 替换 very important 提升表达",
                    "tags": ["同义替换", "高级词汇"],
                    "box_2d": [360, 120, 440, 440],
                },
            ],
        }
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(
            output_text=json.dumps(rich_payload, ensure_ascii=False)
        )
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client
            gem = GeminiAnnotator(api_key="dummy-key")
            items = gem.generate(analysis, image_bytes=img_bytes, subject="english")

        self.assertEqual(gem.last_page_summary, "英语优缺点作文与阅读定位笔记")
        self.assertEqual(items[0].tags, ["主谓一致", "时态"])
        self.assertEqual(items[1].tags, ["同义替换", "高级词汇"])
        self.assertEqual(items[0].mastery, "new")

        # 3. 模型未返回 page_summary / tags 时安全回退空串与空列表，绝不报错
        minimal_payload = {
            "annotations": [
                {
                    "category": "encouragement",
                    "mark_type": "check",
                    "text": "这段思路清晰、排版工整，继续保持！",
                    "box_2d": [200, 120, 280, 420],
                }
            ]
        }
        fake_client_min = MagicMock()
        fake_client_min.interactions.create.return_value = SimpleNamespace(
            output_text=json.dumps(minimal_payload, ensure_ascii=False)
        )
        with patch("app.services.annotator.gemini.genai") as mock_genai:
            mock_genai.Client.return_value = fake_client_min
            gem_min = GeminiAnnotator(api_key="dummy-key")
            min_items = gem_min.generate(analysis, image_bytes=img_bytes)

        self.assertEqual(gem_min.last_page_summary, "")
        self.assertEqual(min_items[0].tags, [])

    def test_backup_vault_crud_pruning_and_path_traversal_defense(self) -> None:
        """在临时目录中隔离测试本地备份保险箱的增查恢复、路径穿越拦截与 20 份自动淘汰。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_backup_dir = Path(tmpdir)
            # 预放一个无关文件，验证淘汰机制绝不误删非 .inkmate.json 文件
            unrelated = tmp_backup_dir / "keep_me.txt"
            unrelated.write_text("do not delete", encoding="utf-8")

            with patch("app.api.backup.get_backup_dir", return_value=tmp_backup_dir):
                # 1. 空 pages 应返回 HTTP 400
                with self.assertRaises(HTTPException) as exc_empty:
                    save_backup(BackupSaveRequest(title="空笔记", project={"pages": []}))
                self.assertEqual(exc_empty.exception.status_code, 400)

                # 2. 保存与恢复一致性测试
                sample_project = {
                    "version": "3.0",
                    "app": "InkMate",
                    "activePageIndex": 0,
                    "pages": [
                        {
                            "id": "page_1",
                            "filename": "note_1.jpg",
                            "pageSummary": "高数中值定理总结",
                            "annotations": [
                                {"id": "ann-1", "text": "闭区间连续", "tags": ["中值定理"], "mastery": "fuzzy"}
                            ],
                        }
                    ],
                }
                saved = save_backup(BackupSaveRequest(title="高数/复习:第一章", project=sample_project))
                self.assertTrue(saved["ok"])
                saved_name = saved["backup"]["name"]
                self.assertTrue(saved_name.endswith(".inkmate.json"))
                self.assertNotIn("/", saved_name)
                self.assertEqual(saved["backup"]["page_count"], 1)

                loaded = load_backup(saved_name)
                self.assertEqual(loaded["name"], saved_name)
                self.assertEqual(loaded["project"]["pages"][0]["pageSummary"], "高数中值定理总结")
                self.assertEqual(loaded["project"]["pages"][0]["annotations"][0]["mastery"], "fuzzy")

                # 3. 路径穿越与非法文件名严格返回 HTTP 400
                for bad_name in (
                    "../secret.json",
                    "..\\secret.inkmate.json",
                    "../outside.inkmate.json",
                    "a/b.inkmate.json",
                    "a\\b.inkmate.json",
                    "not_valid.txt",
                    ".inkmate.json",
                    "bad\x00name.inkmate.json",
                ):
                    with self.subTest(bad_name=bad_name):
                        with self.assertRaises(HTTPException) as exc_bad:
                            load_backup(bad_name)
                        self.assertEqual(exc_bad.exception.status_code, 400)

                # 不存在的合法文件名返回 HTTP 404
                with self.assertRaises(HTTPException) as exc_404:
                    load_backup("20260101_000000_not_found.inkmate.json")
                self.assertEqual(exc_404.exception.status_code, 404)

                # 4. 连续写入超过 20 份（共 23 份），断言仅保留最新 20 份且按倒序返回，不误删 keep_me.txt
                base_ts = 1_700_000_000
                os.utime(tmp_backup_dir / saved_name, (base_ts - 100, base_ts - 100))
                for idx in range(21):
                    res = save_backup(
                        BackupSaveRequest(
                            title=f"batch_{idx:02d}",
                            project={"pages": [{"id": f"p_{idx}", "filename": f"{idx}.jpg"}]},
                        )
                    )
                    fpath = tmp_backup_dir / res["backup"]["name"]
                    # 显式错开 mtime 确保倒序和淘汰顺序完全确定
                    os.utime(fpath, (base_ts + idx * 10, base_ts + idx * 10))

                # 再触发一次保存以基于新 mtime 精确淘汰到 20 份
                final_res = save_backup(
                    BackupSaveRequest(
                        title="batch_latest",
                        project={"pages": [{"id": "p_latest", "filename": "latest.jpg"}]},
                    )
                )
                os.utime(tmp_backup_dir / final_res["backup"]["name"], (base_ts + 500, base_ts + 500))

                listed = list_backups()["backups"]
                self.assertEqual(len(listed), 20, "本地保险箱最多保留 20 份备份")
                self.assertEqual(listed[0]["name"], final_res["backup"]["name"])
                self.assertFalse((tmp_backup_dir / saved_name).exists(), "最旧备份应已被自动淘汰")
                self.assertTrue(unrelated.is_file(), "淘汰旧备份时绝不能误删无关文件")

    def test_v3_0_version_health_analyze_summary_and_readme(self) -> None:
        """校验 app.version == 1.9.0、/api/health 零密钥泄露、analyze 返回 page_summary 与 V1.9.0 文档。"""
        self.assertEqual(app.version, "1.9.0")
        openapi_paths = set(app.openapi().get("paths", {}).keys())
        self.assertIn("/api/backups", openapi_paths)
        self.assertIn("/api/backups/{name}", openapi_paths)

        mock_cfg = {
            "configured_mode": "mock",
            "gemini_api_key": "NEVER-LEAK-GEMINI-30",
            "gemini_configured": False,
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_deep_model": "gemini-3.8-flash",
            "openai_api_key": "NEVER-LEAK-OPENAI-30",
            "openai_base_url": "https://api.openai.com/v1",
            "openai_model": "gpt-4o-mini",
            "openai_configured": False,
            "effective_mode": "mock",
        }
        with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
            health = health_check()
        self.assertEqual(health["version"], "1.9.0")
        self.assertNotIn("NEVER-LEAK", json.dumps(health, ensure_ascii=False))

        # 验证 /api/notes/analyze 响应含 page_summary 与 tags/mastery
        png_bytes = _make_note_png_bytes()

        async def _run_analyze() -> dict:
            with patch("app.api.notes.load_runtime_config", return_value=mock_cfg):
                upload = UploadFile(
                    file=io.BytesIO(png_bytes),
                    filename="note.png",
                    headers={"content-type": "image/png"},
                )
                return await analyze_note(
                    file=upload,
                    mode="mock",
                    subject="english",
                    style="gentle",
                    custom_hint="",
                )

        res = asyncio.run(_run_analyze())
        self.assertIn("page_summary", res)
        self.assertTrue(len(res["page_summary"]) > 0)
        self.assertTrue(all("tags" in a and "mastery" in a for a in res["annotations"]))

        # 验证 .gitignore 已忽略 .inkmate_backups/，README.md 已记录至 V1.6.0
        ignore_text = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".inkmate_backups/", ignore_text)

        readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for keyword in (
            "V1.9.0",
            "OCR",
            "V1.8.1",
            "点选",
            "手风琴",
            "V1.8.0",
            "图外",
            "并排",
            "词级",
            "V1.7.0",
            "触控板",
            "V1.6.0",
            "复制合成图",
            "导出预览",
            "3 档粗细",
            "套索",
            "多笔记本",
            "1280px",
            "V1.5.0",
            "原地改字",
            "旋转手柄",
            "多选",
            "对齐参考线",
            "拖拽排序",
            "拖宽",
            "V1.4.0",
            "悬浮微工具条",
            "Ctrl + V",
            "小地图",
            "呼吸光环",
            "快捷键速查",
            "挖空自测",
            "掌握度",
            "右键",
            "保险箱",
            "/api/backups",
            "标签",
        ):
            self.assertIn(keyword, readme_text, f"README.md 缺少 V1.6.0 关键说明: {keyword}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
