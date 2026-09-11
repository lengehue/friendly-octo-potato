"""Interfaces that isolate hardware, AI models, RAG and persistence."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Protocol, Sequence

from app.models import AnalysisReport, AudioItem, KnowledgeHit, ProcessingJob


class AudioSource(Protocol):
    def poll(self) -> Iterable[AudioItem]: ...


class Transcriber(Protocol):
    def transcribe(self, audio: str | Path | object) -> str: ...


class KnowledgeBase(Protocol):
    def search(self, query: str, limit: int = 5) -> Sequence[KnowledgeHit]: ...

    def ingest(self, paths: Sequence[Path]) -> int: ...

    def status(self) -> dict[str, object]: ...


class TextGenerator(Protocol):
    def generate(self, *, system: str, user: str) -> str: ...


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class Reranker(Protocol):
    def score(self, query: str, documents: Sequence[str]) -> list[float]: ...


class Analyzer(Protocol):
    def analyze(self, transcript: str, context: Sequence[KnowledgeHit]) -> AnalysisReport: ...


class JobRepository(Protocol):
    def save(self, job: ProcessingJob) -> None: ...

    def get(self, job_id: str) -> ProcessingJob | None: ...

    def list_recent(self, limit: int = 20) -> list[ProcessingJob]: ...

    def has_completed_audio(self, path: Path, sha256: str) -> bool: ...

    def attempt_count(self, path: Path, sha256: str) -> int: ...
