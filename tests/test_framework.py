from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app.audio_files import publish_staged_audio
from app.adapters.audio_sources import (
    DeviceBinding, DirectoryAudioSource, MultiDeviceAudioSource, RecorderProtocolAdapter,
)
from app.adapters.device_client import DeviceOutbox
from app.adapters.rag import PostgresKnowledgeBase, RerankerError, XinferenceReranker
from app.pipeline import AudioProcessingPipeline, DisabledAnalyzer, ManagementAnalyzer
from app.query_router import QueryIntent, QueryRouter, RoutedQuestionService
from app.retrieval import analysis_queries
from app.models import JobState
from app.config import Settings
from app.sessions import RetentionManager, SessionProcessor


class FakeTranscriber:
    def transcribe(self, audio: object) -> str:
        return "客户确认下周下单，采购原料可能延期。"


class FakeDeviceAdapter(RecorderProtocolAdapter):
    def __init__(self, binding: DeviceBinding, path: Path):
        super().__init__(binding)
        self.path = path

    def poll(self):
        return [self.audio_item(self.path)]


class FakeGenerator:
    def generate(self, *, system: str, user: str) -> str:
        del system, user
        return json.dumps({
            "summary": "存在订单机会和采购风险",
            "sales_and_orders": ["客户计划下单"],
            "procurement_risks": ["原料可能延期"],
            "process_blockers": [],
            "evidence": ["下周下单", "原料可能延期"],
        }, ensure_ascii=False)


class FakeEmbedder:
    model = "fake-embedding"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(text.count("采购")), float(text.count("销售")), 1.0] for text in texts]


class BrokenEmbedder(FakeEmbedder):
    def embed(self, texts: list[str]) -> list[list[float]]:
        del texts
        return []


class FailingReranker:
    def score(self, query: str, documents: list[str]) -> list[float]:
        del query, documents
        raise RerankerError("reranker offline")


class InvalidGenerator:
    def generate(self, *, system: str, user: str) -> str:
        del system, user
        return json.dumps({
            "summary": "类型错误",
            "sales_and_orders": "不应该是字符串",
            "procurement_risks": [],
            "process_blockers": [],
            "evidence": [],
        }, ensure_ascii=False)


class AnswerGenerator:
    def generate(self, *, system: str, user: str) -> str:
        del system, user
        return json.dumps({"answer": "测试回答"}, ensure_ascii=False)


class FakeBusinessRepository:
    def list_devices(self, limit):
        del limit
        return [{"id": "recorder-01", "employee_id": "employee-001", "enabled": True}]

    def list_reviews(self, *, limit):
        del limit
        return []

    def list_sessions(self, limit):
        del limit
        return [{"id": "shift-01", "employee_id": "employee-001", "state": "completed"}]


class FakeKnowledgeBase:
    def search(self, query: str, limit: int = 5):
        del query, limit
        return []

    def ingest(self, paths):
        del paths
        return 0

    def status(self):
        return {"ready": True}


class MemoryJobRepository:
    def __init__(self):
        self.jobs = {}

    def save(self, job):
        self.jobs[job.id] = job

    def get(self, job_id):
        return self.jobs.get(job_id)


class FakeRetentionRepository:
    def __init__(self, candidates):
        self.candidates = candidates
        self.deleted = []

    def audio_retention_candidates(self, cutoff):
        del cutoff
        return self.candidates

    def record_audio_deletion(self, candidate, size, deleted_at, *, reason):
        self.deleted.append((candidate, size, deleted_at, reason))


def knowledge_without_database(root: Path, embedder, *, reranker=None, required=False):
    knowledge = object.__new__(PostgresKnowledgeBase)
    knowledge.directory = root
    knowledge.embedder = embedder
    knowledge.embedding_dimensions = 3
    knowledge.reranker = reranker
    knowledge.reranker_required = required
    knowledge._last_reranker_error = None
    knowledge.candidate_k = 20
    knowledge.chunk_size = 50
    knowledge.chunk_overlap = 5
    return knowledge


class FrameworkTests(unittest.TestCase):
    def test_query_router_separates_data_enterprise_and_general_questions(self) -> None:
        router = QueryRouter()
        self.assertEqual(
            router.route("员工 employee-001 最近有几个班次").intent,
            QueryIntent.BUSINESS_DATA,
        )
        self.assertEqual(
            router.route("采购延期按公司制度如何上报").intent,
            QueryIntent.ENTERPRISE_KNOWLEDGE,
        )
        self.assertEqual(router.route("什么是语音识别").intent, QueryIntent.GENERAL)

    def test_enterprise_question_refuses_to_invent_when_retrieval_is_empty(self) -> None:
        result = RoutedQuestionService(
            FakeKnowledgeBase(), AnswerGenerator(), FakeBusinessRepository()
        ).ask("采购延期按公司制度如何处理")
        self.assertEqual(result.intent, QueryIntent.ENTERPRISE_KNOWLEDGE.value)
        self.assertFalse(result.grounded)
        self.assertIn("没有找到足够依据", result.answer)

    def test_long_analysis_builds_bounded_business_queries(self) -> None:
        text = "天气很好。" + "采购延期需要上报。" * 20 + "客户订单等待审批。" * 20
        queries = analysis_queries(text)
        self.assertLessEqual(len(queries), 6)
        self.assertTrue(all(any(term in query for term in ("采购", "客户")) for query in queries))

    def test_hybrid_keyword_scoring_rewards_matching_business_terms(self) -> None:
        terms = PostgresKnowledgeBase._keyword_terms("采购延期如何上报")
        relevant = PostgresKnowledgeBase._lexical_score(terms, "采购发生延期后需要立即上报")
        unrelated = PostgresKnowledgeBase._lexical_score(terms, "今天的天气很好")
        self.assertGreater(relevant, unrelated)

    def test_knowledge_base_discovers_and_splits_documents(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "采购制度.md").write_text("采购延期需要上报。", encoding="utf-8")
            (root / "ignored.pdf").touch()
            knowledge = knowledge_without_database(root, FakeEmbedder())
            documents = knowledge._document_paths([])
            chunks = knowledge._split("采购延期需要上报。")
        self.assertEqual([path.name for path in documents], ["采购制度.md"])
        self.assertEqual(chunks, ["采购延期需要上报。"])

    def test_directory_source_uses_first_folder_as_source_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "meeting-room-01" / "sample.wav"
            audio.parent.mkdir()
            audio.touch()
            items = list(DirectoryAudioSource(Path(directory)).poll())
        self.assertEqual(items[0].source_id, "meeting-room-01")

    def test_directory_source_waits_for_file_stability_window(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "meeting-room-01" / "sample.wav"
            audio.parent.mkdir()
            audio.touch()
            source = DirectoryAudioSource(Path(directory), min_age_seconds=2.0)
            self.assertEqual(list(source.poll()), [])
            old = time.time() - 3.0
            os.utime(audio, (old, old))
            items = list(source.poll())
        self.assertEqual([item.path for item in items], [audio])

    def test_multi_device_source_preserves_device_employee_assignment(self) -> None:
        adapter = FakeDeviceAdapter(
            DeviceBinding("recorder-01", "employee-001"), Path("sample.wav")
        )
        item = list(MultiDeviceAudioSource([adapter], max_devices=50).poll())[0]
        self.assertEqual(item.source_id, "recorder-01")
        self.assertEqual(item.metadata["assigned_employee_id"], "employee-001")
        self.assertEqual(item.metadata["attribution_method"], "device_assignment")

    def test_multi_device_source_rejects_duplicate_ids(self) -> None:
        binding = DeviceBinding("recorder-01", "employee-001")
        with self.assertRaisesRegex(ValueError, "不能重复"):
            MultiDeviceAudioSource([
                FakeDeviceAdapter(binding, Path("one.wav")),
                FakeDeviceAdapter(binding, Path("two.wav")),
            ])

    def test_device_outbox_survives_reopen_and_schedules_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "recording.wav"
            audio.write_bytes(b"device-audio")
            database = root / "outbox.db"
            outbox = DeviceOutbox(database)
            outbox.enqueue("recording-001", audio, datetime.now().date())
            first = outbox.next_due()
            outbox.retry("recording-001", "network offline", 1)
            reopened = DeviceOutbox(database)
            with reopened._connect() as connection:
                saved = dict(connection.execute(
                    "SELECT * FROM recording_outbox WHERE recording_id = ?",
                    ("recording-001",),
                ).fetchone())
        self.assertEqual(first["recording_id"], "recording-001")
        self.assertEqual(saved["state"], "waiting_retry")
        self.assertEqual(saved["attempts"], 1)

    def test_publish_staged_audio_uses_source_directory_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staged = root / "recording.part"
            staged.write_bytes(b"audio")
            target = publish_staged_audio(
                staged, root / "inbox", "meeting-room-01", "recording.wav"
            )
            self.assertEqual(target.read_bytes(), b"audio")
            duplicate = root / "duplicate.part"
            duplicate.write_bytes(b"new")
            with self.assertRaises(FileExistsError):
                publish_staged_audio(
                    duplicate, root / "inbox", "meeting-room-01", "recording.wav"
                )
            self.assertEqual(duplicate.read_bytes(), b"new")

    def test_pipeline_persists_transcript_and_skips_disabled_llm(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "sample.wav"
            audio.touch()
            repository = MemoryJobRepository()
            pipeline = AudioProcessingPipeline(
                FakeTranscriber(), FakeKnowledgeBase(),
                DisabledAnalyzer(), repository,
            )
            job = pipeline.process(audio)
            saved = repository.get(job.id)
        self.assertEqual(job.state, JobState.COMPLETED)
        self.assertEqual(saved.transcript, "客户确认下周下单，采购原料可能延期。")
        self.assertEqual(saved.analysis.status, "skipped")

    def test_session_chunk_defers_analysis_until_shift_aggregation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "chunk.flac"
            audio.touch()
            repository = MemoryJobRepository()
            knowledge = FakeKnowledgeBase()
            analyzer = ManagementAnalyzer(FakeGenerator())
            pipeline = AudioProcessingPipeline(
                FakeTranscriber(), knowledge, analyzer, repository,
            )
            job = pipeline.process(
                audio, session_id="shift-1", chunk_index=0,
                chunk_start_seconds=0, chunk_end_seconds=1800, analyze=False,
            )
        self.assertEqual(job.state, JobState.COMPLETED)
        self.assertEqual(job.analysis.status, "deferred")
        self.assertEqual(job.session_id, "shift-1")

    def test_retention_only_deletes_files_inside_managed_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recordings = root / "recordings"
            recordings.mkdir()
            managed = recordings / "old.m4a"
            managed.write_bytes(b"managed")
            outside = root / "outside.m4a"
            outside.write_bytes(b"outside")
            settings = replace(
                Settings.from_env(), data_dir=root, inbox_dir=root / "inbox",
                recordings_dir=recordings, staging_dir=root / "staging",
                knowledge_dir=root / "knowledge",
            )
            settings.prepare_directories()
            repository = FakeRetentionRepository([
                {"kind": "session", "record_id": "s1", "session_id": "s1",
                 "job_id": None, "path": str(managed), "audio_sha256": "hash"},
                {"kind": "job", "record_id": "j1", "session_id": None,
                 "job_id": "j1", "path": str(outside), "audio_sha256": "hash"},
            ])
            result = RetentionManager(settings, repository).cleanup(
                dry_run=False, now=datetime.now(timezone.utc)
            )
            managed_exists = managed.exists()
            outside_exists = outside.exists()
        self.assertEqual(result["files"], 1)
        self.assertFalse(managed_exists)
        self.assertTrue(outside_exists)
        self.assertEqual(len(repository.deleted), 1)

    def test_session_time_labels_support_full_workdays(self) -> None:
        self.assertEqual(SessionProcessor._clock(8 * 3600 + 65), "08:01:05")

    def test_overlapping_chunk_text_is_not_repeated(self) -> None:
        merged, segments = SessionProcessor._merge_jobs([
            SimpleNamespace(
                transcript="客户说今天提交采购申请。负责人稍后确认。",
                chunk_start_seconds=0, chunk_end_seconds=30, chunk_index=0,
            ),
            SimpleNamespace(
                transcript="负责人稍后确认。随后财务完成审批。",
                chunk_start_seconds=25, chunk_end_seconds=55, chunk_index=1,
            ),
        ])
        self.assertEqual(merged.count("负责人稍后确认"), 1)
        self.assertTrue(any(item.start_seconds >= 25 for item in segments))
        self.assertTrue(all(item.timing_source == "estimated" for item in segments))

    def test_risk_findings_are_linked_to_reviewable_audio_range(self) -> None:
        sentence = SessionProcessor._sentence_segments(
            "这个事情不归我负责。", 60, 70, chunk_index=1
        )[0]
        findings = SessionProcessor._review_findings(
            ["员工表示事情不归自己负责"], [sentence]
        )
        self.assertEqual(findings[0]["start_seconds"], 60)
        self.assertEqual(findings[0]["evidence_text"], "这个事情不归我负责。")

    def test_session_employee_id_rejects_parent_directory(self) -> None:
        processor = object.__new__(SessionProcessor)
        with self.assertRaisesRegex(ValueError, "单层名称"):
            processor.create("..", datetime.now(timezone.utc).date(), Path("unused.m4a"))

    def test_management_analysis_parses_structured_output(self) -> None:
        report = ManagementAnalyzer(FakeGenerator()).analyze("测试文本", [])
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.procurement_risks, ["原料可能延期"])

    def test_management_analysis_rejects_wrong_field_types(self) -> None:
        report = ManagementAnalyzer(InvalidGenerator()).analyze("测试文本", [])
        self.assertEqual(report.status, "unstructured")

    def test_embedding_count_mismatch_is_not_silently_stored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "knowledge.md"
            document.write_text("采购延期需要上报。", encoding="utf-8")
            knowledge = knowledge_without_database(root, BrokenEmbedder())
            with self.assertRaisesRegex(RuntimeError, "向量数量"):
                knowledge._embed_batches([document.read_text(encoding="utf-8")])

    def test_optional_reranker_failure_falls_back_to_vector_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "knowledge.md"
            document.write_text("采购延期需要上报。", encoding="utf-8")
            knowledge = knowledge_without_database(
                root, FakeEmbedder(), reranker=FailingReranker(), required=False
            )
            candidates = [(0.8, {"content": "采购延期需要上报。"})]
            result = knowledge._apply_reranker("采购问题", candidates)
        self.assertEqual(result, candidates)
        self.assertEqual(knowledge._last_reranker_error, "reranker offline")

    def test_required_reranker_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "knowledge.md"
            document.write_text("采购延期需要上报。", encoding="utf-8")
            knowledge = knowledge_without_database(
                root, FakeEmbedder(), reranker=FailingReranker(), required=True
            )
            with self.assertRaisesRegex(RerankerError, "offline"):
                knowledge._apply_reranker(
                    "采购问题", [(0.8, {"content": "采购延期需要上报。"})]
                )

    def test_xinference_reranker_restores_original_document_order(self) -> None:
        reranker = XinferenceReranker(model="bge-reranker-v2-m3")
        response = {"results": [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.2},
        ]}
        with patch.object(reranker, "_request", return_value=response):
            scores = reranker.score("采购", ["销售制度", "采购制度"])
        self.assertEqual(scores, [0.2, 0.9])


if __name__ == "__main__":
    unittest.main()
