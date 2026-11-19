"""Regression tests for the local OpenAI-shaped SSE chat contract."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api_server


class _ChunkingAgent:
    """Fake local agent that emits multiple ordered response chunks."""

    initialization_error: str | None = None

    def __init__(self) -> None:
        self.chunks = ["first ", "second ", "third"]
        self.calls: list[dict[str, Any]] = []
        self.sources = [{"document_name": "guide.md", "relevance": 0.9}]

    async def stream_answer(self, **kwargs: Any) -> AsyncIterator[str]:
        self.calls.append(kwargs)
        for chunk in self.chunks:
            yield chunk

    def get_stream_metadata(self) -> tuple[list[dict[str, Any]], str]:
        return self.sources, "kb"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, _ChunkingAgent]:
    agent = _ChunkingAgent()
    monkeypatch.setattr(api_server, "strands_agent", agent)
    monkeypatch.setattr(api_server, "initialization_error", None)
    return TestClient(api_server.app), agent


def test_streaming_completions_forward_ordered_chunks_and_metadata(
    client: tuple[TestClient, _ChunkingAgent],
) -> None:
    http_client, agent = client
    response = http_client.post(
        "/v1/chat/completions",
        json={
            "model": "rag-agent",
            "stream": True,
            "messages": [{"role": "user", "content": [{"text": "What is HNSW indexing?"}]}],
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert len(agent.calls) == 1

    events = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events[-1] == "[STREAM_END]"

    payloads = [json.loads(event) for event in events[:-1]]
    assert [payload["choices"][0]["delta"]["content"] for payload in payloads] == [
        "first ",
        "second ",
        "third",
        "",
    ]
    assert payloads[-1]["sources"] == agent.sources
    assert payloads[-1]["timing"] == {
        "total_time_ms": 0,
        "response_type": "rag",
        "is_cached": False,
        "_populated": True,
    }
