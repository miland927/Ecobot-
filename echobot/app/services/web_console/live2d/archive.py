from __future__ import annotations

import json
import os
import re
import shutil
import stat
import uuid
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath

from .constants import (
    MAX_LIVE2D_ARCHIVE_COMPRESSION_RATIO,
    MAX_LIVE2D_ARCHIVE_FILES,
    MAX_LIVE2D_ARCHIVE_SINGLE_FILE_BYTES,
    MAX_LIVE2D_ARCHIVE_TOTAL_BYTES,
)


@dataclass(frozen=True)
class Live2DArchiveEntry:
    info: zipfile.ZipInfo
    path: PurePosixPath
    is_directory: bool


def validate_live2d_archive(filename: str, archive_bytes: bytes) -> None:
    if not str(filename or "").lower().endswith(".zip"):
        raise ValueError("请选择一个 ZIP 格式的 Live2D 模型压缩包；暂不支持 RAR 或 7z")
    if not archive_bytes:
        raise ValueError("Live2D ZIP 文件不能为空")
    if not zipfile.is_zipfile(BytesIO(archive_bytes)):
        raise ValueError("上传的文件不是有效的 ZIP 压缩包")


def inspect_archive_entries(archive: zipfile.ZipFile) -> list[Live2DArchiveEntry]:
    entries: list[Live2DArchiveEntry] = []
    file_count = 0
    total_size = 0
    for info in archive.infolist():
        path = _safe_archive_path(info.filename)
        is_directory = _inspect_archive_entry_type(info, path)
        if not is_directory:
            file_count += 1
            if file_count > MAX_LIVE2D_ARCHIVE_FILES:
                raise ValueError(f"ZIP 文件数量超过限制（最多 {MAX_LIVE2D_ARCHIVE_FILES} 个）")
            if info.file_size > MAX_LIVE2D_ARCHIVE_SINGLE_FILE_BYTES:
                raise ValueError("ZIP 中单个文件超过大小限制")
            total_size += info.file_size
            if total_size > MAX_LIVE2D_ARCHIVE_TOTAL_BYTES:
                raise ValueError("ZIP 解压后的总大小超过限制")
            if info.file_size and info.compress_size == 0:
                raise ValueError("ZIP 条目的压缩数据大小无效")
            if (
                info.compress_size > 0
                and info.file_size / info.compress_size > MAX_LIVE2D_ARCHIVE_COMPRESSION_RATIO
            ):
                raise ValueError("ZIP 中存在压缩比异常的文件")
        entries.append(Live2DArchiveEntry(info=info, path=path, is_directory=is_directory))
    if file_count == 0:
        raise ValueError("ZIP 压缩包中没有文件")
    return entries


def _inspect_archive_entry_type(info: zipfile.ZipInfo, path: PurePosixPath) -> bool:
    is_directory = info.is_dir() or info.filename.endswith("/")
    if info.create_system == 3:
        mode = (info.external_attr >> 16) & 0xFFFF
        file_type = stat.S_IFMT(mode)
        if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
            raise ValueError(f"ZIP 包含不支持的链接或特殊文件：{path.as_posix()}")
        if is_directory and file_type not in {0, stat.S_IFDIR}:
            raise ValueError(f"ZIP 目录条目类型无效：{path.as_posix()}")
        if not is_directory and file_type == stat.S_IFDIR:
            raise ValueError(f"ZIP 文件条目类型无效：{path.as_posix()}")
    elif info.create_system in {0, 10}:
        dos_attributes = info.external_attr & 0xFFFF
        if dos_attributes & 0x0400:
            raise ValueError(f"ZIP 包含 Windows reparse 条目：{path.as_posix()}")
        if bool(dos_attributes & 0x10) != is_directory:
            raise ValueError(f"ZIP 条目目录属性与路径不一致：{path.as_posix()}")
    else:
        raise ValueError(f"ZIP 条目来源系统不受支持：{path.as_posix()}")
    return is_directory


def find_live2d_model_entry(entries: list[Live2DArchiveEntry]) -> PurePosixPath:
    candidates = sorted(
        (entry.path for entry in entries if not entry.is_directory and entry.path.name.lower().endswith(".model3.json")),
        key=lambda path: path.as_posix(),
    )
    if not candidates:
        raise ValueError("ZIP 中未找到 .model3.json 模型入口")
    if len(candidates) > 1:
        paths = "、".join(path.as_posix() for path in candidates)
        raise ValueError(f"ZIP 中存在多个 .model3.json 模型入口：{paths}")
    return candidates[0]


def extract_live2d_archive(
    archive: zipfile.ZipFile,
    entries: list[Live2DArchiveEntry],
    temporary_directory: Path,
    strip_prefix: str | None,
) -> None:
    root = temporary_directory.resolve()
    for entry in entries:
        parts = entry.path.parts
        if strip_prefix and parts[0] == strip_prefix:
            parts = parts[1:]
        if not parts:
            continue
        target = temporary_directory.joinpath(*parts)
        resolved_target = target.resolve()
        if resolved_target != root and root not in resolved_target.parents:
            raise ValueError("ZIP 条目解压路径越界")
        if entry.is_directory:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(entry.info, "r") as source, target.open("xb") as destination:
            shutil.copyfileobj(source, destination, length=1024 * 1024)


def import_live2d_archive(workspace_root: Path, filename: str, archive_bytes: bytes) -> Path:
    validate_live2d_archive(filename, archive_bytes)
    workspace_root.mkdir(parents=True, exist_ok=True)
    temporary_directory = workspace_root / f".import-{uuid.uuid4().hex}"
    temporary_directory.mkdir(parents=False, exist_ok=False)
    target_directory: Path | None = None
    try:
        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            entries = inspect_archive_entries(archive)
            model_entry = find_live2d_model_entry(entries)
            _validate_model_json(archive, entries, model_entry)
            strip_prefix = _single_outer_directory(entries, model_entry)
            directory_hint = strip_prefix or Path(filename).stem
            extract_live2d_archive(archive, entries, temporary_directory, strip_prefix)
        target_directory = _publish_import_directory(
            workspace_root,
            temporary_directory,
            directory_hint,
        )
        return target_directory
    except Exception:
        shutil.rmtree(temporary_directory, ignore_errors=True)
        raise


def _validate_model_json(
    archive: zipfile.ZipFile,
    entries: list[Live2DArchiveEntry],
    model_entry: PurePosixPath,
) -> None:
    info = next(entry.info for entry in entries if entry.path == model_entry)
    try:
        model_data = json.loads(archive.read(info).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(".model3.json 不是有效的 UTF-8 JSON 文件") from exc
    if not isinstance(model_data, dict):
        raise ValueError(".model3.json 顶层内容必须是 JSON 对象")


def _safe_archive_path(raw_name: str) -> PurePosixPath:
    name = str(raw_name or "")
    if not name or "\x00" in name:
        raise ValueError("ZIP 包含空路径或无效路径")
    if "\\" in name:
        raise ValueError("ZIP 条目路径必须使用正斜杠")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise ValueError("ZIP 包含绝对路径")
    path = PurePosixPath(name.rstrip("/"))
    if not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("ZIP 包含不安全的路径片段")
    if any(":" in part for part in path.parts):
        raise ValueError("ZIP 包含无效的路径片段")
    return path


def _single_outer_directory(
    entries: list[Live2DArchiveEntry],
    model_entry: PurePosixPath,
) -> str | None:
    file_paths = [entry.path for entry in entries if not entry.is_directory]
    if len(model_entry.parts) < 2:
        return None
    first_part = model_entry.parts[0]
    if all(len(path.parts) >= 2 and path.parts[0] == first_part for path in file_paths):
        return first_part
    return None


def _publish_import_directory(
    workspace_root: Path,
    temporary_directory: Path,
    directory_name: str,
) -> Path:
    raw_name = Path(str(directory_name or "")).name.strip()
    cleaned_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name).strip(" .")
    cleaned_name = cleaned_name or "live2d-model"
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        candidate = workspace_root / f"{cleaned_name}{suffix}"
        try:
            candidate.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            index += 1
            continue
        try:
            os.replace(temporary_directory, candidate)
            return candidate
        except OSError:
            candidate.rmdir()
            try:
                os.rename(temporary_directory, candidate)
                return candidate
            except FileExistsError:
                index += 1
                continue
