"""Create and connect all replaceable application components."""

from __future__ import annotations

from app.adapters.sensevoice import FunASRTranscriber
from app.adapters.rag import (
    LocalCrossEncoderReranker,
    RerankerError,
    PostgresKnowledgeBase,
    XinferenceReranker,
)
from app.adapters.llm import (
    OllamaClient,
    OllamaEmbedder,
    OllamaTextGenerator,
    OpenAICompatibleLocalLLM,
)
from app.adapters.database import PostgresJobRepository
from app.pipeline import AudioProcessingPipeline, DisabledAnalyzer, ManagementAnalyzer
from app.query_router import RoutedQuestionService
from app.config import Settings


def build_repository(settings: Settings) -> PostgresJobRepository:
    return PostgresJobRepository(settings.database_url)


def build_reranker(settings: Settings):
    if settings.reranker_mode == "disabled":
        return None
    if settings.reranker_mode == "local":
        if not settings.reranker_model_path:
            raise ValueError("local reranker 模式需要 LISTENING_RERANKER_MODEL_PATH")
        return LocalCrossEncoderReranker(
            settings.reranker_model_path, device=settings.reranker_device
        )
    if settings.reranker_mode in {"auto", "xinference"}:
        reranker = XinferenceReranker(
            settings.xinference_base_url,
            settings.xinference_reranker_model,
            settings.xinference_api_key,
            timeout=2.0 if settings.reranker_mode == "auto" else 60.0,
        )
        if settings.reranker_mode == "xinference":
            return reranker
        try:
            return reranker if reranker.is_available() else None
        except RerankerError:
            return None
    raise ValueError("LISTENING_RERANKER_MODE 仅支持 auto、xinference、local 或 disabled")


def build_knowledge(settings: Settings) -> PostgresKnowledgeBase:
    return PostgresKnowledgeBase(
        settings.database_url,
        settings.knowledge_dir,
        OllamaEmbedder(OllamaClient(settings.ollama_base_url), settings.embedding_model),
        embedding_dimensions=settings.embedding_dimensions,
        reranker=build_reranker(settings),
        reranker_required=settings.reranker_mode in {"xinference", "local"},
        candidate_k=settings.rag_candidate_k,
        min_score=settings.rag_min_score,
        vector_weight=settings.rag_vector_weight,
        chunk_size=settings.rag_chunk_size,
        chunk_overlap=settings.rag_chunk_overlap,
    )


def build_generator(settings: Settings):
    if settings.llm_mode == "disabled":
        return None
    if settings.llm_mode == "ollama":
        return OllamaTextGenerator(OllamaClient(settings.ollama_base_url), settings.llm_model)
    if settings.llm_mode == "openai-compatible":
        return OpenAICompatibleLocalLLM(
            settings.llm_base_url, settings.llm_model, settings.llm_api_key
        )
    raise ValueError("LISTENING_LLM_MODE 仅支持 disabled、ollama 或 openai-compatible")


def build_analyzer(settings: Settings):
    generator = build_generator(settings)
    return ManagementAnalyzer(generator) if generator else DisabledAnalyzer()


def build_question_service(settings: Settings) -> RoutedQuestionService:
    return RoutedQuestionService(
        build_knowledge(settings), build_generator(settings), build_repository(settings),
        top_k=settings.rag_top_k,
    )


def build_pipeline(settings: Settings) -> AudioProcessingPipeline:
    settings.prepare_directories()
    repository = build_repository(settings)
    knowledge = build_knowledge(settings)
    analyzer = build_analyzer(settings)
    return AudioProcessingPipeline(
        FunASRTranscriber(settings.asr_model_path, device=settings.asr_device),
        knowledge,
        analyzer,
        repository,
        rag_top_k=settings.rag_top_k,
    )
