"""Persistent local RAG with Ollama embeddings and an optional local reranker."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psycopg
import numpy as np
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from app.interfaces import Embedder, Reranker
from app.models import KnowledgeHit


SUPPORTED_DOCUMENT_SUFFIXES = {".txt", ".md", ".markdown", ".json", ".csv"}


class RerankerError(RuntimeError):
    pass


class XinferenceReranker:
    """Use a running Xinference rerank model without loading it again."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:9997",
        model: str = "bge-reranker-v2-m3",
        api_key: str = "",
        timeout: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, endpoint: str, payload: dict[str, object] | None = None) -> dict[str, object]:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(
            f"{self.base_url}{endpoint}", data=data,
            method="GET" if data is None else "POST", headers=headers,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, json.JSONDecodeError) as exc:
            raise RerankerError(f"Xinference 请求失败 ({endpoint}): {exc}") from exc

    def is_available(self) -> bool:
        body = self._request("/v1/models")
        models = body.get("data", [])
        if not isinstance(models, list):
            return False
        return any(
            isinstance(item, dict) and item.get("id") == self.model
            for item in models
        )

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        body = self._request("/v1/rerank", {
            "model": self.model,
            "query": query,
            "documents": list(documents),
            "top_n": len(documents),
            "return_documents": False,
        })
        results = body.get("results")
        if not isinstance(results, list):
            raise RerankerError("Xinference rerank 返回中缺少 results")
        scores = [float("-inf")] * len(documents)
        for item in results:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            score = item.get("relevance_score")
            if isinstance(index, int) and 0 <= index < len(scores) and isinstance(score, (int, float)):
                scores[index] = float(score)
        return scores


class LocalCrossEncoderReranker:
    """Load BGE reranker from a local Hugging Face-format directory only."""

    def __init__(self, model_path: Path, device: str = "cpu", max_length: int = 1024) -> None:
        if not model_path.is_dir():
            raise FileNotFoundError(f"找不到本地 reranker 模型目录: {model_path}")
        self.model_path = model_path
        self.device = device
        self.max_length = max_length
        self._tokenizer = None
        self._model = None

    def _load(self) -> None:
        if self._model is not None:
            return
        try:
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as exc:
            raise RuntimeError("缺少 transformers，无法加载本地 reranker") from exc
        self._tokenizer = AutoTokenizer.from_pretrained(
            self.model_path, local_files_only=True, trust_remote_code=True
        )
        self._model = AutoModelForSequenceClassification.from_pretrained(
            self.model_path, local_files_only=True, trust_remote_code=True
        ).to(self.device)
        self._model.eval()

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        self._load()
        import torch

        pairs = [[query, document] for document in documents]
        inputs = self._tokenizer(
            pairs, padding=True, truncation=True, max_length=self.max_length,
            return_tensors="pt",
        ).to(self.device)
        with torch.no_grad():
            scores = self._model(**inputs, return_dict=True).logits.view(-1).float().cpu().tolist()
        return [float(score) for score in scores]


class PostgresKnowledgeBase:
    """Persistent pgvector knowledge store backed by PostgreSQL."""

    def __init__(
        self,
        database_url: str,
        directory: Path,
        embedder: Embedder,
        *,
        embedding_dimensions: int = 1024,
        reranker: Reranker | None = None,
        reranker_required: bool = True,
        candidate_k: int = 20,
        min_score: float = 0.35,
        vector_weight: float = 0.8,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
    ) -> None:
        if chunk_size <= 0 or chunk_overlap < 0 or chunk_overlap >= chunk_size:
            raise ValueError("RAG 分块参数不合法")
        if embedding_dimensions <= 0:
            raise ValueError("Embedding 维度必须大于 0")
        self.database_url = database_url
        self.embedding_dimensions = embedding_dimensions
        self.directory = directory
        self.embedder = embedder
        self.reranker = reranker
        self.reranker_required = reranker_required
        self._last_reranker_error: str | None = None
        self.candidate_k = candidate_k
        self.min_score = min_score
        self.vector_weight = vector_weight
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def _connect(self):
        connection = psycopg.connect(self.database_url, row_factory=dict_row)
        register_vector(connection)
        return connection


    def ingest(self, paths: Sequence[Path]) -> int:
        documents = self._document_paths(paths)
        indexed_chunks = 0
        for path in documents:
            content = self._read_document(path)
            checksum = hashlib.sha256(content.encode("utf-8")).hexdigest()
            source = str(path.resolve())
            with self._connect() as connection:
                current = connection.execute(
                    "SELECT checksum, embedding_model FROM knowledge_chunks WHERE source = %s LIMIT 1",
                    (source,),
                ).fetchone()
            if current and current["checksum"] == checksum and current["embedding_model"] == self.embedder.model:
                continue
            chunks = self._split(content)
            embeddings = self._embed_batches(chunks)
            created_at = datetime.now(timezone.utc).isoformat()
            with self._connect() as connection:
                connection.execute("DELETE FROM knowledge_chunks WHERE source = %s", (source,))
                with connection.cursor() as cursor:
                    cursor.executemany("""
                        INSERT INTO knowledge_chunks (
                            id, source, checksum, chunk_index, content,
                            embedding_model, embedding, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """, [
                        (
                            hashlib.sha256(
                                f"{source}:{checksum}:{index}".encode()
                            ).hexdigest(),
                            source, checksum, index, chunk, self.embedder.model,
                            vector, created_at,
                        )
                        for index, (chunk, vector) in enumerate(zip(chunks, embeddings))
                    ])
            indexed_chunks += len(chunks)
        return indexed_chunks

    def search(self, query: str, limit: int = 5) -> Sequence[KnowledgeHit]:
        if not query.strip() or limit <= 0:
            return []
        query_embeddings = self.embedder.embed([query[:12_000]])
        if len(query_embeddings) != 1 or not query_embeddings[0]:
            raise RuntimeError("Embedding 模型未返回有效的查询向量")
        query_vector = query_embeddings[0]
        if len(query_vector) != self.embedding_dimensions:
            raise RuntimeError(
                f"查询向量维度应为 {self.embedding_dimensions}，实际为 {len(query_vector)}"
            )
        candidate_limit = max(limit, self.candidate_k)
        query_parameter = np.asarray(query_vector, dtype=np.float32)
        terms = self._keyword_terms(query)
        with self._connect() as connection:
            semantic_rows = connection.execute(
                "SELECT source, chunk_index, content, "
                "1 - (embedding <=> %s) AS score FROM knowledge_chunks "
                "WHERE embedding_model = %s "
                "ORDER BY embedding <=> %s LIMIT %s",
                (query_parameter, self.embedder.model, query_parameter, candidate_limit),
            ).fetchall()
            lexical_rows = connection.execute(
                "SELECT source, chunk_index, content FROM knowledge_chunks "
                "WHERE embedding_model = %s AND content ILIKE ANY(%s) LIMIT %s",
                (self.embedder.model, [f"%{term}%" for term in terms], candidate_limit),
            ).fetchall() if terms else []
        merged: dict[tuple[str, int], dict[str, object]] = {}
        for row in semantic_rows:
            key = (str(row["source"]), int(row["chunk_index"]))
            item = dict(row)
            item["vector_score"] = float(row["score"])
            merged[key] = item
        for row in lexical_rows:
            key = (str(row["source"]), int(row["chunk_index"]))
            merged.setdefault(key, {**dict(row), "vector_score": 0.0})
        candidates = []
        for row in merged.values():
            vector_score = float(row["vector_score"])
            lexical_score = self._lexical_score(terms, str(row["content"]))
            if vector_score < self.min_score and lexical_score < 0.34:
                continue
            score = (
                self.vector_weight * max(0.0, vector_score)
                + (1.0 - self.vector_weight) * lexical_score
            )
            row["lexical_score"] = lexical_score
            row["retrieval_score"] = score
            candidates.append((score, row))
        candidates.sort(key=lambda item: item[0], reverse=True)
        candidates = self._apply_reranker(query, candidates)
        return [
            KnowledgeHit(
                content=row["content"], source=row["source"], score=float(score),
                metadata={
                    "chunk_index": row["chunk_index"],
                    "vector_score": row.get("vector_score", 0.0),
                    "lexical_score": row.get("lexical_score", 0.0),
                    "retrieval_score": row.get("retrieval_score", score),
                    "reranked": self.reranker is not None,
                },
            )
            for score, row in candidates[:limit]
        ]

    @staticmethod
    def _keyword_terms(query: str) -> list[str]:
        terms: list[str] = []
        for word in re.findall(r"[A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}", query):
            if re.fullmatch(r"[\u4e00-\u9fff]+", word):
                pieces = [word[index:index + 2] for index in range(len(word) - 1)]
            else:
                pieces = [word.lower()]
            for piece in pieces:
                if piece not in terms:
                    terms.append(piece)
                if len(terms) >= 12:
                    return terms
        return terms

    @staticmethod
    def _lexical_score(terms: Sequence[str], content: str) -> float:
        if not terms:
            return 0.0
        normalized = content.lower()
        return sum(term.lower() in normalized for term in terms) / len(terms)

    def _apply_reranker(self, query: str, candidates: list[tuple[float, object]]):
        if self.reranker and candidates:
            try:
                scores = self.reranker.score(
                    query, [item[1]["content"] for item in candidates]
                )
                if len(scores) != len(candidates) or not all(math.isfinite(score) for score in scores):
                    raise RerankerError("Reranker 返回的分数数量或内容不正确")
                candidates = sorted(
                    [(score, item[1]) for score, item in zip(scores, candidates)],
                    key=lambda item: item[0], reverse=True,
                )
                self._last_reranker_error = None
            except (RerankerError, RuntimeError, ValueError) as exc:
                self._last_reranker_error = str(exc)
                if self.reranker_required:
                    raise
        return candidates

    def status(self) -> dict[str, object]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS chunks, COUNT(DISTINCT source) AS documents FROM knowledge_chunks"
            ).fetchone()
        pending = len(self._document_paths([])) if self.directory.exists() else 0
        return {
            "backend": "postgresql-pgvector",
            "ready": True,
            "document_count": int(row["documents"]),
            "chunk_count": int(row["chunks"]),
            "available_files": pending,
            "embedding_model": self.embedder.model,
            "reranker_enabled": self.reranker is not None,
            "reranker_required": self.reranker_required,
            "reranker_last_error": self._last_reranker_error,
            "retrieval_mode": "hybrid-vector-keyword",
            "min_score": self.min_score,
            "vector_weight": self.vector_weight,
            "directory": str(self.directory),
        }

    def _document_paths(self, paths: Sequence[Path]) -> list[Path]:
        roots = list(paths) or [self.directory]
        found: set[Path] = set()
        for root in roots:
            path = Path(root).expanduser()
            if path.is_file() and path.suffix.lower() in SUPPORTED_DOCUMENT_SUFFIXES:
                found.add(path.resolve())
            elif path.is_dir():
                found.update(
                    item.resolve() for item in path.rglob("*")
                    if item.is_file() and item.suffix.lower() in SUPPORTED_DOCUMENT_SUFFIXES
                )
            elif paths:
                raise FileNotFoundError(f"找不到知识库文件或目录: {path}")
        return sorted(found)

    @staticmethod
    def _read_document(path: Path) -> str:
        try:
            if path.suffix.lower() == ".json":
                data = json.loads(path.read_text(encoding="utf-8"))
                return json.dumps(data, ensure_ascii=False, indent=2)
            return path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法读取知识库文件 {path}: {exc}") from exc

    def _split(self, text: str) -> list[str]:
        normalized = "\n".join(line.strip() for line in text.splitlines()).strip()
        if not normalized:
            return []
        step = self.chunk_size - self.chunk_overlap
        return [normalized[start:start + self.chunk_size] for start in range(0, len(normalized), step)]

    def _embed_batches(self, chunks: list[str], batch_size: int = 16) -> list[list[float]]:
        embeddings: list[list[float]] = []
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start:start + batch_size]
            result = self.embedder.embed(batch)
            if len(result) != len(batch) or any(not vector for vector in result):
                raise RuntimeError("Embedding 模型返回的向量数量或内容不正确")
            if any(len(vector) != self.embedding_dimensions for vector in result):
                raise RuntimeError(
                    f"Embedding 向量维度必须为 {self.embedding_dimensions}"
                )
            embeddings.extend(result)
        return embeddings
