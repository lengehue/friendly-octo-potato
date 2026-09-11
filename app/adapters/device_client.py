"""Reference client for a recorder gateway with a persistent local outbox.

This SQLite file belongs on the recording device, not to the Listening Agent
server. The server remains PostgreSQL-only.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import random
import secrets
import sqlite3
import time
from typing import Any

import httpx

from app.audio_files import audio_sha256
from app.device_security import DeviceSecurityManager


class DeviceOutbox:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path.expanduser().resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS recording_outbox (
                    recording_id TEXT PRIMARY KEY, path TEXT NOT NULL,
                    work_date TEXT NOT NULL, sha256 TEXT NOT NULL,
                    total_bytes INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT NOT NULL,
                    upload_id TEXT, last_error TEXT, updated_at TEXT NOT NULL
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def enqueue(self, recording_id: str, path: Path, work_date: date) -> None:
        source = path.expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO recording_outbox (
                    recording_id, path, work_date, sha256, total_bytes,
                    state, next_attempt_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'ready', ?, ?)
                ON CONFLICT(recording_id) DO NOTHING
            """, (
                recording_id, str(source), work_date.isoformat(), audio_sha256(source),
                source.stat().st_size, now, now,
            ))

    def next_due(self) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("""
                SELECT * FROM recording_outbox
                WHERE state IN ('ready', 'waiting_retry') AND next_attempt_at <= ?
                ORDER BY next_attempt_at LIMIT 1
            """, (datetime.now(timezone.utc).isoformat(),)).fetchone()
        return dict(row) if row else None

    def set_upload_id(self, recording_id: str, upload_id: str) -> None:
        self._update(recording_id, state="ready", upload_id=upload_id, last_error=None)

    def clear_upload_id(self, recording_id: str) -> None:
        self._update(recording_id, state="ready", upload_id=None)

    def complete(self, recording_id: str) -> None:
        self._update(recording_id, state="confirmed", last_error=None)

    def fail(self, recording_id: str, error: str, attempts: int) -> None:
        self._update(
            recording_id, state="failed", attempts=attempts, last_error=error[:1000]
        )

    def retry(self, recording_id: str, error: str, attempts: int) -> None:
        delay = min(300.0, 2 ** min(attempts, 8))
        delay *= random.uniform(0.8, 1.2)
        next_attempt = datetime.now(timezone.utc) + timedelta(seconds=delay)
        self._update(
            recording_id, state="waiting_retry", attempts=attempts,
            next_attempt_at=next_attempt.isoformat(), last_error=error[:1000],
        )

    def _update(self, recording_id: str, **values: object) -> None:
        values["updated_at"] = datetime.now(timezone.utc).isoformat()
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE recording_outbox SET {assignments} WHERE recording_id = ?",
                [*values.values(), recording_id],
            )


class ReliableDeviceClient:
    def __init__(
        self, base_url: str, device_id: str, token: str,
        outbox: DeviceOutbox, *, chunk_bytes: int = 8 * 1024 ** 2,
        timeout: float = 60.0, max_attempts: int = 20,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.device_id = device_id
        self.token = token
        self.outbox = outbox
        self.chunk_bytes = chunk_bytes
        self.max_attempts = max_attempts
        self.client = httpx.Client(timeout=timeout)

    def _headers(self, method: str, path: str, content: bytes = b"") -> dict[str, str]:
        timestamp = str(int(time.time()))
        nonce = secrets.token_urlsafe(18)
        digest = hashlib.sha256(content).hexdigest()
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Device-Timestamp": timestamp,
            "X-Device-Nonce": nonce,
            "X-Content-SHA256": digest,
            "X-Device-Signature": DeviceSecurityManager.sign_request(
                self.token, method, path, timestamp, nonce, digest
            ),
        }

    def heartbeat(self) -> dict[str, object]:
        path = f"/api/devices/{self.device_id}/heartbeat"
        response = self.client.post(f"{self.base_url}{path}", headers=self._headers("POST", path))
        response.raise_for_status()
        return response.json()

    def run_once(self) -> bool:
        item = self.outbox.next_due()
        if not item:
            return False
        attempts = int(item["attempts"]) + 1
        try:
            self._upload(item)
            self.outbox.complete(str(item["recording_id"]))
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in {400, 401, 403, 413, 422}:
                self.outbox.fail(str(item["recording_id"]), str(exc), attempts)
            elif attempts >= self.max_attempts:
                self.outbox.fail(str(item["recording_id"]), str(exc), attempts)
            else:
                self.outbox.retry(str(item["recording_id"]), str(exc), attempts)
        except (OSError, httpx.HTTPError, ValueError) as exc:
            if attempts >= self.max_attempts:
                self.outbox.fail(str(item["recording_id"]), str(exc), attempts)
            else:
                self.outbox.retry(str(item["recording_id"]), str(exc), attempts)
        return True

    def _upload(self, item: dict[str, Any]) -> None:
        path = Path(str(item["path"]))
        upload_id = item.get("upload_id")
        if not upload_id:
            route = f"/api/devices/{self.device_id}/uploads"
            body = json.dumps({
                "recording_id": item["recording_id"], "filename": path.name,
                "work_date": item["work_date"], "total_bytes": item["total_bytes"],
                "sha256": item["sha256"], "chunk_minutes": 30,
            }, sort_keys=True, separators=(",", ":")).encode()
            response = self.client.post(
                f"{self.base_url}{route}",
                headers={**self._headers("POST", route, body), "Content-Type": "application/json"},
                content=body,
            )
            response.raise_for_status()
            upload_id = response.json()["id"]
            self.outbox.set_upload_id(str(item["recording_id"]), str(upload_id))
        route = f"/api/devices/{self.device_id}/uploads/{upload_id}"
        endpoint = f"{self.base_url}{route}"
        response = self.client.head(endpoint, headers=self._headers("HEAD", route))
        if response.status_code in {404, 410}:
            self.outbox.clear_upload_id(str(item["recording_id"]))
            raise ValueError("服务端上传任务不存在，将重新创建")
        response.raise_for_status()
        upload_state = response.headers.get("Upload-State", "uploading")
        if upload_state == "completed":
            return
        if upload_state != "uploading":
            self.outbox.clear_upload_id(str(item["recording_id"]))
            raise ValueError(f"服务器上传状态需要重新创建: {upload_state}")
        offset = int(response.headers["Upload-Offset"])
        with path.open("rb") as source:
            source.seek(offset)
            while content := source.read(self.chunk_bytes):
                headers = self._headers("PATCH", route, content)
                headers["Upload-Offset"] = str(offset)
                headers["Content-Type"] = "application/offset+octet-stream"
                response = self.client.patch(endpoint, headers=headers, content=content)
                response.raise_for_status()
                offset = int(response.headers["Upload-Offset"])
        complete_route = f"{route}/complete"
        response = self.client.post(
            f"{self.base_url}{complete_route}",
            headers=self._headers("POST", complete_route),
        )
        response.raise_for_status()
