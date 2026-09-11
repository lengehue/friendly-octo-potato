"""Core data models shared by all modules."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobState(str, Enum):
    RECEIVED = "received"
    TRANSCRIBING = "transcribing"
    ANALYZING = "analyzing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class AudioItem:
    path: Path
    source_id: str = "manual"
    sha256: str = ""
    captured_at: str = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class KnowledgeHit:
    content: str
    source: str
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AnalysisReport:
    status: str
    summary: str = ""
    sales_and_orders: list[str] = field(default_factory=list)
    procurement_risks: list[str] = field(default_factory=list)
    process_blockers: list[str] = field(default_factory=list)
    responsibility_risks: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    raw_response: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TranscriptSegment:
    """A reviewable sentence mapped to the original shift recording."""

    text: str
    start_seconds: float
    end_seconds: float
    speaker: str | None = None
    timing_source: str = "estimated"
    chunk_index: int | None = None


@dataclass
class ProcessingJob:
    audio: AudioItem
    id: str = field(default_factory=lambda: uuid4().hex)
    state: JobState = JobState.RECEIVED
    transcript: str = ""
    analysis: AnalysisReport | None = None
    error: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    session_id: str | None = None
    chunk_index: int | None = None
    chunk_start_seconds: float | None = None
    chunk_end_seconds: float | None = None
    audio_deleted_at: str | None = None

    def transition(self, state: JobState) -> None:
        self.state = state
        self.updated_at = utc_now()
