"""Clients for Ollama and other OpenAI-compatible local LLM servers."""

from __future__ import annotations

import json
from typing import Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class LocalLLMError(RuntimeError):
    pass


class OllamaClient:
    """Small dependency-free client for the local Ollama HTTP API."""

    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: float = 300.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, endpoint: str, payload: dict[str, object] | None = None) -> dict[str, object]:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            f"{self.base_url}{endpoint}", data=data,
            method="GET" if data is None else "POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, json.JSONDecodeError) as exc:
            raise LocalLLMError(f"Ollama 请求失败 ({endpoint}): {exc}") from exc

    def models(self) -> list[str]:
        body = self._request("/api/tags")
        models = body.get("models", [])
        return [str(item.get("name")) for item in models if isinstance(item, dict) and item.get("name")]


class OllamaTextGenerator:
    def __init__(self, client: OllamaClient, model: str) -> None:
        self.client = client
        self.model = model

    def generate(self, *, system: str, user: str) -> str:
        body = self.client._request("/api/chat", {
            "model": self.model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.1},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        })
        try:
            return str(body["message"]["content"])  # type: ignore[index]
        except (KeyError, TypeError) as exc:
            raise LocalLLMError("Ollama 返回中缺少 message.content") from exc


class OllamaEmbedder:
    def __init__(self, client: OllamaClient, model: str) -> None:
        self.client = client
        self.model = model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        body = self.client._request("/api/embed", {
            "model": self.model,
            "input": list(texts),
            "truncate": True,
        })
        embeddings = body.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise LocalLLMError("Ollama embedding 返回数量不正确")
        return [[float(value) for value in vector] for vector in embeddings]


class OpenAICompatibleLocalLLM:
    def __init__(self, base_url: str, model: str, api_key: str = "local", timeout: float = 180.0) -> None:
        if not model:
            raise ValueError("启用本地大模型时必须设置 LISTENING_LLM_MODEL")
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def generate(self, *, system: str, user: str) -> str:
        payload = json.dumps({
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            return str(body["choices"][0]["message"]["content"])
        except (HTTPError, URLError, KeyError, IndexError, json.JSONDecodeError) as exc:
            raise LocalLLMError(f"本地大模型请求失败: {exc}") from exc
