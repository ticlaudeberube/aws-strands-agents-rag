"""Unit tests for generated-ID Classic OpenSearch Serverless writes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.tools.opensearch_client import OpenSearchClient, logical_cache_key


class _FakeClient:
    def __init__(self) -> None:
        self.index_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []

    def index(self, **kwargs: Any) -> None:
        self.index_calls.append(kwargs)

    def search(self, **kwargs: Any) -> dict[str, Any]:
        self.search_calls.append(kwargs)
        return {"hits": {"hits": [{"_id": "generated-1"}]}}


class _ConcurrentCreateError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class _IndexFakeIndices:
    def __init__(self, existing: set[str] | None = None, concurrent_status: int | None = None):
        self.existing = set(existing or set())
        self.concurrent_status = concurrent_status
        self.exists_calls: list[str] = []
        self.create_calls: list[dict[str, Any]] = []
        self.delete_calls = 0

    def exists(self, *, index: str) -> bool:
        self.exists_calls.append(index)
        return index in self.existing

    def create(self, *, index: str, body: dict[str, Any]) -> None:
        self.create_calls.append({"index": index, "body": body})
        self.existing.add(index)
        if self.concurrent_status is not None:
            status = self.concurrent_status
            self.concurrent_status = None
            raise _ConcurrentCreateError(status)

    def delete(self, **kwargs: Any) -> None:  # noqa: ARG002
        self.delete_calls += 1
        raise AssertionError("ensure_indexes must not delete indexes")


class _IndexFakeClient:
    def __init__(self, existing: set[str] | None = None, concurrent_status: int | None = None):
        self.indices = _IndexFakeIndices(existing, concurrent_status)


def _settings(mode: str) -> Any:
    return SimpleNamespace(
        deployment_mode=mode,
        opensearch_endpoint="https://example.aoss.amazonaws.com",
        opensearch_kb_index="rag-kb",
        opensearch_cache_index="rag-cache",
        bedrock_pca_target_dim=768,
    )


def test_serverless_index_omits_caller_id_and_true_refresh_and_stores_chunk_key() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.index_document("rag-kb", "caller-id", [0.1], "text", {"chunk_key": "key-1"})

    request = fake.index_calls[0]
    assert "id" not in request
    assert "refresh" not in request
    assert request["body"]["chunk_key"] == "key-1"


def test_local_index_preserves_explicit_id() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("local"), client=fake)

    client.index_document("rag-kb", "caller-id", [0.1], "text", {})

    request = fake.index_calls[0]
    assert request["id"] == "caller-id"
    assert request["refresh"] is True


def test_find_by_chunk_key_uses_exact_lookup() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    assert client.find_by_chunk_key("rag-kb", "key-1") is not None
    query = fake.search_calls[0]["body"]["query"]
    assert query["bool"]["minimum_should_match"] == 1
    assert {"term": {"chunk_key": "key-1"}} in query["bool"]["should"]


def test_cache_index_mapping_contains_logical_key() -> None:
    client = OpenSearchClient(settings=_settings("serverless"), client=_FakeClient())

    body = client._knn_index_body(extra_properties={"cache_key": {"type": "keyword"}})

    assert body["mappings"]["properties"]["cache_key"] == {"type": "keyword"}


def test_store_semantic_cache_uses_stable_key_and_idless_write() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.store_semantic_cache("  What is vector   search? ", [0.1], "answer", [])

    request = fake.index_calls[0]
    assert "id" not in request
    assert "refresh" not in request
    assert request["body"]["cache_key"] == logical_cache_key("  What is vector   search? ")
    assert request["body"]["question"].startswith("  ")


def test_local_store_semantic_cache_retains_immediate_refresh() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("local"), client=fake)

    client.store_semantic_cache("question", [0.1], "answer", [])

    assert fake.index_calls[0]["refresh"] is True


def test_find_cached_question_uses_key_and_exact_question_without_source() -> None:
    fake = _FakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.find_cached_question("What is vector search?")

    request = fake.search_calls[0]
    assert request["body"]["_source"] is False
    should = request["body"]["query"]["bool"]["should"]
    assert {"term": {"cache_key": logical_cache_key("What is vector search?")}} in should
    assert {"term": {"question.keyword": "What is vector search?"}} in should


def test_find_cached_question_falls_back_to_legacy_text_mapping() -> None:
    class _LegacyFakeClient:
        def __init__(self) -> None:
            self.search_calls: list[dict[str, Any]] = []

        def search(self, **kwargs: Any) -> dict[str, Any]:
            self.search_calls.append(kwargs)
            if len(self.search_calls) == 1:
                return {"hits": {"hits": []}}
            return {
                "hits": {
                    "hits": [
                        {
                            "_id": "legacy-1",
                            "_source": {"question": "  What is vector   search? "},
                        }
                    ]
                }
            }

    fake = _LegacyFakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)
    assert client.find_cached_question("What is vector search?") is not None
    assert fake.search_calls[1]["body"]["_source"] == ["question"]
    assert "answer" not in fake.search_calls[1]["body"]["_source"]
    assert "sources" not in fake.search_calls[1]["body"]["_source"]


def test_list_cached_questions_queries_only_metadata_and_deduplicates() -> None:
    class _CacheFakeClient:
        def __init__(self) -> None:
            self.search_calls: list[dict[str, Any]] = []

        def search(self, **kwargs: Any) -> dict[str, Any]:
            self.search_calls.append(kwargs)
            return {
                "hits": {
                    "hits": [
                        {
                            "_id": "cache-1",
                            "_source": {
                                "question": "What is vector search?",
                                "created_at": "2025-01-02T00:00:00Z",
                                "answer": "private answer",
                                "sources": [{"url": "private-source"}],
                            },
                        },
                        {
                            "_id": "cache-2",
                            "_source": {
                                "question": "What is vector search?",
                                "created_at": "2025-01-01T00:00:00Z",
                            },
                        },
                    ]
                }
            }

    fake = _CacheFakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    questions = client.list_cached_questions(limit=500)

    assert questions == [{"id": "cache-1", "question": "What is vector search?"}]
    request = fake.search_calls[0]
    assert request["index"] == "rag-cache"
    assert request["body"]["size"] == 100
    assert request["body"]["_source"] == ["question", "created_at"]
    assert "answer" not in request["body"]["_source"]
    assert "sources" not in request["body"]["_source"]


def test_ensure_indexes_creates_both_missing_indexes():
    fake = _IndexFakeClient()
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.ensure_indexes()

    assert [call["index"] for call in fake.indices.create_calls] == ["rag-kb", "rag-cache"]
    assert fake.indices.delete_calls == 0


def test_ensure_indexes_accepts_existing_indexes_without_mutation():
    fake = _IndexFakeClient(existing={"rag-kb", "rag-cache"})
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.ensure_indexes()

    assert fake.indices.create_calls == []
    assert fake.indices.delete_calls == 0


@pytest.mark.parametrize("status", [400, 409])
def test_ensure_indexes_recovers_from_concurrent_creator(status: int):
    fake = _IndexFakeClient(concurrent_status=status)
    client = OpenSearchClient(settings=_settings("serverless"), client=fake)

    client.ensure_indexes()

    assert [call["index"] for call in fake.indices.create_calls] == ["rag-kb", "rag-cache"]
    assert fake.indices.delete_calls == 0
