"""Processing pipeline for transcription, retrieval and management analysis."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Sequence

from app.audio_files import audio_sha256
from app.models import AnalysisReport, AudioItem, JobState, KnowledgeHit, ProcessingJob
from app.interfaces import Analyzer, JobRepository, KnowledgeBase, TextGenerator, Transcriber
from app.retrieval import retrieve_for_analysis


SYSTEM_PROMPT = """你是企业录音分析助手。只根据转写文本和给出的知识库上下文分析，不补造事实。
知识库为空或依据不足时，只能描述录音中可直接观察的行为线索，不得推断或编造公司制度。
输出严格 JSON，字段为 summary、sales_and_orders、procurement_risks、process_blockers、
responsibility_risks、evidence；后五项必须是字符串数组。responsibility_risks 只记录可复核的
责任转移、无依据归责、拒绝但不给出客观限制、承诺却不明确负责人或期限等行为线索，不评价人格，
不把线索写成确定事实。敏感结论必须在 evidence 中保留可核对的原文片段，并交由人工复核。"""


class DisabledAnalyzer:
    def analyze(self, transcript: str, context: Sequence[KnowledgeHit]) -> AnalysisReport:
        del transcript, context
        return AnalysisReport(status="skipped", summary="本地大模型尚未配置，仅完成语音转写。")


class ManagementAnalyzer:
    """Chunked map/reduce analysis so long recordings do not enter one context window."""

    def __init__(self, generator: TextGenerator, chunk_chars: int = 12_000) -> None:
        self.generator = generator
        self.chunk_chars = chunk_chars

    def analyze(self, transcript: str, context: Sequence[KnowledgeHit]) -> AnalysisReport:
        chunks = self._chunks(transcript)
        context_text = "\n\n".join(f"[{hit.source}] {hit.content}" for hit in context) or "（知识库为空）"
        partials = [self.generator.generate(
            system=SYSTEM_PROMPT,
            user=f"知识库上下文：\n{context_text}\n\n第 {index + 1}/{len(chunks)} 段转写：\n{chunk}",
        ) for index, chunk in enumerate(chunks)]
        if len(partials) == 1:
            raw = partials[0]
        else:
            raw = self.generator.generate(
                system=SYSTEM_PROMPT,
                user="合并以下分段分析，去重并保留证据，不得增加新事实：\n\n" + "\n\n".join(partials),
            )
        return self._parse_report(raw)

    def _chunks(self, text: str) -> list[str]:
        if not text.strip():
            return [""]
        return [text[start:start + self.chunk_chars] for start in range(0, len(text), self.chunk_chars)]

    @staticmethod
    def _parse_report(raw: str) -> AnalysisReport:
        data = ManagementAnalyzer._first_json_object(raw)
        if data is None:
            return AnalysisReport(status="unstructured", summary=raw.strip(), raw_response=raw)
        list_fields = (
            "sales_and_orders", "procurement_risks", "process_blockers",
            "responsibility_risks", "evidence"
        )
        if not isinstance(data.get("summary", ""), str) or any(
            not isinstance(data.get(field, []), list)
            or not all(isinstance(item, str) for item in data.get(field, []))
            for field in list_fields
        ):
            return AnalysisReport(status="unstructured", summary=raw.strip(), raw_response=raw)
        return AnalysisReport(
            status="completed",
            summary=data.get("summary", ""),
            sales_and_orders=data.get("sales_and_orders", []),
            procurement_risks=data.get("procurement_risks", []),
            process_blockers=data.get("process_blockers", []),
            responsibility_risks=data.get("responsibility_risks", []),
            evidence=data.get("evidence", []),
            raw_response=raw,
        )

    @staticmethod
    def _first_json_object(raw: str) -> dict[str, object] | None:
        decoder = json.JSONDecoder()
        for match in re.finditer(r"\{", raw):
            try:
                value, _ = decoder.raw_decode(raw[match.start():])
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
        return None


class AudioProcessingPipeline:
    def __init__(
        self,
        transcriber: Transcriber,
        knowledge: KnowledgeBase,
        analyzer: Analyzer,
        repository: JobRepository,
        *,
        rag_top_k: int = 5,
    ) -> None:
        self.transcriber = transcriber
        self.knowledge = knowledge
        self.analyzer = analyzer
        self.repository = repository
        self.rag_top_k = rag_top_k

    def process(
        self,
        path: str | Path,
        *,
        source_id: str = "manual",
        sha256: str | None = None,
        session_id: str | None = None,
        chunk_index: int | None = None,
        chunk_start_seconds: float | None = None,
        chunk_end_seconds: float | None = None,
        audio_metadata: dict[str, object] | None = None,
        analyze: bool = True,
    ) -> ProcessingJob:
        audio_path = Path(path).expanduser().resolve()
        if not audio_path.is_file():
            raise FileNotFoundError(f"找不到音频文件: {audio_path}")
        fingerprint = sha256 or audio_sha256(audio_path)
        job = ProcessingJob(
            audio=AudioItem(
                path=audio_path, source_id=source_id, sha256=fingerprint,
                metadata=audio_metadata or {},
            ),
            session_id=session_id,
            chunk_index=chunk_index,
            chunk_start_seconds=chunk_start_seconds,
            chunk_end_seconds=chunk_end_seconds,
        )
        self.repository.save(job)
        try:
            job.transition(JobState.TRANSCRIBING)
            self.repository.save(job)
            job.transcript = self.transcriber.transcribe(audio_path)

            if not analyze:
                job.analysis = AnalysisReport(
                    status="deferred", summary="分片仅完成转写，等待班次级汇总分析。"
                )
                job.transition(JobState.COMPLETED)
                self.repository.save(job)
                return job

            job.transition(JobState.ANALYZING)
            self.repository.save(job)
            context = retrieve_for_analysis(
                self.knowledge, job.transcript, limit=self.rag_top_k
            )
            job.analysis = self.analyzer.analyze(job.transcript, context)
            job.transition(JobState.COMPLETED)
            self.repository.save(job)
            return job
        except Exception as exc:
            job.error = str(exc)
            job.transition(JobState.FAILED)
            self.repository.save(job)
            raise
