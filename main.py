"""Single command-line entry point for Listening Agent."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date
import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from app.audio_files import audio_sha256
from app.adapters.audio_sources import DirectoryAudioSource
from app.adapters.llm import LocalLLMError, OllamaClient
from app.adapters.rag import RerankerError, XinferenceReranker
from app.adapters.recorder import AudioRecorder, RecorderConfig, save_wav
from app.adapters.sensevoice import SenseVoiceASR
from app.adapters.database import initialize_database
from app.adapters.device_client import DeviceOutbox, ReliableDeviceClient
from app.factory import build_analyzer, build_knowledge, build_pipeline, build_repository
from app.config import Settings
from app.device_security import DeviceSecurityManager
from app.models import ProcessingJob
from app.security import DEFAULT_ROLE_PERMISSIONS, SecurityManager
from app.sessions import RetentionManager, SessionProcessor, SessionQueueWorker


def _job_dict(job: ProcessingJob) -> dict[str, object]:
    return {
        "id": job.id,
        "state": job.state.value,
        "source_id": job.audio.source_id,
        "audio_path": str(job.audio.path),
        "audio_sha256": job.audio.sha256,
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


def _device_value(value: str | None) -> str | int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return value


def _add_audio_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-device", help="录音设备名称或编号")
    parser.add_argument("--language", default="auto", choices=sorted(SenseVoiceASR.SUPPORTED_LANGUAGES))
    parser.add_argument("--device", help="覆盖 ASR 推理设备，如 cpu 或 mps")
    parser.add_argument("--no-itn", action="store_true", help="关闭数字等文本规整")
    parser.add_argument("--vad", action="store_true", help="启用 FunASR VAD")


def _asr(args: argparse.Namespace, settings: Settings) -> SenseVoiceASR:
    return SenseVoiceASR(
        settings.asr_model_path,
        device=args.device or settings.asr_device,
        language=args.language,
        use_itn=not args.no_itn,
        use_vad=args.vad,
    )


def _recorder(args: argparse.Namespace) -> AudioRecorder:
    return AudioRecorder(
        RecorderConfig(
            silence_threshold=getattr(args, "threshold", 0.015),
            silence_duration=getattr(args, "silence", 1.0),
            max_duration=getattr(args, "max_duration", 30.0),
        ),
        device=_device_value(args.input_device),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Listening Agent 本地处理服务")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="创建数据目录和 PostgreSQL/pgvector 数据表")
    process = commands.add_parser("process", help="处理一个已有录音文件")
    process.add_argument("audio", type=Path)
    process.add_argument("--source-id", default="manual")
    jobs = commands.add_parser("jobs", help="查看最近任务")
    jobs.add_argument("--limit", type=int, default=20)
    session_process = commands.add_parser("session-process", help="切分并处理一整段员工班次录音")
    session_process.add_argument("audio", type=Path)
    session_process.add_argument("--employee-id", required=True, help="员工或录音设备标识")
    session_process.add_argument("--work-date", type=date.fromisoformat, default=date.today())
    session_process.add_argument("--chunk-minutes", type=int, help="每个技术分片的最长分钟数")
    sessions = commands.add_parser("sessions", help="查看最近班次任务")
    sessions.add_argument("--limit", type=int, default=20)
    commands.add_parser("storage-status", help="查看录音占用和磁盘容量")
    commands.add_parser("retention-preview", help="预览录音、转写和报告分层留存清理")
    commands.add_parser("retention-cleanup", help="立即执行到期录音与数据清理")
    commands.add_parser("knowledge-status", help="查看本地 RAG 知识库状态")
    ingest = commands.add_parser("knowledge-ingest", help="导入本地知识库文档")
    ingest.add_argument("paths", nargs="*", type=Path, help="文件或目录；不填则扫描知识库目录")
    search = commands.add_parser("knowledge-search", help="测试本地 RAG 检索")
    search.add_argument("query", help="检索问题")
    search.add_argument("--limit", type=int, default=5)
    analyze = commands.add_parser("analyze-text", help="对已有转写文本执行 RAG 和本地模型分析")
    analyze.add_argument("text_file", type=Path)
    commands.add_parser("doctor", help="检查目录及模型配置")
    worker = commands.add_parser("worker", help="扫描多录音源并消费持久化班次队列")
    worker.add_argument("--once", action="store_true", help="扫描一轮后退出")
    worker.add_argument("--interval", type=float, default=5.0, help="扫描间隔秒数")
    worker.add_argument(
        "--stability-seconds", type=float, default=2.0,
        help="只处理最后修改时间至少早于该秒数的文件",
    )
    worker.add_argument(
        "--max-attempts", type=int, default=3,
        help="同一路径和内容的最大处理尝试次数",
    )
    commands.add_parser("devices", help="列出本机录音设备")
    device_credential = commands.add_parser(
        "device-credential-rotate", help="由管理员签发或轮换设备密钥"
    )
    device_credential.add_argument("device_id")
    device_credential.add_argument("--admin", default="admin")
    device_enqueue = commands.add_parser(
        "device-enqueue", help="在录音网关本地持久化一条待补传录音"
    )
    device_enqueue.add_argument("audio", type=Path)
    device_enqueue.add_argument("--recording-id", required=True)
    device_enqueue.add_argument("--work-date", type=date.fromisoformat, default=date.today())
    device_enqueue.add_argument("--outbox", type=Path, default=Path("./data/device-outbox.sqlite3"))
    device_sync = commands.add_parser(
        "device-sync", help="从设备本地 outbox 断点续传录音"
    )
    device_sync.add_argument("device_id")
    device_sync.add_argument(
        "--server-url", default=os.getenv("LISTENING_DEVICE_SERVER_URL", "http://127.0.0.1:8000")
    )
    device_sync.add_argument("--token-env", default="LISTENING_DEVICE_TOKEN")
    device_sync.add_argument("--outbox", type=Path, default=Path("./data/device-outbox.sqlite3"))
    device_sync.add_argument("--interval", type=float, default=5.0)
    device_sync.add_argument("--once", action="store_true")
    api = commands.add_parser("api", help="启动 FastAPI 管理后端")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--reload", action="store_true", help="开发时自动重载代码")
    ui = commands.add_parser("ui", help="启动 Streamlit 管理界面")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8501)
    ui.add_argument("--api-url", help="FastAPI 地址，默认读取 LISTENING_API_URL")
    bootstrap = commands.add_parser("security-bootstrap", help="创建首个应用管理员")
    bootstrap.add_argument("--username", default="admin")
    user_add = commands.add_parser("user-add", help="由管理员创建应用用户")
    user_add.add_argument("username")
    user_add.add_argument("--admin", default="admin")
    user_add.add_argument(
        "--role", action="append", required=True,
        choices=sorted(DEFAULT_ROLE_PERMISSIONS),
    )
    users = commands.add_parser("users", help="由管理员查看应用用户")
    users.add_argument("--admin", default="admin")
    user_state = commands.add_parser("user-state", help="由管理员启用或停用用户")
    user_state.add_argument("username")
    user_state.add_argument("state", choices=("enable", "disable"))
    user_state.add_argument("--admin", default="admin")
    record = commands.add_parser("record", help="录制固定时长并立即转写")
    record.add_argument("--duration", type=float, default=8.0, help="录音秒数")
    record.add_argument("--save", type=Path, help="将录音保存为 WAV")
    _add_audio_options(record)
    listen = commands.add_parser("listen", help="持续监听并按静音自动断句")
    listen.add_argument("--wait-timeout", type=float, help="等待说话超时秒数")
    listen.add_argument("--max-duration", type=float, default=30.0, help="单句话最长秒数")
    listen.add_argument("--silence", type=float, default=1.0, help="断句所需静音秒数")
    listen.add_argument("--threshold", type=float, default=0.015, help="语音 RMS 阈值")
    _add_audio_options(listen)
    return parser


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == "api":
        if not 1 <= args.port <= 65535:
            raise ValueError("--port 必须在 1 到 65535 之间")
        import uvicorn

        uvicorn.run("app.api:app", host=args.host, port=args.port, reload=args.reload)
        return 0
    if args.command == "ui":
        if not 1 <= args.port <= 65535:
            raise ValueError("--port 必须在 1 到 65535 之间")
        environment = os.environ.copy()
        environment["LISTENING_API_URL"] = args.api_url or settings.api_url
        dashboard = Path(__file__).resolve().parent / "app" / "dashboard.py"
        completed = subprocess.run([
            sys.executable, "-m", "streamlit", "run", str(dashboard),
            "--server.address", args.host,
            "--server.port", str(args.port),
            "--server.headless", "true",
            "--browser.gatherUsageStats", "false",
        ], env=environment, check=False)
        return completed.returncode
    if args.command == "init":
        settings.prepare_directories()
        initialize_database(
            settings.database_admin_url,
            settings.embedding_dimensions,
            runtime_role=settings.database_runtime_role or None,
            readonly_role=settings.database_readonly_role or None,
        )
        print(json.dumps({"status": "initialized", "data_dir": str(settings.data_dir)}, ensure_ascii=False))
        return 0
    if args.command == "process":
        job = build_pipeline(settings).process(args.audio, source_id=args.source_id)
        print(json.dumps(_job_dict(job), ensure_ascii=False, indent=2))
        return 0
    if args.command == "jobs":
        jobs = build_repository(settings).list_recent(max(1, args.limit))
        print(json.dumps([_job_dict(job) for job in jobs], ensure_ascii=False, indent=2))
        return 0
    if args.command == "session-process":
        settings.prepare_directories()
        path = args.audio.expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"找不到班次录音: {path}")
        chunk_minutes = args.chunk_minutes or settings.session_chunk_minutes
        if not 5 <= chunk_minutes <= 60:
            raise ValueError("--chunk-minutes 必须在 5 到 60 之间")
        processor = SessionProcessor(settings)
        session = processor.create(
            args.employee_id, args.work_date, path, chunk_minutes=chunk_minutes
        )
        processor.process(
            str(session["id"]), Path(str(session["original_path"])),
            chunk_minutes=chunk_minutes,
        )
        print(json.dumps(
            build_repository(settings).get_session(str(session["id"])),
            ensure_ascii=False, default=str, indent=2,
        ))
        return 0
    if args.command == "sessions":
        print(json.dumps(
            build_repository(settings).list_sessions(max(1, args.limit)),
            ensure_ascii=False, default=str, indent=2,
        ))
        return 0
    if args.command == "storage-status":
        print(json.dumps(
            RetentionManager(settings).storage_status(), ensure_ascii=False, indent=2
        ))
        return 0
    if args.command in {"retention-preview", "retention-cleanup"}:
        result = RetentionManager(settings).cleanup(
            dry_run=args.command == "retention-preview"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "knowledge-status":
        settings.prepare_directories()
        print(json.dumps(build_knowledge(settings).status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "knowledge-ingest":
        settings.prepare_directories()
        count = build_knowledge(settings).ingest(args.paths)
        print(json.dumps({"indexed_chunks": count}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "knowledge-search":
        hits = build_knowledge(settings).search(args.query, limit=max(1, args.limit))
        print(json.dumps([asdict(hit) for hit in hits], ensure_ascii=False, indent=2))
        return 0
    if args.command == "analyze-text":
        text_path = args.text_file.expanduser().resolve()
        if not text_path.is_file():
            raise FileNotFoundError(f"找不到转写文本: {text_path}")
        transcript = text_path.read_text(encoding="utf-8")
        knowledge = build_knowledge(settings)
        context = knowledge.search(transcript, limit=settings.rag_top_k)
        report = build_analyzer(settings).analyze(transcript, context)
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return 0
    if args.command == "doctor":
        ollama_models: list[str] = []
        ollama_error = None
        try:
            ollama_models = OllamaClient(settings.ollama_base_url, timeout=5).models()
        except LocalLLMError as exc:
            ollama_error = str(exc)
        xinference_reranker_available = False
        xinference_error = None
        if settings.reranker_mode in {"auto", "xinference"}:
            try:
                xinference_reranker_available = XinferenceReranker(
                    settings.xinference_base_url,
                    settings.xinference_reranker_model,
                    settings.xinference_api_key,
                    timeout=2.0,
                ).is_available()
            except RerankerError as exc:
                xinference_error = str(exc)
        local_reranker_available = bool(
            settings.reranker_model_path and settings.reranker_model_path.is_dir()
        )
        reranker_ready = (
            settings.reranker_mode in {"disabled", "auto"}
            or (settings.reranker_mode == "xinference" and xinference_reranker_available)
            or (settings.reranker_mode == "local" and local_reranker_available)
        )
        report = {
            "data_dir": str(settings.data_dir),
            "data_dir_exists": settings.data_dir.is_dir(),
            "database": "postgresql",
            "database_address": settings.database_url.rsplit("@", 1)[-1],
            "asr_model_path": str(settings.asr_model_path),
            "asr_model_exists": settings.asr_model_path.is_dir(),
            "llm_mode": settings.llm_mode,
            "llm_model": settings.llm_model or None,
            "embedding_model": settings.embedding_model,
            "ollama_available": ollama_error is None,
            "ollama_models": ollama_models,
            "ollama_error": ollama_error,
            "llm_model_available": (
                settings.llm_mode in {"disabled", "openai-compatible"}
                or settings.llm_model in ollama_models
            ),
            "embedding_model_available": settings.embedding_model in ollama_models,
            "reranker_mode": settings.reranker_mode,
            "xinference_base_url": settings.xinference_base_url,
            "xinference_reranker_model": settings.xinference_reranker_model,
            "xinference_reranker_available": xinference_reranker_available,
            "xinference_error": xinference_error,
            "reranker_model_path": str(settings.reranker_model_path) if settings.reranker_model_path else None,
            "local_reranker_available": local_reranker_available,
            "reranker_ready": reranker_ready,
            "ready_for_transcription": settings.asr_model_path.is_dir(),
            "ffmpeg_available": shutil.which("ffmpeg") is not None,
            "ffprobe_available": shutil.which("ffprobe") is not None,
            "speaker_model_path": (
                str(settings.speaker_model_path) if settings.speaker_model_path else None
            ),
            "speaker_model_configured": bool(
                settings.speaker_model_path and settings.speaker_model_path.is_dir()
            ),
            "speaker_diarization_ready": False,
        }
        report["ready"] = all((
            report["ready_for_transcription"], report["llm_model_available"],
            report["embedding_model_available"], report["reranker_ready"],
            report["ffmpeg_available"], report["ffprobe_available"],
        ))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ready"] else 1
    if args.command == "worker":
        if args.interval <= 0:
            raise ValueError("--interval 必须大于 0")
        if args.stability_seconds < 0:
            raise ValueError("--stability-seconds 不能小于 0")
        if args.max_attempts <= 0:
            raise ValueError("--max-attempts 必须大于 0")
        settings.prepare_directories()
        pipeline = build_pipeline(settings)
        repository = build_repository(settings)
        source = DirectoryAudioSource(
            settings.inbox_dir, min_age_seconds=args.stability_seconds
        )
        retention = RetentionManager(settings, repository)
        session_worker = SessionQueueWorker(settings, repository)
        last_cleanup = 0.0
        while True:
            if settings.retention_enabled and time.monotonic() - last_cleanup >= 3600:
                cleanup = retention.cleanup(dry_run=False)
                if cleanup["files"]:
                    print(json.dumps({"retention": cleanup}, ensure_ascii=False), flush=True)
                last_cleanup = time.monotonic()
            for item in source.poll():
                try:
                    fingerprint = audio_sha256(item.path)
                    if repository.has_completed_audio(item.path, fingerprint):
                        continue
                    attempts = repository.attempt_count(item.path, fingerprint)
                    if attempts >= args.max_attempts:
                        continue
                    job = pipeline.process(
                        item.path, source_id=item.source_id, sha256=fingerprint
                    )
                    print(json.dumps(_job_dict(job), ensure_ascii=False), flush=True)
                except Exception as exc:
                    print(f"处理失败 {item.path}: {exc}", file=sys.stderr, flush=True)
            if settings.session_queue_enabled:
                session_worker.run_once()
            if args.once:
                return 0
            time.sleep(args.interval)
    if args.command == "devices":
        print(AudioRecorder.list_devices())
        return 0
    if args.command == "security-bootstrap":
        if settings.security_mode == "off":
            raise RuntimeError("安全用户模块当前已关闭")
        security = SecurityManager(
            settings.database_url,
            min_password_length=settings.security_min_password_length,
        )
        if security.count_users():
            raise RuntimeError("已经存在应用用户，不能再次执行 bootstrap")
        password = getpass.getpass("新管理员密码: ")
        if password != getpass.getpass("再次输入密码: "):
            raise ValueError("两次输入的密码不一致")
        print(json.dumps(security.create_user(args.username, password, ["admin"]), ensure_ascii=False))
        return 0
    if args.command in {"user-add", "users", "user-state"}:
        if settings.security_mode == "off":
            raise RuntimeError("安全用户模块当前已关闭")
        security = SecurityManager(
            settings.database_url,
            min_password_length=settings.security_min_password_length,
        )
        admin = security.authenticate(args.admin, getpass.getpass("管理员密码: "))
        if not admin or not security.is_allowed(admin, "users.manage"):
            raise RuntimeError("管理员认证或授权失败")
        if args.command == "users":
            print(json.dumps(security.list_users(), ensure_ascii=False, default=str, indent=2))
            return 0
        if args.command == "user-add":
            password = getpass.getpass("新用户密码: ")
            if password != getpass.getpass("再次输入密码: "):
                raise ValueError("两次输入的密码不一致")
            print(json.dumps(
                security.create_user(
                    args.username, password, args.role, actor_user_id=str(admin["id"])
                ), ensure_ascii=False
            ))
            return 0
        if args.state == "disable" and args.username.strip().lower() == str(admin["username"]):
            raise ValueError("不能停用当前登录的管理员账户")
        security.set_active(args.username, args.state == "enable", str(admin["id"]))
        print(json.dumps({"username": args.username, "state": args.state}, ensure_ascii=False))
        return 0
    if args.command == "device-credential-rotate":
        if settings.security_mode == "off":
            raise RuntimeError("必须启用应用安全用户后才能通过 CLI 轮换设备密钥")
        security = SecurityManager(
            settings.database_url,
            min_password_length=settings.security_min_password_length,
        )
        admin = security.authenticate(args.admin, getpass.getpass("管理员密码: "))
        if not admin or not security.is_allowed(admin, "devices.manage"):
            raise RuntimeError("管理员认证或授权失败")
        result = DeviceSecurityManager(
            settings, build_repository(settings)
        ).rotate_credential(args.device_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "device-enqueue":
        DeviceOutbox(args.outbox).enqueue(args.recording_id, args.audio, args.work_date)
        print(json.dumps({
            "status": "queued", "recording_id": args.recording_id,
            "outbox": str(args.outbox.expanduser().resolve()),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "device-sync":
        if args.interval <= 0:
            raise ValueError("--interval 必须大于 0")
        token = os.getenv(args.token_env, "")
        if not token:
            raise RuntimeError(f"环境变量 {args.token_env} 中没有设备私钥")
        client = ReliableDeviceClient(
            args.server_url, args.device_id, token, DeviceOutbox(args.outbox)
        )
        if args.once:
            client.run_once()
            return 0
        while True:
            client.run_once()
            time.sleep(args.interval)
    if args.command == "record":
        recorder = _recorder(args)
        print(f"正在录音 {args.duration:g} 秒……", file=sys.stderr)
        audio = recorder.record(args.duration)
        if args.save:
            saved = save_wav(args.save, audio, recorder.config.sample_rate)
            print(f"录音已保存到 {saved}", file=sys.stderr)
        result = _asr(args, settings).transcribe(audio)
        if result.text:
            print(result.text, flush=True)
        return 0
    if args.command == "listen":
        recorder = _recorder(args)
        asr = _asr(args, settings)
        print("正在监听；说话后停顿即可识别，按 Ctrl-C 退出。", file=sys.stderr)
        while True:
            audio = recorder.record_utterance(wait_timeout=args.wait_timeout)
            if audio is None:
                if args.wait_timeout is not None:
                    print("等待说话超时。", file=sys.stderr)
                    return 0
                continue
            result = asr.transcribe(audio)
            if result.text:
                print(result.text, flush=True)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args, Settings.from_env())
    except KeyboardInterrupt:
        print("\n已停止。", file=sys.stderr)
        return 130
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
