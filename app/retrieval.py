"""Query planning helpers shared by recordings and interactive analysis."""

from __future__ import annotations

import math
import re
from typing import Sequence

from app.interfaces import KnowledgeBase
from app.models import KnowledgeHit


DOMAIN_TERMS = (
    "采购", "销售", "订单", "客户", "合同", "审批", "流程", "制度", "规定",
    "责任", "负责", "推脱", "甩锅", "延期", "风险", "上报", "交付", "回款",
)


def analysis_queries(text: str, *, max_queries: int = 6) -> list[str]:
    """Select bounded, business-relevant passages instead of embedding a whole shift."""
    passages = [
        item.strip() for item in re.split(r"(?<=[。！？!?；;\n])", text)
        if item.strip()
    ]
    ranked = sorted(
        passages,
        key=lambda item: (sum(term in item for term in DOMAIN_TERMS), min(len(item), 800)),
        reverse=True,
    )
    selected: list[str] = []
    for passage in ranked:
        candidate = passage[:800]
        if candidate not in selected and any(term in candidate for term in DOMAIN_TERMS):
            selected.append(candidate)
        if len(selected) >= max_queries:
            break
    if not selected and text.strip():
        selected.append(text.strip()[:1200])
    return selected


def retrieve_for_analysis(
    knowledge: KnowledgeBase, text: str, *, limit: int = 5,
) -> Sequence[KnowledgeHit]:
    queries = analysis_queries(text)
    if not queries or limit <= 0:
        return []
    per_query = max(2, math.ceil(limit / len(queries)))
    unique: dict[tuple[str, object], KnowledgeHit] = {}
    for query in queries:
        for hit in knowledge.search(query, limit=per_query):
            key = (hit.source, hit.metadata.get("chunk_index", hit.content))
            previous = unique.get(key)
            if previous is None or hit.score > previous.score:
                hit.metadata["analysis_query"] = query
                unique[key] = hit
    return sorted(unique.values(), key=lambda item: item.score, reverse=True)[:limit]
