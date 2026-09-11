"""FastAPI management API for the local Listening Agent console."""

from dataclasses import asdict
from datetime import date
from contextlib import asynccontextmanager
from pathlib import Path
import re
import hashlib
import secrets
import threading
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.adapters.rag import SUPPORTED_DOCUMENT_SUFFIXES
from app.audio_files import SUPPORTED_AUDIO_SUFFIXES, audio_sha256
from app.config import Settings
from app.factory import (
    build_analyzer, build_knowledge, build_pipeline, build_question_service,
    build_repository,
)
from app.models import ProcessingJob
from app.device_security import (
    DeviceAuthentication, DeviceAuthenticationError, DeviceSecurityManager,
)
from app.device_uploads import DeviceUploadError, DeviceUploadManager
from app.security import SecurityManager
from app.sessions import RetentionManager, SessionProcessor, SessionQueueWorker
from app.retrieval import retrieve_for_analysis


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=12_000)
    limit: int = Field(default=5, ge=1, le=20)


class AnalysisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=200_000)


class QuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=12_000)


class ReviewDecisionRequest(BaseModel):
    status: str
    reviewer: str = Field(min_length=1, max_length=80)
    comment: str = Field(default="", max_length=2_000)


class DeviceRegistrationRequest(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    employee_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    adapter: str = Field(default="http_push", min_length=1, max_length=80)
    enabled: bool = True
    metadata: dict[str, object] = Field(default_factory=dict)


class DeviceUploadCreationRequest(BaseModel):
    recording_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    filename: str = Field(min_length=1, max_length=180)
    work_date: date
    total_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    chunk_minutes: int = Field(default=30, ge=5, le=60)


def job_payload(job: ProcessingJob) -> dict[str, object]:
    return {
        "id": job.id,
        "state": job.state.value,
        "source_id": job.audio.source_id,
        "audio_path": str(job.audio.path),
        "audio_sha256": job.audio.sha256,
        "metadata": job.audio.metadata,
        "transcript": job.transcript,
        "analysis": asdict(job.analysis) if job.analysis else None,
        "error": job.error,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "session_id": job.session_id,
        "chunk_index": job.chunk_index,
        "chunk_start_seconds": job.chunk_start_seconds,
        "chunk_end_seconds": job.chunk_end_seconds,
        "audio_deleted_at": job.audio_deleted_at,
    }


def device_payload(device: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in device.items() if key != "credential_hash"}


def device_upload_payload(upload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in upload.items() if key != "staged_path"}


def _safe_filename(filename: str | None, fallback: str) -> str:
    original = Path(filename or fallback).name
    cleaned = re.sub(r"[^\w.\-\u4e00-\u9fff]", "_", original, flags=re.UNICODE)
    cleaned = cleaned.strip("._-")
    return cleaned[:160] or fallback


async def _save_upload(upload: UploadFile, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    name = _safe_filename(upload.filename, "upload.bin")
    target = directory / f"{uuid4().hex[:12]}-{name}"
    staged = target.with_name(f"{target.name}.part")
    try:
        with staged.open("xb") as output:
            while chunk := await upload.read(1024 * 1024):
                output.write(chunk)
        staged.rename(target)
    except Exception:
        staged.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    return target


def create_app(
    settings: Settings | None = None, *, start_workers: bool | None = None,
) -> FastAPI:
    config = settings or Settings.from_env()
    workers_enabled = settings is None if start_workers is None else start_workers

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        stop_event = threading.Event()
        worker_thread: threading.Thread | None = None
        if workers_enabled and config.session_queue_enabled:
            worker = SessionQueueWorker(config)
            worker_thread = threading.Thread(
                target=worker.run, args=(stop_event,), name="session-queue", daemon=True
            )
            worker_thread.start()
        try:
            yield
        finally:
            stop_event.set()
            if worker_thread:
                worker_thread.join(timeout=5)

    app = FastAPI(
        title="Listening Agent API",
        description="Local management API for audio processing, RAG and operations.",
        version="0.6.0",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "HEAD", "PATCH"],
        allow_headers=[
            "Authorization", "Content-Type", "Upload-Offset",
            "X-Content-SHA256", "X-Device-Timestamp", "X-Device-Nonce",
            "X-Device-Signature",
        ],
    )

    def authenticate_device(
        device_id: str,
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
        x_device_timestamp: Annotated[str | None, Header()] = None,
        x_device_nonce: Annotated[str | None, Header()] = None,
        x_content_sha256: Annotated[str | None, Header()] = None,
        x_device_signature: Annotated[str | None, Header()] = None,
    ) -> DeviceAuthentication:
        if config.device_require_https and request.url.scheme != "https":
            raise HTTPException(status_code=426, detail="设备接口要求 HTTPS")
        repository = build_repository(config)
        try:
            return DeviceSecurityManager(config, repository).authenticate(
                device_id, authorization=authorization,
                timestamp=x_device_timestamp, nonce=x_device_nonce,
                method=request.method, path=request.url.path,
                content_sha256=x_content_sha256, signature=x_device_signature,
            )
        except DeviceAuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    def owned_upload(device_id: str, upload_id: str) -> dict[str, object]:
        upload = build_repository(config).get_device_upload(upload_id)
        if not upload or upload["device_id"] != device_id:
            raise HTTPException(status_code=404, detail="设备上传任务不存在")
        return upload

    def require_local_management(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(status_code=403, detail="设备管理操作仅允许从本机发起")

    def verify_signed_content(auth: DeviceAuthentication, content: bytes) -> None:
        if not auth.content_sha256:
            if config.device_security_mode == "required":
                raise HTTPException(status_code=401, detail="请求缺少签名内容摘要")
            return
        actual = hashlib.sha256(content).hexdigest()
        if not secrets.compare_digest(auth.content_sha256, actual):
            raise HTTPException(status_code=400, detail="请求内容摘要与签名不一致")

    @app.get("/health", tags=["system"])
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "service": "listening-agent-api",
            "version": app.version,
            "security_mode": config.security_mode,
        }

    @app.get("/api/system", tags=["system"])
    def system_info() -> dict[str, object]:
        return {
            "database": "PostgreSQL 17 + pgvector",
            "database_address": config.database_url.rsplit("@", 1)[-1],
            "security_mode": config.security_mode,
            "llm_mode": config.llm_mode,
            "llm_model": config.llm_model,
            "embedding_model": config.embedding_model,
            "reranker_mode": config.reranker_mode,
            "rag_min_score": config.rag_min_score,
            "rag_vector_weight": config.rag_vector_weight,
            "asr_device": config.asr_device,
            "asr_model_ready": config.asr_model_path.is_dir(),
            "inbox_dir": str(config.inbox_dir),
            "recordings_dir": str(config.recordings_dir),
            "knowledge_dir": str(config.knowledge_dir),
            "session_chunk_minutes": config.session_chunk_minutes,
            "session_chunk_overlap_seconds": config.session_chunk_overlap_seconds,
            "session_queue_enabled": config.session_queue_enabled,
            "max_recording_devices": config.max_recording_devices,
            "device_security_mode": config.device_security_mode,
            "device_require_https": config.device_require_https,
            "device_upload_max_bytes": config.device_upload_max_bytes,
            "device_upload_chunk_max_bytes": config.device_upload_chunk_max_bytes,
            "audio_retention_days": config.audio_retention_days,
            "transcript_retention_days": config.transcript_retention_days,
            "analysis_retention_days": config.analysis_retention_days,
            "retention_enabled": config.retention_enabled,
            "speaker_diarization": {
                "ready": False,
                "configured": bool(config.speaker_model_path and config.speaker_model_path.is_dir()),
                "model_path": str(config.speaker_model_path) if config.speaker_model_path else None,
                "reason": "需要兼容的说话人模型及带时间戳 ASR 流水线",
            },
        }

    @app.get("/api/dashboard", tags=["operations"])
    def dashboard() -> dict[str, object]:
        repository = build_repository(config)
        summary = repository.dashboard_summary()
        summary["recent_jobs"] = [job_payload(job) for job in repository.list_recent(8)]
        try:
            summary["knowledge"] = build_knowledge(config).status()
        except Exception as exc:
            summary["knowledge"] = {"ready": False, "error": str(exc)}
        return summary

    @app.get("/api/jobs", tags=["operations"])
    def jobs(limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict[str, object]]:
        return [job_payload(job) for job in build_repository(config).list_recent(limit)]

    @app.get("/api/jobs/{job_id}", tags=["operations"])
    def job_detail(job_id: str) -> dict[str, object]:
        job = build_repository(config).get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job_payload(job)

    @app.post("/api/jobs/process", tags=["operations"])
    async def process_audio(
        audio: Annotated[UploadFile, File(description="Audio recording")],
        source_id: Annotated[str, Form(max_length=80)] = "management-ui",
    ) -> dict[str, object]:
        suffix = Path(audio.filename or "").suffix.lower()
        if suffix not in SUPPORTED_AUDIO_SUFFIXES:
            raise HTTPException(status_code=400, detail="不支持该音频格式")
        target = await _save_upload(audio, config.inbox_dir / _safe_filename(source_id, "management-ui"))
        try:
            job = await run_in_threadpool(build_pipeline(config).process, target, source_id=source_id)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return job_payload(job)

    @app.post("/api/sessions", status_code=202, tags=["sessions"])
    async def create_recording_session(
        audio: Annotated[UploadFile, File(description="Full-shift audio recording")],
        employee_id: Annotated[str, Form(min_length=1, max_length=80)],
        work_date: Annotated[date, Form()],
        chunk_minutes: Annotated[int, Form(ge=5, le=60)] = config.session_chunk_minutes,
    ) -> dict[str, object]:
        suffix = Path(audio.filename or "").suffix.lower()
        if suffix not in SUPPORTED_AUDIO_SUFFIXES:
            raise HTTPException(status_code=400, detail="不支持该音频格式")
        safe_employee = _safe_filename(employee_id, "unknown-device")
        target = await _save_upload(audio, config.recordings_dir / safe_employee)
        processor = SessionProcessor(config)
        try:
            session = processor.create(
                employee_id, work_date, target, chunk_minutes=chunk_minutes
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return session

    @app.get("/api/sessions", tags=["sessions"])
    def recording_sessions(
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[dict[str, object]]:
        return build_repository(config).list_sessions(limit)

    @app.get("/api/sessions/{session_id}", tags=["sessions"])
    def recording_session_detail(session_id: str) -> dict[str, object]:
        repository = build_repository(config)
        session = repository.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="班次任务不存在")
        session["jobs"] = [job_payload(job) for job in repository.session_jobs(session_id)]
        return session

    @app.get("/api/devices", tags=["devices"])
    def recording_devices() -> dict[str, object]:
        repository = build_repository(config)
        items = [
            device_payload(item)
            for item in repository.list_devices(limit=config.max_recording_devices)
        ]
        return {
            "items": items,
            "registered": repository.device_count(),
            "enabled": sum(bool(item["enabled"]) for item in items),
            "capacity": config.max_recording_devices,
            "processing_mode": "queued_serial",
            "capacity_verified": False,
            "security_mode": config.device_security_mode,
            "resumable_upload": True,
        }

    @app.post("/api/devices", tags=["devices"])
    def register_recording_device(
        request: DeviceRegistrationRequest,
    ) -> dict[str, object]:
        repository = build_repository(config)
        employee_id = request.employee_id.strip()
        if (
            not employee_id or employee_id in {".", ".."}
            or Path(employee_id).name != employee_id
        ):
            raise HTTPException(status_code=400, detail="员工标识必须是非空的单层名称")
        if not request.name.strip() or not request.adapter.strip():
            raise HTTPException(status_code=400, detail="设备名称和接入方式不能为空")
        try:
            return device_payload(repository.upsert_device(
                request.device_id, employee_id, request.name.strip(),
                adapter=request.adapter.strip(), enabled=request.enabled,
                metadata=request.metadata, max_devices=config.max_recording_devices,
            ))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/devices/{device_id}/heartbeat", tags=["devices"])
    def recording_device_heartbeat(
        device_id: str,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
    ) -> dict[str, object]:
        verify_signed_content(auth, b"")
        device = build_repository(config).touch_device(device_id)
        if not device:
            raise HTTPException(status_code=404, detail="录音设备未登记")
        if not device["enabled"]:
            raise HTTPException(status_code=409, detail="录音设备已停用")
        device["authentication"] = {
            "authenticated": auth.authenticated, "warning": auth.warning,
        }
        return device_payload(device)

    @app.delete("/api/devices/{device_id}", tags=["devices"])
    def delete_recording_device(device_id: str, request: Request) -> dict[str, object]:
        require_local_management(request)
        try:
            deleted = build_repository(config).delete_device_if_unused(device_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="录音设备未登记")
        return device_payload(deleted)

    @app.post("/api/devices/{device_id}/credentials/rotate", tags=["devices"])
    def rotate_device_credential(device_id: str, request: Request) -> dict[str, object]:
        require_local_management(request)
        if config.device_security_mode == "required":
            raise HTTPException(status_code=403, detail="正式模式请通过管理员 CLI 轮换设备密钥")
        try:
            return DeviceSecurityManager(
                config, build_repository(config)
            ).rotate_credential(device_id)
        except DeviceAuthenticationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/devices/{device_id}/recordings", status_code=202, tags=["devices"])
    async def upload_device_recording(
        device_id: str,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
        audio: Annotated[UploadFile, File(description="Completed device recording")],
        work_date: Annotated[date, Form()],
        recording_id: Annotated[str, Form(min_length=1, max_length=128)],
        chunk_minutes: Annotated[int, Form(ge=5, le=60)] = config.session_chunk_minutes,
        x_content_sha256: Annotated[str | None, Header()] = None,
    ) -> dict[str, object]:
        if config.device_security_mode == "required":
            raise HTTPException(
                status_code=409,
                detail="正式模式请使用 /uploads 断点续传接口，以逐分片验证签名",
            )
        repository = build_repository(config)
        device = repository.get_device(device_id)
        if not device:
            raise HTTPException(status_code=404, detail="录音设备未登记")
        if not device["enabled"]:
            raise HTTPException(status_code=409, detail="录音设备已停用")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", recording_id):
            raise HTTPException(status_code=400, detail="recording_id 格式无效")
        existing_session = repository.find_session_by_device_recording(
            device_id, recording_id
        )
        if existing_session:
            existing_session["idempotent_replay"] = True
            return existing_session
        suffix = Path(audio.filename or "").suffix.lower()
        if suffix not in SUPPORTED_AUDIO_SUFFIXES:
            raise HTTPException(status_code=400, detail="不支持该音频格式")
        target = await _save_upload(
            audio, config.recordings_dir / _safe_filename(device_id, "unknown-device")
        )
        try:
            actual_sha256 = await run_in_threadpool(audio_sha256, target)
            if x_content_sha256 and actual_sha256.lower() != x_content_sha256.lower():
                raise HTTPException(status_code=400, detail="录音 SHA-256 校验失败")
            if config.device_security_mode == "required" and not x_content_sha256:
                raise HTTPException(status_code=400, detail="正式模式必须提供 X-Content-SHA256")
            session = SessionProcessor(config, repository).create(
                str(device["employee_id"]), work_date, target,
                chunk_minutes=chunk_minutes, device_id=device_id,
                external_recording_id=recording_id,
            )
            repository.touch_device(device_id)
            session["recording_id"] = recording_id
            session["authentication"] = {
                "authenticated": auth.authenticated, "warning": auth.warning,
            }
            return session
        except Exception:
            target.unlink(missing_ok=True)
            raise

    @app.post("/api/devices/{device_id}/uploads", status_code=201, tags=["device-uploads"])
    async def create_resumable_upload(
        device_id: str,
        payload: DeviceUploadCreationRequest,
        request: Request,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
    ) -> dict[str, object]:
        verify_signed_content(auth, await request.body())
        try:
            upload = DeviceUploadManager(config, build_repository(config)).create(
                device_id, recording_id=payload.recording_id,
                filename=payload.filename, work_date=payload.work_date,
                total_bytes=payload.total_bytes, sha256=payload.sha256,
                chunk_minutes=payload.chunk_minutes,
            )
            upload["authentication"] = {
                "authenticated": auth.authenticated, "warning": auth.warning,
            }
            return device_upload_payload(upload)
        except (DeviceUploadError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.head("/api/devices/{device_id}/uploads/{upload_id}", tags=["device-uploads"])
    def resumable_upload_offset(
        device_id: str, upload_id: str,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
    ) -> Response:
        verify_signed_content(auth, b"")
        upload = owned_upload(device_id, upload_id)
        return Response(status_code=204, headers={
            "Upload-Offset": str(upload["received_bytes"]),
            "Upload-Length": str(upload["total_bytes"]),
            "Upload-State": str(upload["state"]),
        })

    @app.patch("/api/devices/{device_id}/uploads/{upload_id}", tags=["device-uploads"])
    async def append_resumable_upload(
        device_id: str, upload_id: str, request: Request,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
        upload_offset: Annotated[int, Header(ge=0)],
    ) -> Response:
        owned_upload(device_id, upload_id)
        content = await request.body()
        verify_signed_content(auth, content)
        try:
            upload = await run_in_threadpool(
                DeviceUploadManager(config, build_repository(config)).append,
                upload_id, upload_offset, content,
            )
        except DeviceUploadError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return Response(status_code=204, headers={
            "Upload-Offset": str(upload["received_bytes"])
        })

    @app.post("/api/devices/{device_id}/uploads/{upload_id}/complete", tags=["device-uploads"])
    async def complete_resumable_upload(
        device_id: str, upload_id: str,
        auth: Annotated[DeviceAuthentication, Depends(authenticate_device)],
    ) -> dict[str, object]:
        verify_signed_content(auth, b"")
        owned_upload(device_id, upload_id)
        try:
            result = await run_in_threadpool(
                DeviceUploadManager(config, build_repository(config)).complete, upload_id
            )
            build_repository(config).touch_device(device_id)
            return device_upload_payload(result)
        except DeviceUploadError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/device-uploads", tags=["device-uploads"])
    def device_uploads(
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[dict[str, object]]:
        return [
            device_upload_payload(item)
            for item in build_repository(config).list_device_uploads(limit)
        ]

    @app.get("/api/sessions/{session_id}/audio", tags=["sessions"])
    def recording_session_audio(session_id: str) -> FileResponse:
        session = build_repository(config).get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="班次任务不存在")
        if session.get("audio_deleted_at"):
            raise HTTPException(status_code=410, detail="原始录音已按留存策略删除")
        path = Path(str(session["original_path"])).expanduser().resolve()
        if not path.is_relative_to(config.recordings_dir.resolve()) or not path.is_file():
            raise HTTPException(status_code=404, detail="原始录音文件不存在")
        return FileResponse(path)

    @app.get("/api/reviews", tags=["reviews"])
    def reviews(
        status: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[dict[str, object]]:
        if status and status not in {"pending", "confirmed", "rejected", "appealed"}:
            raise HTTPException(status_code=400, detail="不支持的复核状态")
        return build_repository(config).list_reviews(status=status, limit=limit)

    @app.post("/api/reviews/{review_id}/decision", tags=["reviews"])
    def review_decision(
        review_id: str, request: ReviewDecisionRequest,
    ) -> dict[str, object]:
        if request.status not in {"confirmed", "rejected", "appealed"}:
            raise HTTPException(status_code=400, detail="状态必须是 confirmed、rejected 或 appealed")
        repository = build_repository(config)
        current = repository.get_review(review_id)
        if not current:
            raise HTTPException(status_code=404, detail="复核项不存在")
        transitions = {
            "pending": {"confirmed", "rejected"},
            "appealed": {"confirmed", "rejected"},
            "confirmed": {"appealed"},
            "rejected": {"appealed"},
        }
        if request.status not in transitions.get(str(current["status"]), set()):
            raise HTTPException(status_code=409, detail="当前状态不允许该复核操作")
        result = repository.update_review(
            review_id, status=request.status, reviewer=request.reviewer,
            comment=request.comment,
        )
        if not result:  # The row may have been removed by retention between both queries.
            raise HTTPException(status_code=404, detail="复核项不存在")
        return result

    @app.get("/api/storage", tags=["storage"])
    def storage() -> dict[str, object]:
        return RetentionManager(config).storage_status()

    @app.get("/api/retention/preview", tags=["storage"])
    def retention_preview() -> dict[str, object]:
        return RetentionManager(config).cleanup(dry_run=True)

    @app.post("/api/retention/cleanup", tags=["storage"])
    def retention_cleanup() -> dict[str, object]:
        if not config.retention_enabled:
            raise HTTPException(status_code=409, detail="自动留存清理当前已关闭")
        return RetentionManager(config).cleanup(dry_run=False)

    @app.get("/api/knowledge/status", tags=["knowledge"])
    def knowledge_status() -> dict[str, object]:
        return build_knowledge(config).status()

    @app.post("/api/knowledge/search", tags=["knowledge"])
    async def knowledge_search(request: SearchRequest) -> list[dict[str, object]]:
        hits = await run_in_threadpool(
            build_knowledge(config).search, request.query, request.limit
        )
        return [asdict(hit) for hit in hits]

    @app.post("/api/knowledge/ingest", tags=["knowledge"])
    async def knowledge_ingest(
        document: Annotated[UploadFile, File(description="UTF-8 knowledge document")],
    ) -> dict[str, object]:
        suffix = Path(document.filename or "").suffix.lower()
        if suffix not in SUPPORTED_DOCUMENT_SUFFIXES:
            raise HTTPException(status_code=400, detail="不支持该知识文档格式")
        target = await _save_upload(document, config.knowledge_dir)
        try:
            count = await run_in_threadpool(build_knowledge(config).ingest, [target])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"indexed_chunks": count, "filename": target.name}

    @app.post("/api/analyze", tags=["analysis"])
    async def analyze(request: AnalysisRequest) -> dict[str, object]:
        knowledge = build_knowledge(config)
        context = await run_in_threadpool(
            retrieve_for_analysis, knowledge, request.text, limit=config.rag_top_k
        )
        report = await run_in_threadpool(build_analyzer(config).analyze, request.text, context)
        return {"report": asdict(report), "context": [asdict(hit) for hit in context]}

    @app.post("/api/ask", tags=["analysis"])
    async def ask_question(request: QuestionRequest) -> dict[str, object]:
        result = await run_in_threadpool(
            build_question_service(config).ask, request.question
        )
        return result.to_dict()

    @app.get("/api/users", tags=["security"])
    def users() -> list[dict[str, object]]:
        if config.security_mode == "off":
            return []
        manager = SecurityManager(
            config.database_url, min_password_length=config.security_min_password_length
        )
        return manager.list_users()

    return app


app = create_app()
