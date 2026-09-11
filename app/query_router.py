"""Route questions to operational data, enterprise RAG, or the general model."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import json
import re
from typing import Any

from app.interfaces import KnowledgeBase, TextGenerator
from app.models import KnowledgeHit


class QueryIntent(str, Enum):
    BUSINESS_DATA = "business_data"
    ENTERPRISE_KNOWLEDGE = "enterprise_knowledge"
    GENERAL = "general"


@dataclass(frozen=True)
class QueryRoute:
    intent: QueryIntent
    reason: str


@dataclass
class QueryAnswer:
    intent: str
    answer: str
    grounded: bool
    route_reason: str
    sources: list[KnowledgeHit] = field(default_factory=list)
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["sources"] = [asdict(item) for item in self.sources]
        return result


class QueryRouter:
    DATA_NOUNS = ("任务", "录音", "班次", "员工", "设备", "复核", "报告")
    DATA_OPERATORS = ("多少", "几个", "哪些", "查询", "查看", "最近", "状态", "是否完成", "有没有")
    ENTERPRISE_TERMS = (
        "公司", "内部", "制度", "规定", "流程", "审批", "采购", "销售", "订单",
        "合同", "客户", "上报", "责任", "推脱", "甩锅", "交付", "回款", "员工",
    )

    def route(self, query: str) -> QueryRoute:
        normalized = query.strip().lower()
        if any(noun in normalized for noun in self.DATA_NOUNS) and any(
            operator in normalized for operator in self.DATA_OPERATORS
        ):
            return QueryRoute(QueryIntent.BUSINESS_DATA, "包含业务实体和数据查询条件")
        if any(term in normalized for term in self.ENTERPRISE_TERMS):
            return QueryRoute(QueryIntent.ENTERPRISE_KNOWLEDGE, "涉及企业制度、流程或业务术语")
        return QueryRoute(QueryIntent.GENERAL, "未检测到企业数据或内部知识意图")


class RoutedQuestionService:
    def __init__(
        self, knowledge: KnowledgeBase, generator: TextGenerator | None,
        repository: object, *, top_k: int = 5,
    ) -> None:
        self.knowledge = knowledge
        self.generator = generator
        self.repository = repository
        self.top_k = top_k
        self.router = QueryRouter()

    def ask(self, query: str) -> QueryAnswer:
        route = self.router.route(query)
        if route.intent == QueryIntent.BUSINESS_DATA:
            return self._answer_business(query, route)
        if route.intent == QueryIntent.ENTERPRISE_KNOWLEDGE:
            return self._answer_enterprise(query, route)
        return self._answer_general(query, route)

    def _answer_business(self, query: str, route: QueryRoute) -> QueryAnswer:
        records = self._business_records(query)
        if not records:
            return QueryAnswer(
                route.intent.value, "当前业务数据库中没有找到可用于回答的记录。",
                True, route.reason, warning="没有使用通用模型猜测业务数据。",
            )
        answer = self._generate(
            "你是业务数据问答助手。只能根据给出的结构化记录回答；不得补造记录或扩大统计范围。"
            "回答中必须说明数据范围最多为最近 100 条。输出 JSON：{\"answer\":\"...\"}。",
            f"问题：{query}\n\n结构化记录：\n{json.dumps(records, ensure_ascii=False, default=str)}",
        )
        return QueryAnswer(route.intent.value, answer, True, route.reason)

    def _answer_enterprise(self, query: str, route: QueryRoute) -> QueryAnswer:
        hits = list(self.knowledge.search(query, limit=self.top_k))
        if not hits:
            return QueryAnswer(
                route.intent.value,
                "现有企业知识库没有找到足够依据，无法判断。请补充对应制度、流程或业务资料。",
                False, route.reason, warning="企业知识不足时不会回退到通用模型编造内部规定。",
            )
        context = "\n\n".join(
            f"[{index}] 来源：{hit.source}\n{hit.content}"
            for index, hit in enumerate(hits, 1)
        )
        answer = self._generate(
            "你是企业知识问答助手。只能根据提供的资料作答，每项结论用 [序号] 标注来源；"
            "资料不足时明确说不知道。输出 JSON：{\"answer\":\"...\"}。",
            f"问题：{query}\n\n企业资料：\n{context}",
        )
        return QueryAnswer(route.intent.value, answer, True, route.reason, hits)

    def _answer_general(self, query: str, route: QueryRoute) -> QueryAnswer:
        answer = self._generate(
            "你是通用问答助手。回答通用知识，不得声称了解用户公司的内部制度。"
            "输出 JSON：{\"answer\":\"...\"}。",
            query,
        )
        return QueryAnswer(
            route.intent.value, answer, False, route.reason,
            warning="此回答未使用企业知识库，不代表公司内部规定。",
        )

    def _business_records(self, query: str) -> list[dict[str, object]]:
        if "设备" in query:
            records = self.repository.list_devices(100)
            allowed = ("id", "employee_id", "name", "adapter", "enabled", "last_seen_at", "session_count")
        elif "复核" in query:
            records = self.repository.list_reviews(limit=100)
            allowed = ("id", "session_id", "finding_type", "status", "reviewer", "created_at", "updated_at")
        else:
            records = self.repository.list_sessions(100)
            allowed = (
                "id", "employee_id", "device_id", "work_date", "state", "expected_chunks",
                "completed_chunks", "failed_chunks", "created_at", "updated_at",
            )
        identifiers = set(re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]{2,79}", query))
        sanitized = [{key: item.get(key) for key in allowed} for item in records]
        if identifiers:
            matched = [
                item for item in sanitized
                if any(identifier.lower() in str(item).lower() for identifier in identifiers)
            ]
            return matched
        return sanitized

    def _generate(self, system: str, user: str) -> str:
        if self.generator is None:
            return "本地大模型当前未启用，已完成路由但无法生成回答。"
        raw = self.generator.generate(system=system, user=user).strip()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
                return parsed["answer"].strip()
        except json.JSONDecodeError:
            pass
        return raw
