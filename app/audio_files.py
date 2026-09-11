"""Utilities for safely identifying and publishing downloaded audio files."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


SUPPORTED_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"}


def audio_sha256(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Return a content fingerprint while detecting files changed during reading."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"找不到音频文件: {source}")
    before = source.stat()
    digest = hashlib.sha256()
    with source.open("rb") as file:
        for chunk in iter(lambda: file.read(chunk_size), b""):
            digest.update(chunk)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"音频文件在读取过程中仍被修改: {source}")
    return digest.hexdigest()


def publish_staged_audio(
    staged_path: str | Path,
    inbox_dir: str | Path,
    source_id: str,
    filename: str,
) -> Path:
    """Atomically move a completed staged file into ``inbox/<source-id>``.

    Hardware adapters should download to a non-audio temporary suffix such as
    ``.part`` and call this function only after validating the completed file.
    """
    staged = Path(staged_path).expanduser().resolve()
    if not staged.is_file():
        raise FileNotFoundError(f"找不到待发布录音: {staged}")
    if not source_id.strip() or Path(source_id).name != source_id:
        raise ValueError("source_id 必须是非空的单层目录名")
    if Path(filename).name != filename:
        raise ValueError("filename 不能包含目录")
    if Path(filename).suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
        raise ValueError(f"不支持的音频文件扩展名: {filename}")

    target_dir = Path(inbox_dir).expanduser().resolve() / source_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    if target.exists():
        raise FileExistsError(f"目标录音已存在，拒绝覆盖: {target}")
    if staged.stat().st_dev != target_dir.stat().st_dev:
        raise ValueError("暂存文件和 inbox 必须位于同一文件系统，才能原子发布")

    with staged.open("rb") as file:
        os.fsync(file.fileno())
    staged.rename(target)
    return target
