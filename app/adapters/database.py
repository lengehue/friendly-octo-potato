"""PostgreSQL schema management and processing-job persistence."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.errors import UniqueViolation
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.models import AnalysisReport, AudioItem, JobState, ProcessingJob, TranscriptSegment


class PostgresJobRepository:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def _connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def save(self, job: ProcessingJob) -> None:
        analysis = Jsonb(job.analysis.to_dict()) if job.analysis else None
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO processing_jobs (
                    id, source_id, audio_path, audio_sha256, state, transcript,
                    analysis_json, error, metadata_json, captured_at, created_at, updated_at,
                    session_id, chunk_index, chunk_start_seconds, chunk_end_seconds,
                    audio_deleted_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                          %s, %s, %s, %s, %s)
                ON CONFLICT(id) DO UPDATE SET
                    audio_path=excluded.audio_path, audio_sha256=excluded.audio_sha256,
                    state=excluded.state, transcript=excluded.transcript,
                    analysis_json=excluded.analysis_json, error=excluded.error,
                    updated_at=excluded.updated_at, session_id=excluded.session_id,
                    chunk_index=excluded.chunk_index,
                    chunk_start_seconds=excluded.chunk_start_seconds,
                    chunk_end_seconds=excluded.chunk_end_seconds,
                    audio_deleted_at=excluded.audio_deleted_at
            """, (
                job.id, job.audio.source_id,
                str(job.audio.path.expanduser().resolve()), job.audio.sha256,
                job.state.value, job.transcript, analysis, job.error,
                Jsonb(job.audio.metadata), job.audio.captured_at,
                job.created_at, job.updated_at,
                job.session_id, job.chunk_index, job.chunk_start_seconds,
                job.chunk_end_seconds, job.audio_deleted_at,
            ))

    def get(self, job_id: str) -> ProcessingJob | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM processing_jobs WHERE id = %s", (job_id,)
            ).fetchone()
        return self._from_row(row) if row else None

    def list_recent(self, limit: int = 20) -> list[ProcessingJob]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM processing_jobs ORDER BY updated_at DESC LIMIT %s", (limit,)
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def dashboard_summary(self) -> dict[str, object]:
        """Return small aggregate values used by the management dashboard."""
        with self._connect() as connection:
            state_rows = connection.execute(
                "SELECT state, COUNT(*) AS count FROM processing_jobs GROUP BY state"
            ).fetchall()
            source_row = connection.execute(
                "SELECT COUNT(DISTINCT source_id) AS count FROM processing_jobs"
            ).fetchone()
            today_row = connection.execute(
                "SELECT COUNT(*) AS count FROM processing_jobs "
                "WHERE created_at >= date_trunc('day', now())"
            ).fetchone()
        by_state = {state.value: 0 for state in JobState}
        by_state.update({row["state"]: int(row["count"]) for row in state_rows})
        return {
            "total_jobs": sum(by_state.values()),
            "today_jobs": int(today_row["count"]),
            "source_count": int(source_row["count"]),
            "by_state": by_state,
        }

    def create_session(
        self, employee_id: str, work_date: date, original_path: Path,
        *, chunk_minutes: int = 30, device_id: str | None = None,
        device_upload_id: str | None = None,
        external_recording_id: str | None = None,
    ) -> dict[str, object]:
        session_id = uuid4().hex
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute("""
                INSERT INTO recording_sessions (
                    id, employee_id, device_id, device_upload_id,
                    external_recording_id, work_date,
                    state, original_path, chunk_minutes,
                    next_attempt_at, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, 'queued', %s, %s, %s, %s, %s)
                RETURNING *
            """, (
                session_id, employee_id, device_id, device_upload_id,
                external_recording_id, work_date, str(original_path.resolve()),
                chunk_minutes, now, now, now,
            )).fetchone()
        return self._session_payload(row)

    def device_count(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM recording_devices"
            ).fetchone()
        return int(row["count"])

    def upsert_device(
        self, device_id: str, employee_id: str, name: str, *,
        adapter: str = "http_push", enabled: bool = True,
        metadata: dict[str, object] | None = None,
        max_devices: int | None = None,
    ) -> dict[str, object]:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            if max_devices is not None:
                connection.execute(
                    "LOCK TABLE recording_devices IN SHARE ROW EXCLUSIVE MODE"
                )
                exists = connection.execute(
                    "SELECT 1 FROM recording_devices WHERE id = %s", (device_id,)
                ).fetchone()
                count = connection.execute(
                    "SELECT COUNT(*) AS count FROM recording_devices"
                ).fetchone()
                if not exists and int(count["count"]) >= max_devices:
                    raise ValueError("已达到录音设备登记上限")
            row = connection.execute("""
                INSERT INTO recording_devices (
                    id, employee_id, name, adapter, enabled, metadata_json,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    employee_id = excluded.employee_id, name = excluded.name,
                    adapter = excluded.adapter, enabled = excluded.enabled,
                    metadata_json = excluded.metadata_json, updated_at = excluded.updated_at
                RETURNING *
            """, (
                device_id, employee_id, name, adapter, enabled,
                Jsonb(metadata or {}), now, now,
            )).fetchone()
        return self._session_payload(row)

    def get_device(self, device_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM recording_devices WHERE id = %s", (device_id,)
            ).fetchone()
        return self._session_payload(row) if row else None

    def delete_device_if_unused(self, device_id: str) -> dict[str, object] | None:
        """Delete a device only while it has no recording or upload history."""
        with self._connect() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (device_id,))
            device = connection.execute(
                "SELECT * FROM recording_devices WHERE id = %s FOR UPDATE", (device_id,)
            ).fetchone()
            if not device:
                return None
            usage = connection.execute("""
                SELECT
                    (SELECT COUNT(*) FROM recording_sessions WHERE device_id = %s)
                        AS session_count,
                    (SELECT COUNT(*) FROM device_uploads WHERE device_id = %s)
                        AS upload_count
            """, (device_id, device_id)).fetchone()
            session_count = int(usage["session_count"])
            upload_count = int(usage["upload_count"])
            if session_count or upload_count:
                raise ValueError(
                    "设备已有业务历史，不能删除；请改为停用"
                    f"（班次 {session_count}，上传任务 {upload_count}）"
                )
            connection.execute(
                "DELETE FROM recording_devices WHERE id = %s", (device_id,)
            )
        result = self._session_payload(device)
        result["deleted"] = True
        return result

    def list_devices(self, limit: int = 100) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT devices.*,
                       COUNT(sessions.id) AS session_count,
                       MAX(sessions.created_at) AS last_recording_at
                FROM recording_devices AS devices
                LEFT JOIN recording_sessions AS sessions ON sessions.device_id = devices.id
                GROUP BY devices.id
                ORDER BY devices.id
                LIMIT %s
            """, (limit,)).fetchall()
        return [self._session_payload(row) for row in rows]

    def touch_device(self, device_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                UPDATE recording_devices
                SET last_seen_at = now(), updated_at = now()
                WHERE id = %s RETURNING *
            """, (device_id,)).fetchone()
        return self._session_payload(row) if row else None

    def rotate_device_credential(
        self, device_id: str, credential_hash: str, signing_public_key: str,
    ) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                UPDATE recording_devices
                SET credential_hash = %s,
                    signing_public_key = %s,
                    credential_version = credential_version + 1,
                    credential_rotated_at = now(), updated_at = now()
                WHERE id = %s RETURNING *
            """, (credential_hash, signing_public_key, device_id)).fetchone()
        return self._session_payload(row) if row else None

    def consume_device_nonce(
        self, device_id: str, nonce: str, ttl_seconds: int,
    ) -> bool:
        now = datetime.now(timezone.utc)
        try:
            with self._connect() as connection:
                connection.execute(
                    "DELETE FROM device_request_nonces WHERE expires_at < %s", (now,)
                )
                connection.execute("""
                    INSERT INTO device_request_nonces (
                        device_id, nonce, expires_at, created_at
                    ) VALUES (%s, %s, %s + (%s * interval '1 second'), %s)
                """, (device_id, nonce, now, ttl_seconds, now))
            return True
        except UniqueViolation:
            return False

    def record_device_event(
        self, device_id: str, event_type: str, success: bool,
        details: dict[str, object],
    ) -> None:
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO device_events (
                    id, device_id, event_type, success, details, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                uuid4().hex, device_id, event_type, success, Jsonb(details),
                datetime.now(timezone.utc),
            ))

    def create_device_upload(
        self, upload_id: str, device_id: str, recording_id: str, filename: str,
        work_date: date, total_bytes: int, expected_sha256: str,
        staged_path: Path, chunk_minutes: int, expires_at: datetime, *, max_open: int,
    ) -> dict[str, object]:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (device_id,))
            existing = connection.execute("""
                SELECT uploads.*, devices.employee_id
                FROM device_uploads uploads
                JOIN recording_devices devices ON devices.id = uploads.device_id
                WHERE uploads.device_id = %s AND uploads.recording_id = %s
            """, (device_id, recording_id)).fetchone()
            if existing:
                if existing["state"] == "failed" or existing["expires_at"] < now:
                    existing = connection.execute("""
                        UPDATE device_uploads
                        SET filename = %s, work_date = %s, total_bytes = %s,
                            received_bytes = 0, expected_sha256 = %s,
                            chunk_minutes = %s, state = 'uploading', error = NULL,
                            expires_at = %s, updated_at = %s
                        WHERE id = %s RETURNING *
                    """, (
                        filename, work_date, total_bytes, expected_sha256,
                        chunk_minutes, expires_at, now, existing["id"],
                    )).fetchone()
                    existing["employee_id"] = connection.execute(
                        "SELECT employee_id FROM recording_devices WHERE id = %s",
                        (device_id,),
                    ).fetchone()["employee_id"]
                    existing["restarted"] = True
                return self._session_payload(existing)
            open_row = connection.execute("""
                SELECT COUNT(*) AS count FROM device_uploads
                WHERE device_id = %s AND state = 'uploading' AND expires_at > now()
            """, (device_id,)).fetchone()
            if int(open_row["count"]) >= max_open:
                raise ValueError("该设备未完成上传数量已达到上限")
            row = connection.execute("""
                INSERT INTO device_uploads (
                    id, device_id, recording_id, filename, work_date, total_bytes,
                    received_bytes, expected_sha256, staged_path, chunk_minutes,
                    state, attempts, expires_at, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s,
                          'uploading', 0, %s, %s, %s)
                RETURNING *
            """, (
                upload_id, device_id, recording_id, filename, work_date, total_bytes,
                expected_sha256, str(staged_path), chunk_minutes, expires_at, now, now,
            )).fetchone()
            row["employee_id"] = connection.execute(
                "SELECT employee_id FROM recording_devices WHERE id = %s", (device_id,)
            ).fetchone()["employee_id"]
        return self._session_payload(row)

    def get_device_upload(self, upload_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                SELECT uploads.*, devices.employee_id
                FROM device_uploads uploads
                JOIN recording_devices devices ON devices.id = uploads.device_id
                WHERE uploads.id = %s
            """, (upload_id,)).fetchone()
        return self._session_payload(row) if row else None

    def advance_device_upload(
        self, upload_id: str, expected_offset: int, new_offset: int,
    ) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                UPDATE device_uploads
                SET received_bytes = %s, attempts = attempts + 1, updated_at = now()
                WHERE id = %s AND state = 'uploading' AND received_bytes = %s
                RETURNING *
            """, (new_offset, upload_id, expected_offset)).fetchone()
        return self._session_payload(row) if row else None

    def fail_device_upload(self, upload_id: str, error: str) -> None:
        with self._connect() as connection:
            connection.execute("""
                UPDATE device_uploads SET state = 'failed', error = %s, updated_at = now()
                WHERE id = %s
            """, (error, upload_id))

    def complete_device_upload(
        self, upload_id: str, session_id: str,
    ) -> dict[str, object]:
        with self._connect() as connection:
            row = connection.execute("""
                UPDATE device_uploads
                SET state = 'completed', session_id = %s, error = NULL, updated_at = now()
                WHERE id = %s RETURNING *
            """, (session_id, upload_id)).fetchone()
        if not row:
            raise RuntimeError("上传任务不存在")
        return self._session_payload(row)

    def find_session_by_device_upload(self, upload_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM recording_sessions WHERE device_upload_id = %s",
                (upload_id,),
            ).fetchone()
        return self._session_payload(row) if row else None

    def find_session_by_device_recording(
        self, device_id: str, recording_id: str,
    ) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                SELECT * FROM recording_sessions
                WHERE device_id = %s AND external_recording_id = %s
            """, (device_id, recording_id)).fetchone()
        return self._session_payload(row) if row else None

    def list_device_uploads(self, limit: int = 100) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT * FROM device_uploads ORDER BY updated_at DESC LIMIT %s
            """, (limit,)).fetchall()
        return [self._session_payload(row) for row in rows]

    def expired_device_uploads(self, now: datetime) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT id, staged_path FROM device_uploads
                WHERE state = 'uploading' AND expires_at < %s
            """, (now,)).fetchall()
        return [dict(row) for row in rows]

    def expire_device_upload(self, upload_id: str) -> None:
        self.fail_device_upload(upload_id, "expired")

    def update_session(self, session_id: str, **values: object) -> None:
        allowed = {
            "state", "original_sha256", "expected_chunks", "completed_chunks",
            "failed_chunks", "transcript", "analysis_json", "error", "audio_deleted_at",
            "transcript_segments_json", "transcript_deleted_at", "analysis_deleted_at",
            "lease_until", "worker_id", "next_attempt_at",
        }
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"不支持的班次字段: {', '.join(sorted(unknown))}")
        if not values:
            return
        assignments = [sql.SQL("{} = %s").format(sql.Identifier(key)) for key in values]
        assignments.append(sql.SQL("updated_at = %s"))
        parameters = [
            Jsonb(value) if key in {"analysis_json", "transcript_segments_json"}
            and value is not None else value
            for key, value in values.items()
        ]
        parameters.extend([datetime.now(timezone.utc), session_id])
        with self._connect() as connection:
            connection.execute(
                sql.SQL("UPDATE recording_sessions SET {} WHERE id = %s").format(
                    sql.SQL(", ").join(assignments)
                ),
                parameters,
            )

    def get_session(self, session_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM recording_sessions WHERE id = %s", (session_id,)
            ).fetchone()
        return self._session_payload(row) if row else None

    def list_sessions(self, limit: int = 50) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM recording_sessions ORDER BY created_at DESC LIMIT %s",
                (limit,),
            ).fetchall()
        return [self._session_payload(row) for row in rows]

    def session_jobs(self, session_id: str) -> list[ProcessingJob]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM processing_jobs WHERE session_id = %s "
                "ORDER BY chunk_index", (session_id,)
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def claim_next_session(
        self, worker_id: str, *, lease_seconds: int, max_attempts: int,
    ) -> dict[str, object] | None:
        """Atomically lease one queued or interrupted shift to a worker."""
        with self._connect() as connection:
            row = connection.execute("""
                WITH candidate AS (
                    SELECT id FROM recording_sessions
                    WHERE attempts < %s
                      AND next_attempt_at <= now()
                      AND (
                        state IN ('queued', 'received') OR
                        (state IN ('splitting', 'processing', 'analyzing')
                         AND (lease_until IS NULL OR lease_until < now()))
                      )
                    ORDER BY created_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE recording_sessions AS sessions
                SET state = 'processing', worker_id = %s,
                    lease_until = now() + (%s * interval '1 second'),
                    attempts = attempts + 1, error = NULL, updated_at = now()
                FROM candidate
                WHERE sessions.id = candidate.id
                RETURNING sessions.*
            """, (max_attempts, worker_id, lease_seconds)).fetchone()
        return self._session_payload(row) if row else None

    def heartbeat_session(self, session_id: str, worker_id: str, lease_seconds: int) -> None:
        with self._connect() as connection:
            connection.execute("""
                UPDATE recording_sessions
                SET lease_until = now() + (%s * interval '1 second'), updated_at = now()
                WHERE id = %s AND worker_id = %s
            """, (lease_seconds, session_id, worker_id))

    def save_transcript_segments(
        self, session_id: str, segments: list[TranscriptSegment],
    ) -> None:
        self.update_session(
            session_id,
            transcript_segments_json=[{
                "text": item.text,
                "start_seconds": item.start_seconds,
                "end_seconds": item.end_seconds,
                "speaker": item.speaker,
                "timing_source": item.timing_source,
                "chunk_index": item.chunk_index,
            } for item in segments],
        )

    def create_analysis_reviews(
        self, session_id: str, findings: list[dict[str, object]],
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            for finding in findings:
                finding_key = str(finding["finding_key"])
                connection.execute("""
                    INSERT INTO analysis_reviews (
                        id, session_id, finding_key, finding_type, finding_text,
                        evidence_text, start_seconds, end_seconds, speaker,
                        status, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                              'pending', %s, %s)
                    ON CONFLICT (session_id, finding_key) DO NOTHING
                """, (
                    uuid4().hex, session_id, finding_key, finding["finding_type"],
                    finding["finding_text"], finding.get("evidence_text", ""),
                    finding.get("start_seconds"), finding.get("end_seconds"),
                    finding.get("speaker"), now, now,
                ))

    def list_reviews(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, object]]:
        query = """
            SELECT reviews.*, sessions.employee_id, sessions.work_date,
                   sessions.audio_deleted_at
            FROM analysis_reviews AS reviews
            JOIN recording_sessions AS sessions ON sessions.id = reviews.session_id
        """
        params: list[object] = []
        if status:
            query += " WHERE reviews.status = %s"
            params.append(status)
        query += " ORDER BY reviews.updated_at DESC LIMIT %s"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._session_payload(row) for row in rows]

    def update_review(
        self, review_id: str, *, status: str, reviewer: str, comment: str,
    ) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute("""
                UPDATE analysis_reviews
                SET status = %s, reviewer = %s, comment = %s, updated_at = now()
                WHERE id = %s RETURNING *
            """, (status, reviewer, comment, review_id)).fetchone()
        return self._session_payload(row) if row else None

    def get_review(self, review_id: str) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM analysis_reviews WHERE id = %s", (review_id,)
            ).fetchone()
        return self._session_payload(row) if row else None

    def data_retention_candidates(
        self, transcript_cutoff: datetime, analysis_cutoff: datetime,
    ) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT id AS session_id,
                       (transcript <> '' OR transcript_segments_json <> '[]'::jsonb)
                           AND transcript_deleted_at IS NULL
                           AND created_at < %s AS transcript_due,
                       analysis_json IS NOT NULL AND analysis_deleted_at IS NULL
                           AND created_at < %s AS analysis_due
                FROM recording_sessions
                WHERE NOT EXISTS (
                    SELECT 1 FROM analysis_reviews r
                    WHERE r.session_id = recording_sessions.id
                      AND r.status IN ('pending', 'appealed')
                )
                  AND ((created_at < %s AND transcript_deleted_at IS NULL)
                    OR (created_at < %s AND analysis_deleted_at IS NULL))
            """, (
                transcript_cutoff, analysis_cutoff,
                transcript_cutoff, analysis_cutoff,
            )).fetchall()
        return [dict(row) for row in rows if row["transcript_due"] or row["analysis_due"]]

    def clear_retained_data(
        self, candidate: dict[str, object], deleted_at: datetime,
    ) -> list[str]:
        removed: list[str] = []
        session_id = str(candidate["session_id"])
        with self._connect() as connection:
            if candidate.get("transcript_due"):
                connection.execute("""
                    UPDATE recording_sessions SET transcript = '',
                        transcript_segments_json = '[]'::jsonb,
                        transcript_deleted_at = %s, updated_at = %s WHERE id = %s
                """, (deleted_at, deleted_at, session_id))
                connection.execute(
                    "UPDATE processing_jobs SET transcript = '' WHERE session_id = %s",
                    (session_id,),
                )
                removed.append("transcript")
            if candidate.get("analysis_due"):
                connection.execute("""
                    UPDATE recording_sessions SET analysis_json = NULL,
                        analysis_deleted_at = %s, updated_at = %s WHERE id = %s
                """, (deleted_at, deleted_at, session_id))
                connection.execute(
                    "DELETE FROM analysis_reviews WHERE session_id = %s", (session_id,)
                )
                removed.append("analysis")
            for data_type in removed:
                connection.execute("""
                    INSERT INTO data_retention_events (
                        id, session_id, data_type, reason, deleted_at
                    ) VALUES (%s, %s, %s, %s, %s)
                """, (uuid4().hex, session_id, data_type, "retention-policy", deleted_at))
        return removed

    def mark_job_audio_deleted(self, job_id: str, deleted_at: datetime) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE processing_jobs SET audio_deleted_at = %s WHERE id = %s",
                (deleted_at, job_id),
            )

    def audio_retention_candidates(self, cutoff: datetime) -> list[dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT 'session' AS kind, id AS record_id, NULL::text AS job_id,
                       id AS session_id, original_path AS path,
                       original_sha256 AS audio_sha256
                FROM recording_sessions
                WHERE created_at < %s AND audio_deleted_at IS NULL
                  AND state NOT IN ('queued', 'received', 'splitting', 'processing', 'analyzing')
                UNION ALL
                SELECT 'job' AS kind, id AS record_id, id AS job_id,
                       NULL::text AS session_id, audio_path AS path,
                       audio_sha256
                FROM processing_jobs
                WHERE session_id IS NULL AND captured_at < %s
                  AND audio_deleted_at IS NULL AND state IN ('completed', 'failed')
                ORDER BY path
            """, (cutoff, cutoff)).fetchall()
        return [dict(row) for row in rows]

    def record_audio_deletion(
        self, candidate: dict[str, object], bytes_deleted: int, deleted_at: datetime,
        *, reason: str,
    ) -> None:
        with self._connect() as connection:
            if candidate["kind"] == "session":
                connection.execute(
                    "UPDATE recording_sessions SET audio_deleted_at = %s, updated_at = %s "
                    "WHERE id = %s", (deleted_at, deleted_at, candidate["record_id"]),
                )
            else:
                connection.execute(
                    "UPDATE processing_jobs SET audio_deleted_at = %s WHERE id = %s",
                    (deleted_at, candidate["record_id"]),
                )
            connection.execute("""
                INSERT INTO audio_retention_events (
                    id, session_id, job_id, audio_sha256,
                    bytes_deleted, reason, deleted_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                uuid4().hex, candidate.get("session_id"), candidate.get("job_id"),
                candidate.get("audio_sha256") or "", bytes_deleted, reason, deleted_at,
            ))

    @staticmethod
    def _session_payload(row: dict[str, Any]) -> dict[str, object]:
        result = dict(row)
        for key, value in list(result.items()):
            if isinstance(value, (datetime, date)):
                result[key] = value.isoformat()
        return result

    def has_completed_audio(self, path: Path, sha256: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM processing_jobs WHERE audio_path = %s "
                "AND audio_sha256 = %s AND state = %s LIMIT 1",
                (str(path.expanduser().resolve()), sha256, JobState.COMPLETED.value),
            ).fetchone()
        return row is not None

    def attempt_count(self, path: Path, sha256: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS attempts FROM processing_jobs "
                "WHERE audio_path = %s AND audio_sha256 = %s",
                (str(path.expanduser().resolve()), sha256),
            ).fetchone()
        return int(row["attempts"])

    @staticmethod
    def _from_row(row: dict[str, Any]) -> ProcessingJob:
        analysis_data = row["analysis_json"]
        metadata = row["metadata_json"]
        if isinstance(analysis_data, str):
            analysis_data = json.loads(analysis_data)
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        return ProcessingJob(
            id=row["id"],
            audio=AudioItem(
                path=Path(row["audio_path"]), source_id=row["source_id"],
                sha256=row["audio_sha256"],
                captured_at=row["captured_at"].isoformat(), metadata=metadata,
            ),
            state=JobState(row["state"]), transcript=row["transcript"],
            analysis=AnalysisReport(**analysis_data) if analysis_data else None,
            error=row["error"], created_at=row["created_at"].isoformat(),
            updated_at=row["updated_at"].isoformat(),
            session_id=row.get("session_id"), chunk_index=row.get("chunk_index"),
            chunk_start_seconds=row.get("chunk_start_seconds"),
            chunk_end_seconds=row.get("chunk_end_seconds"),
            audio_deleted_at=(
                row["audio_deleted_at"].isoformat() if row.get("audio_deleted_at") else None
            ),
        )


def initialize_database(
    database_url: str,
    embedding_dimensions: int,
    *,
    runtime_role: str | None = None,
    readonly_role: str | None = None,
) -> None:
    """Create application schema with a migration-owner connection."""
    with psycopg.connect(database_url) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS processing_jobs (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL, audio_path TEXT NOT NULL,
                audio_sha256 TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
                transcript TEXT NOT NULL DEFAULT '', analysis_json JSONB, error TEXT,
                metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                captured_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("ALTER TABLE processing_jobs ADD COLUMN IF NOT EXISTS session_id TEXT")
        connection.execute("ALTER TABLE processing_jobs ADD COLUMN IF NOT EXISTS chunk_index INTEGER")
        connection.execute("ALTER TABLE processing_jobs ADD COLUMN IF NOT EXISTS chunk_start_seconds DOUBLE PRECISION")
        connection.execute("ALTER TABLE processing_jobs ADD COLUMN IF NOT EXISTS chunk_end_seconds DOUBLE PRECISION")
        connection.execute("ALTER TABLE processing_jobs ADD COLUMN IF NOT EXISTS audio_deleted_at TIMESTAMPTZ")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS recording_sessions (
                id TEXT PRIMARY KEY, employee_id TEXT NOT NULL, work_date DATE NOT NULL,
                state TEXT NOT NULL, original_path TEXT NOT NULL,
                original_sha256 TEXT NOT NULL DEFAULT '', expected_chunks INTEGER NOT NULL DEFAULT 0,
                completed_chunks INTEGER NOT NULL DEFAULT 0, failed_chunks INTEGER NOT NULL DEFAULT 0,
                transcript TEXT NOT NULL DEFAULT '', analysis_json JSONB, error TEXT,
                audio_deleted_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS chunk_minutes INTEGER NOT NULL DEFAULT 30")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS device_id TEXT")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS device_upload_id TEXT")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS external_recording_id TEXT")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now()")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS worker_id TEXT")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS transcript_segments_json JSONB NOT NULL DEFAULT '[]'::jsonb")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS transcript_deleted_at TIMESTAMPTZ")
        connection.execute("ALTER TABLE recording_sessions ADD COLUMN IF NOT EXISTS analysis_deleted_at TIMESTAMPTZ")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS recording_devices (
                id TEXT PRIMARY KEY, employee_id TEXT NOT NULL, name TEXT NOT NULL,
                adapter TEXT NOT NULL DEFAULT 'http_push', enabled BOOLEAN NOT NULL DEFAULT TRUE,
                metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                last_seen_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("ALTER TABLE recording_devices ADD COLUMN IF NOT EXISTS credential_hash TEXT")
        connection.execute("ALTER TABLE recording_devices ADD COLUMN IF NOT EXISTS signing_public_key TEXT")
        connection.execute("ALTER TABLE recording_devices ADD COLUMN IF NOT EXISTS credential_version INTEGER NOT NULL DEFAULT 0")
        connection.execute("ALTER TABLE recording_devices ADD COLUMN IF NOT EXISTS credential_rotated_at TIMESTAMPTZ")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS device_request_nonces (
                device_id TEXT NOT NULL REFERENCES recording_devices(id) ON DELETE CASCADE,
                nonce TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
                created_at TIMESTAMPTZ NOT NULL, PRIMARY KEY (device_id, nonce)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS device_events (
                id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES recording_devices(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL, success BOOLEAN NOT NULL,
                details JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS device_uploads (
                id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL REFERENCES recording_devices(id) ON DELETE CASCADE,
                recording_id TEXT NOT NULL, filename TEXT NOT NULL, work_date DATE NOT NULL,
                total_bytes BIGINT NOT NULL, received_bytes BIGINT NOT NULL DEFAULT 0,
                expected_sha256 TEXT NOT NULL, staged_path TEXT NOT NULL,
                chunk_minutes INTEGER NOT NULL DEFAULT 30, state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, session_id TEXT, error TEXT,
                expires_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL, UNIQUE(device_id, recording_id)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS analysis_reviews (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES recording_sessions(id) ON DELETE CASCADE,
                finding_key TEXT NOT NULL, finding_type TEXT NOT NULL, finding_text TEXT NOT NULL,
                evidence_text TEXT NOT NULL DEFAULT '', start_seconds DOUBLE PRECISION,
                end_seconds DOUBLE PRECISION, speaker TEXT, status TEXT NOT NULL DEFAULT 'pending',
                reviewer TEXT NOT NULL DEFAULT '', comment TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
                UNIQUE(session_id, finding_key)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS data_retention_events (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                data_type TEXT NOT NULL, reason TEXT NOT NULL,
                deleted_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS audio_retention_events (
                id TEXT PRIMARY KEY, session_id TEXT, job_id TEXT,
                audio_sha256 TEXT NOT NULL DEFAULT '', bytes_deleted BIGINT NOT NULL,
                reason TEXT NOT NULL, deleted_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_chunks (
                id TEXT PRIMARY KEY, source TEXT NOT NULL, checksum TEXT NOT NULL,
                chunk_index INTEGER NOT NULL, content TEXT NOT NULL,
                embedding_model TEXT NOT NULL,
                embedding VECTOR(%s) NOT NULL, created_at TIMESTAMPTZ NOT NULL
            )
        """ % embedding_dimensions)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS app_users (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS user_roles (
                user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                role TEXT NOT NULL, PRIMARY KEY (user_id, role)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                actor_user_id TEXT REFERENCES app_users(id) ON DELETE SET NULL,
                action TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT,
                success BOOLEAN NOT NULL, details JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL
            )
        """)
        statements = (
            "CREATE INDEX IF NOT EXISTS idx_jobs_updated ON processing_jobs(updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_audio_fingerprint ON processing_jobs(audio_path, audio_sha256, state)",
            "CREATE INDEX IF NOT EXISTS idx_jobs_session ON processing_jobs(session_id, chunk_index)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_created ON recording_sessions(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_employee_date ON recording_sessions(employee_id, work_date DESC)",
            "CREATE INDEX IF NOT EXISTS idx_sessions_device_date ON recording_sessions(device_id, work_date DESC)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_device_upload ON recording_sessions(device_upload_id) WHERE device_upload_id IS NOT NULL",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_device_recording ON recording_sessions(device_id, external_recording_id) WHERE external_recording_id IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS idx_sessions_queue ON recording_sessions(state, next_attempt_at, lease_until)",
            "CREATE INDEX IF NOT EXISTS idx_reviews_status ON analysis_reviews(status, updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_device_uploads_state ON device_uploads(state, updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_device_events_created ON device_events(device_id, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_source ON knowledge_chunks(source)",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_embedding_hnsw ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)",
            "CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC)",
        )
        for statement in statements:
            connection.execute(statement)
        tables = sql.SQL(", ").join(map(sql.Identifier, (
            "processing_jobs", "recording_sessions", "audio_retention_events",
            "analysis_reviews", "data_retention_events", "recording_devices",
            "device_request_nonces", "device_events", "device_uploads",
            "knowledge_chunks", "app_users", "user_roles", "audit_logs",
        )))
        if runtime_role:
            connection.execute(sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}"
            ).format(tables, sql.Identifier(runtime_role)))
        if readonly_role:
            connection.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(
                tables, sql.Identifier(readonly_role)
            ))
