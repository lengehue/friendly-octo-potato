"""Environment-based configuration for the Mac Studio service."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _path(name: str, default: Path) -> Path:
    return Path(os.getenv(name, str(default))).expanduser().resolve()


def _optional_path(name: str, default: Path | None = None) -> Path | None:
    value = os.getenv(name)
    if value is None:
        return default.expanduser().resolve() if default else None
    return Path(value).expanduser().resolve() if value.strip() else None


def _csv(name: str, default: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in os.getenv(name, default).split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    inbox_dir: Path
    recordings_dir: Path
    staging_dir: Path
    device_uploads_dir: Path
    knowledge_dir: Path
    database_url: str
    database_admin_url: str
    database_runtime_role: str
    database_readonly_role: str
    embedding_dimensions: int
    security_mode: str
    security_min_password_length: int
    audio_retention_days: int
    temp_retention_hours: int
    session_chunk_minutes: int
    session_chunk_overlap_seconds: int
    session_silence_window_seconds: int
    session_silence_noise_db: int
    session_silence_min_seconds: float
    session_queue_enabled: bool
    session_queue_poll_seconds: float
    session_lease_seconds: int
    session_max_attempts: int
    max_recording_devices: int
    device_security_mode: str
    device_timestamp_tolerance_seconds: int
    device_upload_max_bytes: int
    device_upload_chunk_max_bytes: int
    device_upload_expiry_hours: int
    device_max_open_uploads: int
    device_min_free_bytes: int
    device_require_https: bool
    transcript_retention_days: int
    analysis_retention_days: int
    retention_enabled: bool
    api_url: str
    cors_origins: tuple[str, ...]
    asr_model_path: Path
    asr_device: str
    speaker_model_path: Path | None
    llm_mode: str
    ollama_base_url: str
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    embedding_model: str
    reranker_mode: str
    xinference_base_url: str
    xinference_reranker_model: str
    xinference_api_key: str
    reranker_model_path: Path | None
    reranker_device: str
    rag_top_k: int
    rag_candidate_k: int
    rag_min_score: float
    rag_vector_weight: float
    rag_chunk_size: int
    rag_chunk_overlap: int

    def __post_init__(self) -> None:
        if self.llm_mode not in {"disabled", "ollama", "openai-compatible"}:
            raise ValueError(
                "LISTENING_LLM_MODE 仅支持 disabled、ollama 或 openai-compatible"
            )
        if self.reranker_mode not in {"auto", "xinference", "local", "disabled"}:
            raise ValueError(
                "LISTENING_RERANKER_MODE 仅支持 auto、xinference、local 或 disabled"
            )
        if self.rag_top_k <= 0:
            raise ValueError("LISTENING_RAG_TOP_K 必须大于 0")
        if self.rag_candidate_k <= 0:
            raise ValueError("LISTENING_RAG_CANDIDATE_K 必须大于 0")
        if not -1.0 <= self.rag_min_score <= 1.0:
            raise ValueError("LISTENING_RAG_MIN_SCORE 必须在 -1 到 1 之间")
        if not 0.0 <= self.rag_vector_weight <= 1.0:
            raise ValueError("LISTENING_RAG_VECTOR_WEIGHT 必须在 0 到 1 之间")
        if self.rag_chunk_size <= 0:
            raise ValueError("LISTENING_RAG_CHUNK_SIZE 必须大于 0")
        if self.rag_chunk_overlap < 0 or self.rag_chunk_overlap >= self.rag_chunk_size:
            raise ValueError(
                "LISTENING_RAG_CHUNK_OVERLAP 必须大于等于 0 且小于分块大小"
            )
        if not self.database_url.startswith(("postgresql://", "postgres://")):
            raise ValueError("LISTENING_DATABASE_URL 必须是 PostgreSQL 连接地址")
        if self.embedding_dimensions <= 0:
            raise ValueError("LISTENING_EMBEDDING_DIMENSIONS 必须大于 0")
        if self.security_mode not in {"off", "development"}:
            raise ValueError("LISTENING_SECURITY_MODE 目前仅支持 off 或 development")
        if self.security_min_password_length < 8:
            raise ValueError("LISTENING_SECURITY_MIN_PASSWORD_LENGTH 不能小于 8")
        if self.audio_retention_days <= 0:
            raise ValueError("LISTENING_AUDIO_RETENTION_DAYS 必须大于 0")
        if self.temp_retention_hours <= 0:
            raise ValueError("LISTENING_TEMP_RETENTION_HOURS 必须大于 0")
        if not 5 <= self.session_chunk_minutes <= 60:
            raise ValueError("LISTENING_SESSION_CHUNK_MINUTES 必须在 5 到 60 之间")
        if not 0 <= self.session_chunk_overlap_seconds <= 30:
            raise ValueError("LISTENING_SESSION_CHUNK_OVERLAP_SECONDS 必须在 0 到 30 之间")
        if self.session_silence_window_seconds < 0:
            raise ValueError("LISTENING_SESSION_SILENCE_WINDOW_SECONDS 不能小于 0")
        if self.session_silence_min_seconds <= 0:
            raise ValueError("LISTENING_SESSION_SILENCE_MIN_SECONDS 必须大于 0")
        if self.session_queue_poll_seconds <= 0 or self.session_lease_seconds <= 0:
            raise ValueError("班次队列轮询和租约时间必须大于 0")
        if self.session_max_attempts <= 0:
            raise ValueError("LISTENING_SESSION_MAX_ATTEMPTS 必须大于 0")
        if self.max_recording_devices <= 0:
            raise ValueError("LISTENING_MAX_RECORDING_DEVICES 必须大于 0")
        if self.device_security_mode not in {"off", "optional", "required"}:
            raise ValueError("LISTENING_DEVICE_SECURITY_MODE 仅支持 off、optional 或 required")
        if self.device_timestamp_tolerance_seconds <= 0:
            raise ValueError("LISTENING_DEVICE_TIMESTAMP_TOLERANCE_SECONDS 必须大于 0")
        if self.device_upload_max_bytes <= 0 or self.device_upload_chunk_max_bytes <= 0:
            raise ValueError("设备上传大小限制必须大于 0")
        if self.device_upload_chunk_max_bytes > self.device_upload_max_bytes:
            raise ValueError("设备上传分块不能大于完整文件上限")
        if self.device_upload_expiry_hours <= 0 or self.device_max_open_uploads <= 0:
            raise ValueError("设备上传过期时间和并发数必须大于 0")
        if self.device_min_free_bytes < 0:
            raise ValueError("LISTENING_DEVICE_MIN_FREE_BYTES 不能小于 0")
        if self.transcript_retention_days <= 0 or self.analysis_retention_days <= 0:
            raise ValueError("文本与报告留存天数必须大于 0")

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        data_dir = _path("LISTENING_DATA_DIR", PROJECT_ROOT / "data")
        return cls(
            data_dir=data_dir,
            inbox_dir=_path("LISTENING_INBOX_DIR", data_dir / "inbox"),
            recordings_dir=_path("LISTENING_RECORDINGS_DIR", data_dir / "recordings"),
            staging_dir=_path("LISTENING_STAGING_DIR", data_dir / "staging"),
            device_uploads_dir=_path(
                "LISTENING_DEVICE_UPLOADS_DIR", data_dir / "device-uploads"
            ),
            knowledge_dir=_path("LISTENING_KNOWLEDGE_DIR", data_dir / "knowledge"),
            database_url=os.getenv(
                "LISTENING_DATABASE_URL",
                "postgresql://postgres@127.0.0.1:5432/mydb",
            ),
            database_admin_url=os.getenv(
                "LISTENING_DATABASE_ADMIN_URL",
                os.getenv("LISTENING_DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/mydb"),
            ),
            database_runtime_role=os.getenv("LISTENING_DATABASE_RUNTIME_ROLE", ""),
            database_readonly_role=os.getenv("LISTENING_DATABASE_READONLY_ROLE", ""),
            embedding_dimensions=int(os.getenv("LISTENING_EMBEDDING_DIMENSIONS", "1024")),
            security_mode=os.getenv("LISTENING_SECURITY_MODE", "development").lower(),
            security_min_password_length=int(os.getenv(
                "LISTENING_SECURITY_MIN_PASSWORD_LENGTH", "8"
            )),
            audio_retention_days=int(os.getenv("LISTENING_AUDIO_RETENTION_DAYS", "7")),
            temp_retention_hours=int(os.getenv("LISTENING_TEMP_RETENTION_HOURS", "24")),
            session_chunk_minutes=int(os.getenv("LISTENING_SESSION_CHUNK_MINUTES", "30")),
            session_chunk_overlap_seconds=int(os.getenv(
                "LISTENING_SESSION_CHUNK_OVERLAP_SECONDS", "5"
            )),
            session_silence_window_seconds=int(os.getenv(
                "LISTENING_SESSION_SILENCE_WINDOW_SECONDS", "120"
            )),
            session_silence_noise_db=int(os.getenv(
                "LISTENING_SESSION_SILENCE_NOISE_DB", "-35"
            )),
            session_silence_min_seconds=float(os.getenv(
                "LISTENING_SESSION_SILENCE_MIN_SECONDS", "0.8"
            )),
            session_queue_enabled=os.getenv(
                "LISTENING_SESSION_QUEUE_ENABLED", "true"
            ).lower() in {"1", "true", "yes", "on"},
            session_queue_poll_seconds=float(os.getenv(
                "LISTENING_SESSION_QUEUE_POLL_SECONDS", "3"
            )),
            session_lease_seconds=int(os.getenv(
                "LISTENING_SESSION_LEASE_SECONDS", "7200"
            )),
            session_max_attempts=int(os.getenv(
                "LISTENING_SESSION_MAX_ATTEMPTS", "3"
            )),
            max_recording_devices=int(os.getenv(
                "LISTENING_MAX_RECORDING_DEVICES", "50"
            )),
            device_security_mode=os.getenv(
                "LISTENING_DEVICE_SECURITY_MODE", "optional"
            ).lower(),
            device_timestamp_tolerance_seconds=int(os.getenv(
                "LISTENING_DEVICE_TIMESTAMP_TOLERANCE_SECONDS", "300"
            )),
            device_upload_max_bytes=int(os.getenv(
                "LISTENING_DEVICE_UPLOAD_MAX_BYTES", str(3 * 1024 ** 3)
            )),
            device_upload_chunk_max_bytes=int(os.getenv(
                "LISTENING_DEVICE_UPLOAD_CHUNK_MAX_BYTES", str(32 * 1024 ** 2)
            )),
            device_upload_expiry_hours=int(os.getenv(
                "LISTENING_DEVICE_UPLOAD_EXPIRY_HOURS", "24"
            )),
            device_max_open_uploads=int(os.getenv(
                "LISTENING_DEVICE_MAX_OPEN_UPLOADS", "2"
            )),
            device_min_free_bytes=int(os.getenv(
                "LISTENING_DEVICE_MIN_FREE_BYTES", str(10 * 1024 ** 3)
            )),
            device_require_https=os.getenv(
                "LISTENING_DEVICE_REQUIRE_HTTPS", "false"
            ).lower() in {"1", "true", "yes", "on"},
            transcript_retention_days=int(os.getenv(
                "LISTENING_TRANSCRIPT_RETENTION_DAYS", "90"
            )),
            analysis_retention_days=int(os.getenv(
                "LISTENING_ANALYSIS_RETENTION_DAYS", "365"
            )),
            retention_enabled=os.getenv("LISTENING_RETENTION_ENABLED", "true").lower()
            in {"1", "true", "yes", "on"},
            api_url=os.getenv("LISTENING_API_URL", "http://127.0.0.1:8000").rstrip("/"),
            cors_origins=_csv(
                "LISTENING_CORS_ORIGINS",
                "http://127.0.0.1:8501,http://localhost:8501",
            ),
            asr_model_path=_path(
                "LISTENING_ASR_MODEL_PATH",
                Path("/Users/admin/funasr-project/models/SenseVoiceSmall"),
            ),
            asr_device=os.getenv("LISTENING_ASR_DEVICE", "cpu"),
            speaker_model_path=_optional_path("LISTENING_SPEAKER_MODEL_PATH"),
            llm_mode=os.getenv("LISTENING_LLM_MODE", "ollama").lower(),
            ollama_base_url=os.getenv("LISTENING_OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            llm_base_url=os.getenv("LISTENING_LLM_BASE_URL", "http://127.0.0.1:11434/v1"),
            llm_model=os.getenv("LISTENING_LLM_MODEL", "qwen3.8:27b-mlx"),
            llm_api_key=os.getenv("LISTENING_LLM_API_KEY", "local"),
            embedding_model=os.getenv("LISTENING_EMBEDDING_MODEL", "bge-m3:latest"),
            reranker_mode=os.getenv("LISTENING_RERANKER_MODE", "auto").lower(),
            xinference_base_url=os.getenv("LISTENING_XINFERENCE_BASE_URL", "http://127.0.0.1:9997"),
            xinference_reranker_model=os.getenv(
                "LISTENING_XINFERENCE_RERANKER_MODEL", "bge-reranker-v2-m3"
            ),
            xinference_api_key=os.getenv("LISTENING_XINFERENCE_API_KEY", ""),
            reranker_model_path=_optional_path(
                "LISTENING_RERANKER_MODEL_PATH",
                Path("/Users/admin/.xinference/cache/v2/bge-reranker-v2-m3-pytorch-none"),
            ),
            reranker_device=os.getenv("LISTENING_RERANKER_DEVICE", "cpu"),
            rag_top_k=int(os.getenv("LISTENING_RAG_TOP_K", "5")),
            rag_candidate_k=int(os.getenv("LISTENING_RAG_CANDIDATE_K", "20")),
            rag_min_score=float(os.getenv("LISTENING_RAG_MIN_SCORE", "0.35")),
            rag_vector_weight=float(os.getenv("LISTENING_RAG_VECTOR_WEIGHT", "0.8")),
            rag_chunk_size=int(os.getenv("LISTENING_RAG_CHUNK_SIZE", "800")),
            rag_chunk_overlap=int(os.getenv("LISTENING_RAG_CHUNK_OVERLAP", "120")),
        )

    def prepare_directories(self) -> None:
        for path in (
            self.data_dir, self.inbox_dir, self.recordings_dir,
            self.staging_dir, self.device_uploads_dir, self.knowledge_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
