"""本地磁盘工程保险箱 API 路由（防清理浏览器缓存丢失笔记，严格防路径穿越）。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, HTTPException

from app.config import BACKUP_DIR, MAX_BACKUP_COUNT
from app.schemas.annotation import BackupSaveRequest

router = APIRouter(tags=["backup"])

_BACKUP_SUFFIX = ".inkmate.json"
_MAX_BACKUP_BYTES = 60 * 1024 * 1024
_FILENAME_TS_RE = re.compile(r"^\d{8}_\d{6}(?:_\d{2})?_(.+)$")


def get_backup_dir() -> Path:
    """获取当前生效的备份保险箱目录（便于单测通过 monkeypatch 隔离临时目录）。"""
    return BACKUP_DIR


def _sanitize_backup_title(title: str) -> str:
    """清洗备份标题，移除路径分隔符与非法文件名字符，防止路径穿越。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\x00]+', "_", (title or "").strip())
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"\s+", "_", cleaned).strip(" ._")
    if not cleaned:
        return "墨伴笔记"
    return cleaned[:40]


def _validate_backup_name(name: str, backup_dir: Path) -> Path:
    """
    严格校验备份文件名：
    - 必须为单段文件名（禁止 /、\\、..、空字节）；
    - 必须以 .inkmate.json 结尾；
    - 解析后的绝对路径必须严格位于 backup_dir 内部。
    """
    raw = (name or "").strip()
    if (
        not raw
        or "/" in raw
        or "\\" in raw
        or ".." in raw
        or "\x00" in raw
        or not raw.endswith(_BACKUP_SUFFIX)
        or raw == _BACKUP_SUFFIX
        or Path(raw).name != raw
    ):
        raise HTTPException(status_code=400, detail="非法的备份文件名，已拒绝访问。")

    root_resolved = backup_dir.resolve()
    target = (backup_dir / raw).resolve()
    if target.parent != root_resolved:
        raise HTTPException(status_code=400, detail="非法的备份文件路径，已拒绝访问。")
    return target


def _infer_title_from_filename(filename: str) -> str:
    """从备份文件名还原可读标题（兜底方案）。"""
    stem = filename[: -len(_BACKUP_SUFFIX)] if filename.endswith(_BACKUP_SUFFIX) else filename
    matched = _FILENAME_TS_RE.match(stem)
    return matched.group(1) if matched else (stem or "墨伴笔记")


def _extract_backup_meta(path: Path, preloaded: dict[str, Any] | None = None) -> dict[str, Any]:
    """构建单条备份元数据摘要。"""
    stat = path.stat()
    data = preloaded
    if data is None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}

    pages = data.get("pages") if isinstance(data, dict) else None
    page_count = len(pages) if isinstance(pages, list) else 0
    raw_title = data.get("title") if isinstance(data, dict) else None
    title = str(raw_title).strip() if raw_title else _infer_title_from_filename(path.name)
    updated_at = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")

    return {
        "name": path.name,
        "title": title or "墨伴笔记",
        "page_count": page_count,
        "size_bytes": int(stat.st_size),
        "updated_at": updated_at,
    }


def _list_backup_files(backup_dir: Path) -> list[Path]:
    """列出备份目录下所有合法的 .inkmate.json 文件，按修改时间与文件名倒序排列。"""
    if not backup_dir.is_dir():
        return []
    files = [
        p
        for p in backup_dir.iterdir()
        if p.is_file() and p.name.endswith(_BACKUP_SUFFIX) and p.name != _BACKUP_SUFFIX
    ]
    files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    return files


def _prune_old_backups(backup_dir: Path, keep_count: int = MAX_BACKUP_COUNT) -> None:
    """当备份数超过上限时，仅清理 backup_dir 内最旧的 .inkmate.json 备份文件。"""
    files = _list_backup_files(backup_dir)
    for stale in files[keep_count:]:
        try:
            stale.unlink()
        except OSError:
            pass


@router.get("/api/backups")
def list_backups() -> dict[str, Any]:
    """扫描本地保险箱目录，按修改时间倒序返回最近最多 20 份工程备份列表。"""
    backup_dir = get_backup_dir()
    files = _list_backup_files(backup_dir)[:MAX_BACKUP_COUNT]
    items = [_extract_backup_meta(p) for p in files]
    return {"backups": items}


@router.post("/api/backups")
def save_backup(payload: BackupSaveRequest) -> dict[str, Any]:
    """将完整笔记工程快照安全写入本地磁盘保险箱，超量自动淘汰最旧备份。"""
    project = payload.project
    if not isinstance(project, dict):
        raise HTTPException(status_code=400, detail="工程数据格式无效，无法保存备份。")

    pages = project.get("pages")
    if not isinstance(pages, list) or len(pages) == 0:
        raise HTTPException(status_code=400, detail="当前笔记本暂无页面内容，请先添加笔记后再备份。")

    safe_title = _sanitize_backup_title(payload.title)
    # 浅拷贝补齐 title 元信息，避免改动调用方原始对象
    to_save = dict(project)
    if not str(to_save.get("title") or "").strip():
        to_save["title"] = safe_title

    try:
        serialized = json.dumps(to_save, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="工程数据包含无法序列化的内容。") from exc

    if len(serialized) > _MAX_BACKUP_BYTES:
        raise HTTPException(
            status_code=400,
            detail="单份工程备份超过 60MB 上限，请拆分笔记本后再备份。",
        )

    backup_dir = get_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)

    ts_prefix = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{ts_prefix}_{safe_title}{_BACKUP_SUFFIX}"
    target = backup_dir / filename

    # 同一秒连续多次保存时自动追加两位递增序号，避免覆盖刚写入的备份
    seq = 1
    while target.exists() and seq < 100:
        filename = f"{ts_prefix}_{seq:02d}_{safe_title}{_BACKUP_SUFFIX}"
        target = backup_dir / filename
        seq += 1

    # 二次校验最终写入路径严格落在 backup_dir 内
    validated_target = _validate_backup_name(filename, backup_dir)
    validated_target.write_bytes(serialized)

    # 超出 MAX_BACKUP_COUNT 时仅淘汰本目录内最旧的 .inkmate.json
    _prune_old_backups(backup_dir, keep_count=MAX_BACKUP_COUNT)

    meta = _extract_backup_meta(validated_target, preloaded=to_save)
    return {"ok": True, "backup": meta}


@router.get("/api/backups/{name}")
def load_backup(name: str) -> dict[str, Any]:
    """按安全文件名从本地保险箱读取并恢复指定工程 JSON。"""
    backup_dir = get_backup_dir()
    target = _validate_backup_name(name, backup_dir)

    if not target.is_file():
        raise HTTPException(status_code=404, detail="未找到指定的本地备份文件，可能已被清理。")

    try:
        project_data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="该备份文件已损坏，无法解析为有效工程。") from exc

    if not isinstance(project_data, dict):
        raise HTTPException(status_code=400, detail="备份文件结构异常，缺少有效工程对象。")

    return {
        "name": target.name,
        "project": project_data,
    }
