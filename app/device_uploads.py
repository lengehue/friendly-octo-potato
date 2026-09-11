"""Resumable, idempotent device recording uploads."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import fcntl
from pathlib import Path
import re
import shutil
from uuid import uuid4

from psycopg.errors import UniqueViolation

from app.adapters.database import PostgresJobRepository
from app.audio_files import SUPPORTED_AUDIO_SUFFIXES, audio_sha256, publish_staged_audio
from app.config import Settings
from app.sessions import SessionProcessor


class DeviceUploadError(RuntimeError):
    pass


class DeviceUploadManager:
    def __init__(self, settings: Settings, repository: PostgresJobRepository) -> None:
        self.settings = settings
        self.repository = repository

    def create(
        self, device_id: str, *, recording_id: str, filename: str,
        work_date: date, total_bytes: int, sha256: str, chunk_minutes: int,
    ) -> dict[str, object]:
        safe_name = Path(filename).name
        if safe_name != filename or Path(filename).suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
            raise DeviceUploadError("录音文件名或格式无效")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", recording_id):
            raise DeviceUploadError("recording_id 格式无效")
        if len(f"{recording_id}-{safe_name}".encode("utf-8")) > 220:
            raise DeviceUploadError("recording_id 与文件名组合后过长")
        if total_bytes <= 0 or total_bytes > self.settings.device_upload_max_bytes:
            raise DeviceUploadError("录音大小超过设备上传限制")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise DeviceUploadError("sha256 必须是 64 位十六进制摘要")
        if shutil.disk_usage(self.settings.data_dir).free - total_bytes < self.settings.device_min_free_bytes:
            raise DeviceUploadError("磁盘剩余空间不足，拒绝创建上传")
        upload_id = uuid4().hex
        staged = (self.settings.device_uploads_dir / f"{upload_id}.part").resolve()
        expires_at = datetime.now(timezone.utc) + timedelta(
            hours=self.settings.device_upload_expiry_hours
        )
        upload = self.repository.create_device_upload(
            upload_id, device_id, recording_id, safe_name, work_date,
            total_bytes, sha256.lower(), staged, chunk_minutes, expires_at,
            max_open=self.settings.device_max_open_uploads,
        )
        staged = Path(str(upload["staged_path"])).resolve()
        staged.parent.mkdir(parents=True, exist_ok=True)
        if upload.get("restarted"):
            staged.unlink(missing_ok=True)
            staged.touch(exist_ok=False)
        elif str(upload["id"]) == upload_id:
            try:
                staged.touch(exist_ok=False)
            except Exception:
                self.repository.fail_device_upload(upload_id, "staging-create-failed")
                raise
        return upload

    def append(self, upload_id: str, offset: int, content: bytes) -> dict[str, object]:
        if not content:
            raise DeviceUploadError("上传分块不能为空")
        if len(content) > self.settings.device_upload_chunk_max_bytes:
            raise DeviceUploadError("上传分块超过大小限制")
        upload = self._active(upload_id)
        path = self._managed_path(upload)
        with path.open("r+b") as output:
            fcntl.flock(output.fileno(), fcntl.LOCK_EX)
            actual = path.stat().st_size
            if offset != actual or offset != int(upload["received_bytes"]):
                raise DeviceUploadError(f"上传偏移不一致，服务器偏移为 {actual}")
            if actual + len(content) > int(upload["total_bytes"]):
                raise DeviceUploadError("上传内容超过声明的文件大小")
            output.seek(actual)
            output.write(content)
            output.flush()
            new_offset = actual + len(content)
            updated = self.repository.advance_device_upload(upload_id, actual, new_offset)
            if not updated:
                output.truncate(actual)
                raise DeviceUploadError("上传状态已变化，请重新查询偏移")
        return updated

    def complete(self, upload_id: str) -> dict[str, object]:
        upload = self.repository.get_device_upload(upload_id)
        if not upload:
            raise DeviceUploadError("上传任务不存在")
        if upload["state"] == "completed":
            return upload
        upload = self._active(upload_id)
        staged = self._managed_path(upload, require_file=False)
        target_name = f"{upload['recording_id']}-{upload['filename']}"
        target = self.settings.recordings_dir / str(upload["device_id"]) / target_name
        if staged.exists():
            if staged.stat().st_size != int(upload["total_bytes"]):
                raise DeviceUploadError("录音尚未上传完整")
            if audio_sha256(staged).lower() != str(upload["expected_sha256"]).lower():
                self.repository.fail_device_upload(upload_id, "sha256 mismatch")
                raise DeviceUploadError("录音 SHA-256 校验失败")
            if target.exists():
                if audio_sha256(target).lower() != str(upload["expected_sha256"]).lower():
                    raise DeviceUploadError("目标录音已存在但摘要不同")
                staged.unlink()
            else:
                target = publish_staged_audio(
                    staged, self.settings.recordings_dir,
                    str(upload["device_id"]), target_name,
                )
        elif not target.is_file():
            raise DeviceUploadError("上传暂存文件不存在")
        session = self.repository.find_session_by_device_upload(upload_id)
        if not session:
            try:
                session = SessionProcessor(self.settings, self.repository).create(
                    str(upload["employee_id"]), date.fromisoformat(str(upload["work_date"])),
                    target, chunk_minutes=int(upload["chunk_minutes"]),
                    device_id=str(upload["device_id"]), device_upload_id=upload_id,
                    external_recording_id=str(upload["recording_id"]),
                )
            except UniqueViolation:
                session = self.repository.find_session_by_device_upload(upload_id)
                if not session:
                    raise
        return self.repository.complete_device_upload(upload_id, str(session["id"]))

    def _active(self, upload_id: str) -> dict[str, object]:
        upload = self.repository.get_device_upload(upload_id)
        if not upload:
            raise DeviceUploadError("上传任务不存在")
        if upload["state"] != "uploading":
            raise DeviceUploadError(f"上传任务状态不可写入: {upload['state']}")
        expires = datetime.fromisoformat(str(upload["expires_at"]))
        if expires < datetime.now(timezone.utc):
            self.repository.fail_device_upload(upload_id, "expired")
            raise DeviceUploadError("上传任务已过期")
        return upload

    def _managed_path(
        self, upload: dict[str, object], *, require_file: bool = True,
    ) -> Path:
        path = Path(str(upload["staged_path"])).resolve()
        if not path.is_relative_to(self.settings.device_uploads_dir.resolve()):
            raise DeviceUploadError("上传暂存路径不在受管目录")
        if require_file and not path.is_file():
            raise DeviceUploadError("上传暂存文件不存在")
        return path
