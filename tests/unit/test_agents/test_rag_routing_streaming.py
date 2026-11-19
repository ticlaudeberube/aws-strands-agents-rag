"""Regression tests for local incremental generation callbacks."""

from __future__ import annotations

from typing import Any

from src.agents.rag_routing import route_rag_query


class _StreamingLLM:
    def __init__(self) -> None:
        self.stream_calls = 0
        self.generate_calls = 0

    def embed_text(self, _text: str) -> list[float]:
        return [0.0] * 8

    def generate_stream(self, prompt: str, **_kwargs: Any):  # noqa: ANN201, ARG002
        self.stream_calls += 1
        yield "Milvus supports "
        yield "HNSW indexing."

    def generate(self, _prompt: str, **_kwargs: Any) -> str:
        self.generate_calls += 1
        return "unexpected synchronous answer"


class _VectorStore:
    def knn_search(
        self,
        _index: str,
        _vector: list[float],
        _k: int,
        filters: dict | None = None,
        query_text: str | None = None,
    ) -> list[dict]:
        return [
            {
                "id": "milvus",
                "text": "Milvus supports HNSW indexing for vector search.",
                "distance": 0.9,
            }
        ]


def test_route_forwards_ordered_stream_chunks_and_accumulates_answer() -> None:
    llm = _StreamingLLM()
    chunks: list[str] = []

    result = route_rag_query(
        "how does Milvus use HNSW indexing?",
        llm=llm,
        vector_store=_VectorStore(),
        cache=None,
        semantic_cache=None,
        web_search=None,
        kb_index="rag-kb",
        chunk_callback=chunks.append,
    )

    assert chunks == ["Milvus supports ", "HNSW indexing."]
    assert result.answer == "".join(chunks)
    assert llm.stream_calls == 1
    assert llm.generate_calls == 0


def test_route_without_callback_keeps_synchronous_generation_fallback() -> None:
    llm = _StreamingLLM()

    result = route_rag_query(
        "how does Milvus use HNSW indexing?",
        llm=llm,
        vector_store=_VectorStore(),
        cache=None,
        semantic_cache=None,
        web_search=None,
        kb_index="rag-kb",
        grounding_retry_enabled=False,
    )

    assert result.answer.startswith("unexpected synchronous answer")
    assert llm.stream_calls == 0
    assert llm.generate_calls == 1
