"""Long-shift recording segmentation, aggregation, storage and retention."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import threading
from uuid import uuid4

from app.adapters.database import PostgresJobRepository
from app.audio_files import SUPPORTED_AUDIO_SUFFIXES, audio_sha256
from app.config import Settings
from app.factory import build_analyzer, build_knowledge, build_pipeline, build_repository
from app.models import JobState, TranscriptSegment
from app.retrieval import retrieve_for_analysis


@dataclass(frozen=True)
class AudioSegment:
    path: Path
    index: int
    start_seconds: float
    end_seconds: float


class FFmpegSegmenter:
    """Normalize long audio into bounded 16 kHz mono FLAC chunks."""

    def __init__(self, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    def duration(self, path: Path) -> float:
        try:
            result = subprocess.run([
                self.ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ], check=True, capture_output=True, text=True)
            return max(0.0, float(result.stdout.strip()))
        except FileNotFoundError as exc:
            raise RuntimeError("找不到 ffprobe，请先安装 FFmpeg") from exc
        except (subprocess.CalledProcessError, ValueError) as exc:
            raise RuntimeError(f"无法读取录音时长: {path.name}") from exc

    def split(
        self, source: Path, output_dir: Path, *, chunk_minutes: int,
        overlap_seconds: int = 5, silence_window_seconds: int = 120,
        silence_noise_db: int = -35, silence_min_seconds: float = 0.8,
    ) -> list[AudioSegment]:
        if source.suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
            raise ValueError(f"不支持的录音格式: {source.suffix}")
        output_dir.mkdir(parents=True, exist_ok=True)
        for old_chunk in output_dir.glob("chunk-*.flac"):
            old_chunk.unlink()
        total_duration = self.duration(source)
        chunk_seconds = chunk_minutes * 60
        if total_duration <= 0:
            raise RuntimeError("录音时长为 0，无法分片")
        silences = self._silence_midpoints(
            source, noise_db=silence_noise_db, min_seconds=silence_min_seconds
        )
        boundaries = [0.0]
        target = float(chunk_seconds)
        while target < total_duration:
            nearby = [
                point for point in silences
                if target - silence_window_seconds <= point <= target + silence_window_seconds
                and point > boundaries[-1] + 30
            ]
            boundary = min(nearby, key=lambda point: abs(point - target)) if nearby else target
            boundaries.append(min(boundary, total_duration))
            target = boundaries[-1] + chunk_seconds
        boundaries.append(total_duration)

        segments: list[AudioSegment] = []
        for index, (boundary_start, boundary_end) in enumerate(zip(boundaries, boundaries[1:])):
            start = max(0.0, boundary_start - (overlap_seconds if index else 0))
            end = min(total_duration, boundary_end)
            path = output_dir / f"chunk-{index:04d}.flac"
            try:
                subprocess.run([
                    self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-ss", f"{start:.3f}", "-i", str(source),
                    "-t", f"{end - start:.3f}", "-map", "0:a:0",
                    "-ar", "16000", "-ac", "1", "-c:a", "flac", str(path),
                ], check=True, capture_output=True, text=True)
            except FileNotFoundError as exc:
                raise RuntimeError("找不到 ffmpeg，请先安装 FFmpeg") from exc
            except subprocess.CalledProcessError as exc:
                message = (exc.stderr or "FFmpeg 分片失败").strip()[-2000:]
                raise RuntimeError(message) from exc
            segments.append(AudioSegment(path, index, start, end))
        return segments

    def _silence_midpoints(
        self, source: Path, *, noise_db: int, min_seconds: float,
    ) -> list[float]:
        try:
            result = subprocess.run([
                self.ffmpeg, "-hide_banner", "-nostdin", "-i", str(source),
                "-af", f"silencedetect=noise={noise_db}dB:d={min_seconds}",
                "-f", "null", "-",
            ], check=False, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise RuntimeError("找不到 ffmpeg，请先安装 FFmpeg") from exc
        starts = [float(value) for value in re.findall(r"silence_start:\s*([0-9.]+)", result.stderr)]
        ends = [float(value) for value in re.findall(r"silence_end:\s*([0-9.]+)", result.stderr)]
        return [(start + end) / 2 for start, end in zip(starts, ends) if end >= start]


class SessionProcessor:
    def __init__(
        self, settings: Settings, repository: PostgresJobRepository | None = None,
        segmenter: FFmpegSegmenter | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository or build_repository(settings)
        self.segmenter = segmenter or FFmpegSegmenter()

    def create(
        self, employee_id: str, work_date: date, original_path: Path,
        *, chunk_minutes: int | None = None, device_id: str | None = None,
        device_upload_id: str | None = None,
        external_recording_id: str | None = None,
    ) -> dict[str, object]:
        normalized = employee_id.strip()
        if (
            not normalized or normalized in {".", ".."}
            or Path(normalized).name != normalized
        ):
            raise ValueError("员工/设备标识必须是非空的单层名称")
        source = original_path.expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"找不到班次录音: {source}")
        if source.suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
            raise ValueError(f"不支持的录音格式: {source.suffix}")
        recordings_root = self.settings.recordings_dir.resolve()
        managed = source
        copied = False
        if not source.is_relative_to(recordings_root):
            target_dir = recordings_root / normalized
            target_dir.mkdir(parents=True, exist_ok=True)
            managed = target_dir / f"{uuid4().hex[:12]}-{source.name}"
            staged = managed.with_name(f"{managed.name}.part")
            try:
                shutil.copy2(source, staged)
                staged.rename(managed)
                copied = True
            except Exception:
                staged.unlink(missing_ok=True)
                managed.unlink(missing_ok=True)
                raise
        try:
            return self.repository.create_session(
                normalized, work_date, managed,
                chunk_minutes=chunk_minutes or self.settings.session_chunk_minutes,
                device_id=device_id,
                device_upload_id=device_upload_id,
                external_recording_id=external_recording_id,
            )
        except Exception:
            if copied:
                managed.unlink(missing_ok=True)
            raise

    def process(
        self, session_id: str, original_path: Path, *, chunk_minutes: int,
        worker_id: str | None = None,
    ) -> None:
        chunk_dir = self.settings.staging_dir / session_id
        completed = 0
        failed = 0
        try:
            self.repository.update_session(
                session_id, state="splitting", original_sha256=audio_sha256(original_path)
            )
            segments = self.segmenter.split(
                original_path, chunk_dir, chunk_minutes=chunk_minutes,
                overlap_seconds=self.settings.session_chunk_overlap_seconds,
                silence_window_seconds=self.settings.session_silence_window_seconds,
                silence_noise_db=self.settings.session_silence_noise_db,
                silence_min_seconds=self.settings.session_silence_min_seconds,
            )
            self.repository.update_session(
                session_id, state="processing", expected_chunks=len(segments)
            )
            pipeline = build_pipeline(self.settings)
            session = self.repository.get_session(session_id)
            if not session:
                raise RuntimeError("班次任务不存在")
            existing = {
                job.chunk_index: job for job in self.repository.session_jobs(session_id)
                if job.chunk_index is not None and job.state == JobState.COMPLETED
            }
            for segment in segments:
                if worker_id:
                    self.repository.heartbeat_session(
                        session_id, worker_id, self.settings.session_lease_seconds
                    )
                if segment.index in existing:
                    completed += 1
                    segment.path.unlink(missing_ok=True)
                    continue
                try:
                    job = pipeline.process(
                        segment.path, source_id=str(session["employee_id"]),
                        session_id=session_id, chunk_index=segment.index,
                        chunk_start_seconds=segment.start_seconds,
                        chunk_end_seconds=segment.end_seconds,
                        audio_metadata={
                            "employee_id": str(session["employee_id"]),
                            "device_id": session.get("device_id"),
                            "attribution_method": (
                                "device_assignment" if session.get("device_id")
                                else "manual_assignment"
                            ),
                        },
                        analyze=False,
                    )
                except Exception:
                    failed += 1
                else:
                    completed += 1
                    segment.path.unlink()
                    deleted_at = datetime.now(timezone.utc)
                    self.repository.mark_job_audio_deleted(job.id, deleted_at)
                self.repository.update_session(
                    session_id, completed_chunks=completed, failed_chunks=failed
                )

            jobs_by_index = {}
            for job in self.repository.session_jobs(session_id):
                if job.transcript and job.state == JobState.COMPLETED:
                    jobs_by_index[job.chunk_index] = job
            jobs = [jobs_by_index[key] for key in sorted(jobs_by_index) if key is not None]
            if not jobs:
                self.repository.update_session(
                    session_id, state="failed", error="所有录音分片均处理失败"
                )
                return
            transcript, transcript_segments = self._merge_jobs(jobs)
            self.repository.save_transcript_segments(session_id, transcript_segments)
            self.repository.update_session(session_id, state="analyzing", transcript=transcript)
            knowledge = build_knowledge(self.settings)
            context = retrieve_for_analysis(
                knowledge, transcript, limit=self.settings.rag_top_k
            )
            report = build_analyzer(self.settings).analyze(transcript, context)
            final_state = "completed" if failed == 0 else "partial"
            self.repository.update_session(
                session_id, state=final_state, transcript=transcript,
                analysis_json=asdict(report),
                error=(f"{failed} 个分片处理失败" if failed else None),
                lease_until=None, worker_id=None,
            )
            self.repository.create_analysis_reviews(
                session_id, self._review_findings(report.responsibility_risks, transcript_segments)
            )
        except Exception as exc:
            session = self.repository.get_session(session_id)
            attempts = int(session.get("attempts", 0)) if session else 0
            retryable = bool(worker_id and attempts < self.settings.session_max_attempts)
            retry_at = datetime.now(timezone.utc) + timedelta(
                seconds=min(300, 30 * (2 ** max(0, attempts - 1)))
            )
            self.repository.update_session(
                session_id, state="queued" if retryable else "failed",
                error=str(exc), lease_until=None, worker_id=None,
                next_attempt_at=retry_at if retryable else datetime.now(timezone.utc),
            )
        finally:
            self._remove_empty_tree(chunk_dir)

    @staticmethod
    def _clock(seconds: float | None) -> str:
        total = max(0, int(seconds or 0))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    @classmethod
    def _merge_jobs(cls, jobs: list[object]) -> tuple[str, list[TranscriptSegment]]:
        merged_parts: list[str] = []
        sentences: list[TranscriptSegment] = []
        previous = ""
        for job in jobs:
            text = cls._remove_overlap(previous, str(job.transcript).strip())
            if not text:
                continue
            start = float(job.chunk_start_seconds or 0)
            end = float(job.chunk_end_seconds or start)
            merged_parts.append(f"[{cls._clock(start)}-{cls._clock(end)}]\n{text}")
            sentences.extend(cls._sentence_segments(
                text, start, end, chunk_index=job.chunk_index
            ))
            previous = (previous + text)[-500:]
        return "\n\n".join(merged_parts), sentences

    @staticmethod
    def _remove_overlap(previous: str, current: str, *, maximum: int = 240) -> str:
        """Remove the exact duplicated suffix introduced by overlapping audio."""
        left = re.sub(r"\s+", "", previous)[-maximum:]
        right = re.sub(r"\s+", "", current)[:maximum]
        for size in range(min(len(left), len(right)), 5, -1):
            if left[-size:] == right[:size]:
                consumed = 0
                chars = 0
                while consumed < len(current) and chars < size:
                    if not current[consumed].isspace():
                        chars += 1
                    consumed += 1
                return current[consumed:].lstrip(" ，,。.!！?？;；")
        return current

    @staticmethod
    def _sentence_segments(
        text: str, start: float, end: float, *, chunk_index: int | None,
    ) -> list[TranscriptSegment]:
        parts = [part.strip() for part in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]?", text) if part.strip()]
        if not parts:
            return []
        weights = [max(1, len(re.sub(r"\s+", "", part))) for part in parts]
        total = sum(weights)
        cursor = start
        result: list[TranscriptSegment] = []
        for index, (part, weight) in enumerate(zip(parts, weights)):
            part_end = end if index == len(parts) - 1 else cursor + (end - start) * weight / total
            result.append(TranscriptSegment(
                text=part, start_seconds=cursor, end_seconds=part_end,
                timing_source="estimated", chunk_index=chunk_index,
            ))
            cursor = part_end
        return result

    @staticmethod
    def _review_findings(
        risks: list[str], segments: list[TranscriptSegment],
    ) -> list[dict[str, object]]:
        findings: list[dict[str, object]] = []
        for risk in risks:
            risk_chars = set(re.sub(r"\s+", "", risk))
            best = max(
                segments,
                key=lambda segment: len(risk_chars & set(re.sub(r"\s+", "", segment.text))),
                default=None,
            )
            key = hashlib.sha256(risk.encode("utf-8")).hexdigest()
            findings.append({
                "finding_key": key, "finding_type": "responsibility_risk",
                "finding_text": risk,
                "evidence_text": best.text if best else "",
                "start_seconds": best.start_seconds if best else None,
                "end_seconds": best.end_seconds if best else None,
                "speaker": best.speaker if best else None,
            })
        return findings

    @staticmethod
    def _remove_empty_tree(path: Path) -> None:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


class RetentionManager:
    def __init__(self, settings: Settings, repository: PostgresJobRepository | None = None) -> None:
        self.settings = settings
        self.repository = repository or build_repository(settings)

    def storage_status(self) -> dict[str, object]:
        self.settings.prepare_directories()
        disk = shutil.disk_usage(self.settings.data_dir)
        audio_files = [
            path for root in (
                self.settings.inbox_dir, self.settings.recordings_dir,
                self.settings.staging_dir,
            )
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in SUPPORTED_AUDIO_SUFFIXES
        ]
        audio_bytes = sum(path.stat().st_size for path in audio_files)
        pending_uploads = [
            path for path in self.settings.device_uploads_dir.glob("*.part")
            if path.is_file()
        ]
        return {
            "audio_files": len(audio_files), "audio_bytes": audio_bytes,
            "disk_total_bytes": disk.total, "disk_used_bytes": disk.used,
            "disk_free_bytes": disk.free,
            "retention_days": self.settings.audio_retention_days,
            "retention_enabled": self.settings.retention_enabled,
            "transcript_retention_days": self.settings.transcript_retention_days,
            "analysis_retention_days": self.settings.analysis_retention_days,
            "pending_upload_files": len(pending_uploads),
            "pending_upload_bytes": sum(path.stat().st_size for path in pending_uploads),
        }

    def cleanup(self, *, dry_run: bool = True, now: datetime | None = None) -> dict[str, object]:
        current = now or datetime.now(timezone.utc)
        cutoff = current - timedelta(days=self.settings.audio_retention_days)
        candidates = self.repository.audio_retention_candidates(cutoff)
        data_candidates = self.repository.data_retention_candidates(
            current - timedelta(days=self.settings.transcript_retention_days),
            current - timedelta(days=self.settings.analysis_retention_days),
        ) if hasattr(self.repository, "data_retention_candidates") else []
        temp_cutoff = current - timedelta(hours=self.settings.temp_retention_hours)
        temporary_files = list(self.settings.staging_dir.rglob("*")) + [
            path for path in self.settings.recordings_dir.rglob("*.part")
        ]
        for path in temporary_files:
            if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < temp_cutoff:
                candidates.append({
                    "kind": "temp", "record_id": None, "job_id": None,
                    "session_id": None, "path": str(path), "audio_sha256": "",
                })
        expired_uploads = (
            self.repository.expired_device_uploads(current)
            if hasattr(self.repository, "expired_device_uploads") else []
        )
        for upload in expired_uploads:
            staged_path = Path(str(upload["staged_path"])).expanduser().resolve()
            if (
                not dry_run and self._managed(staged_path)
                and not staged_path.is_file()
            ):
                self.repository.expire_device_upload(str(upload["id"]))
            candidates.append({
                "kind": "device_upload", "record_id": upload["id"],
                "job_id": None, "session_id": None,
                "path": str(upload["staged_path"]), "audio_sha256": "",
            })
        items: list[dict[str, object]] = []
        total_bytes = 0
        for candidate in candidates:
            path = Path(str(candidate["path"])).expanduser().resolve()
            if not self._managed(path) or not path.is_file():
                continue
            size = path.stat().st_size
            total_bytes += size
            items.append({"kind": candidate["kind"], "path": str(path), "bytes": size})
            if dry_run:
                continue
            path.unlink()
            if candidate["kind"] != "temp":
                if candidate["kind"] == "device_upload":
                    self.repository.expire_device_upload(str(candidate["record_id"]))
                else:
                    self.repository.record_audio_deletion(
                        candidate, size, current,
                        reason=f"retention-{self.settings.audio_retention_days}-days"
                    )
        if not dry_run:
            self._remove_empty_directories(self.settings.staging_dir)
            self._remove_empty_directories(self.settings.inbox_dir)
            self._remove_empty_directories(self.settings.recordings_dir)
            self._remove_empty_directories(self.settings.device_uploads_dir)
        data_items: list[dict[str, object]] = []
        for candidate in data_candidates:
            types = [name for name in ("transcript", "analysis") if candidate.get(f"{name}_due")]
            data_items.append({"session_id": candidate["session_id"], "types": types})
            if not dry_run:
                self.repository.clear_retained_data(candidate, current)
        return {
            "dry_run": dry_run, "cutoff": cutoff.isoformat(),
            "files": len(items), "bytes": total_bytes, "items": items,
            "data_records": len(data_items), "data_items": data_items,
        }

    def _managed(self, path: Path) -> bool:
        return any(path.is_relative_to(root.resolve()) for root in (
            self.settings.inbox_dir, self.settings.recordings_dir,
            self.settings.staging_dir, self.settings.device_uploads_dir,
        ))

    @staticmethod
    def _remove_empty_directories(root: Path) -> None:
        for directory in sorted(
            (path for path in root.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts), reverse=True,
        ):
            if not any(directory.iterdir()):
                directory.rmdir()


class SessionQueueWorker:
    """PostgreSQL-backed shift worker; leases make interrupted work recoverable."""

    def __init__(self, settings: Settings, repository: PostgresJobRepository | None = None) -> None:
        self.settings = settings
        self.repository = repository or build_repository(settings)
        self.worker_id = f"worker-{uuid4().hex[:12]}"

    def run_once(self) -> bool:
        session = self.repository.claim_next_session(
            self.worker_id, lease_seconds=self.settings.session_lease_seconds,
            max_attempts=self.settings.session_max_attempts,
        )
        if not session:
            return False
        SessionProcessor(self.settings, self.repository).process(
            str(session["id"]), Path(str(session["original_path"])),
            chunk_minutes=int(session.get("chunk_minutes") or self.settings.session_chunk_minutes),
            worker_id=self.worker_id,
        )
        return True

    def run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                worked = self.run_once()
            except Exception:
                worked = False
            stop_event.wait(0 if worked else self.settings.session_queue_poll_seconds)
