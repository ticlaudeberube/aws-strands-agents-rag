"""Tests for the LocalOpenSearchAgent facade (Phase 1 of the migration).

The facade is the local-mode agent that delegates answering to the graph's
``shared_route``. These tests verify delegation and
the degraded-mode behavior when the local OpenSearch container is unreachable,
using injected fakes (no live OpenSearch/Ollama).
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

from src.agents.guardrails import ANCHORS, ScopeGate
from src.config.settings import Settings


def _settings() -> Settings:
    s = Settings()
    s.deployment_mode = "local"
    s.local_vector_backend = "opensearch"
    return s


class _FakeRoutingResult:
    def __init__(self) -> None:
        self.answer = "OpenSearch-backed answer"
        self.sources = [{"text": "ctx", "distance": 0.9}]
        self.cache_hit = False
        self.tier_used = "kb"


def _scope_stub() -> ScopeGate:
    """Gate where only anchor descriptions are in scope (deterministic, no model)."""
    return ScopeGate(
        embed=lambda text: [1.0, 0.0] if text in ANCHORS else [0.0, 1.0],
        threshold=0.5,
    )


def _fake_graph(route_calls: list[dict], route_threads: list[int] | None = None) -> dict:
    def shared_route(question: str, **kwargs: Any) -> _FakeRoutingResult:
        kwargs.pop("chunk_callback", None)
        route_calls.append({"question": question, **kwargs})
        if route_threads is not None:
            route_threads.append(threading.get_ident())
        return _FakeRoutingResult()

    return {
        "shared_route": shared_route,
        "backends": {"web_search": None},
        "scope_gate": _scope_stub(),
    }


@pytest.mark.asyncio
async def test_answer_question_delegates_to_shared_route() -> None:
    route_calls: list[dict] = []
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph", return_value=_fake_graph(route_calls)
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        out = await agent.answer_question(question="what is HNSW?", top_k=7)

    assert out == {
        "answer": "OpenSearch-backed answer",
        "sources": [{"text": "ctx", "distance": 0.9}],
    }
    assert agent.initialization_error is None
    assert route_calls == [
        {"question": "what is HNSW?", "top_k": 7, "temperature": None, "max_tokens": None}
    ]


@pytest.mark.asyncio
async def test_stream_answer_yields_answer_and_sets_sources() -> None:
    route_calls: list[dict] = []
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph", return_value=_fake_graph(route_calls)
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        chunks = [c async for c in agent.stream_answer(question="q")]

    assert chunks == ["OpenSearch-backed answer"]
    assert agent._last_stream_sources == [{"text": "ctx", "distance": 0.9}]


@pytest.mark.asyncio
async def test_stream_answer_offloads_route_and_sets_metadata_on_event_loop() -> None:
    route_calls: list[dict] = []
    route_threads: list[int] = []
    event_loop_thread = threading.get_ident()
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph",
            return_value=_fake_graph(route_calls, route_threads),
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        chunks = [c async for c in agent.stream_answer(question="q")]

    assert chunks == ["OpenSearch-backed answer"]
    assert route_threads and route_threads[0] != event_loop_thread
    assert agent._last_stream_tier == "kb"
    assert agent._last_stream_sources == [{"text": "ctx", "distance": 0.9}]


@pytest.mark.asyncio
async def test_stream_answer_no_cache_offloads_route() -> None:
    route_calls: list[dict] = []
    route_threads: list[int] = []
    event_loop_thread = threading.get_ident()
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph",
            return_value=_fake_graph(route_calls, route_threads),
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        chunks = [c async for c in agent.stream_answer_no_cache(question="q")]

    assert chunks == ["OpenSearch-backed answer"]
    assert route_threads and route_threads[0] != event_loop_thread
    assert agent._last_stream_tier == "kb"


@pytest.mark.asyncio
async def test_force_web_stream_offloads_route_after_checks() -> None:
    route_calls: list[dict] = []
    route_threads: list[int] = []
    event_loop_thread = threading.get_ident()
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph",
            return_value=_fake_graph(route_calls, route_threads),
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        agent.web_search = object()
        chunks = [chunk async for chunk in agent.stream_answer_web_search_only(question=ANCHORS[0])]

    assert chunks == ["OpenSearch-backed answer"]
    assert route_threads and route_threads[0] != event_loop_thread
    assert route_calls == [{"question": ANCHORS[0], "force_web_search": True}]
    assert agent._last_stream_tier == "kb"


@pytest.mark.asyncio
async def test_stream_answer_forwards_backend_chunks_in_order() -> None:
    route_calls: list[dict] = []

    def shared_route(question: str, **kwargs: Any) -> _FakeRoutingResult:
        callback = kwargs.pop("chunk_callback")
        route_calls.append({"question": question, **kwargs})
        callback("first ")
        callback("second")
        result = _FakeRoutingResult()
        result.answer = "first second"
        return result

    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph",
            return_value={
                "shared_route": shared_route,
                "backends": {"web_search": None},
                "scope_gate": _scope_stub(),
            },
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        chunks = [chunk async for chunk in agent.stream_answer(question="q")]

    assert chunks == ["first ", "second"]
    assert "".join(chunks) == "first second"
    assert route_calls == [
        {
            "question": "q",
            "top_k": 5,
            "temperature": None,
            "max_tokens": None,
        }
    ]
    assert agent.get_stream_metadata() == ([{"text": "ctx", "distance": 0.9}], "kb")


@pytest.mark.asyncio
async def test_concurrent_streams_keep_request_local_metadata() -> None:
    route_calls: list[dict] = []

    def shared_route(question: str, **kwargs: Any) -> _FakeRoutingResult:
        time.sleep(0.02)
        route_calls.append({"question": question, **kwargs})
        result = _FakeRoutingResult()
        result.answer = f"answer:{question}"
        result.sources = [{"text": f"source:{question}"}]
        result.tier_used = f"tier:{question}"
        return result

    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph",
            return_value={
                "shared_route": shared_route,
                "backends": {"web_search": object()},
                "scope_gate": _scope_stub(),
            },
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())

        async def collect(stream: Any) -> tuple[list[str], tuple[list[dict], str]]:
            chunks = [chunk async for chunk in stream]
            return chunks, agent.get_stream_metadata()

        results = await asyncio.gather(
            collect(agent.stream_answer(question="normal")),
            collect(agent.stream_answer_no_cache(question="bypass")),
            collect(agent.stream_answer_web_search_only(question=ANCHORS[0])),
        )

    assert results == [
        (["answer:normal"], ([{"text": "source:normal"}], "tier:normal")),
        (["answer:bypass"], ([{"text": "source:bypass"}], "tier:bypass")),
        (
            [f"answer:{ANCHORS[0]}"],
            ([{"text": f"source:{ANCHORS[0]}"}], f"tier:{ANCHORS[0]}"),
        ),
    ]
    assert len(route_calls) == 3


@pytest.mark.asyncio
async def test_force_web_rejects_out_of_scope_before_search_or_routing() -> None:
    route_calls: list[dict] = []
    with (
        patch("src.tools.opensearch_client.OpenSearchClient.for_local") as mock_for_local,
        patch(
            "src.agents.strands_graph_agent.create_rag_graph", return_value=_fake_graph(route_calls)
        ),
    ):
        mock_for_local.return_value.ensure_indexes.return_value = None
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())
        chunks = [
            chunk
            async for chunk in agent.stream_answer_web_search_only(
                question="Who is the US president?"
            )
        ]

    assert chunks == [
        "I can help with questions about vector databases, vector search, embeddings, and RAG."
    ]
    assert route_calls == []


def test_degraded_mode_when_opensearch_unavailable() -> None:
    route_calls: list[dict] = []
    with (
        patch(
            "src.tools.opensearch_client.OpenSearchClient.for_local",
            side_effect=RuntimeError("conn refused"),
        ),
        patch(
            "src.agents.strands_graph_agent.create_rag_graph", return_value=_fake_graph(route_calls)
        ),
    ):
        from src.agents.local_opensearch_agent import LocalOpenSearchAgent

        agent = LocalOpenSearchAgent(_settings())

    assert agent.initialization_error is not None
    assert "OpenSearch connection failed" in agent.initialization_error
    assert agent.opensearch_healthy() is False
    assert agent.vector_db is None
