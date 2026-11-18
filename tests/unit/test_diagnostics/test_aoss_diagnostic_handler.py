"""Fake-client tests for the private AOSS diagnostic Lambda."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import src.diagnostics.aoss_diagnostic_handler as diagnostic


class SecretError(RuntimeError):
    status_code = 403
    error = {"status": 403, "reason": "secret-token must never be returned"}


class FakeIndices:
    def __init__(self, existing: set[str], mapping: dict[str, Any] | None = None):
        self.existing = existing
        self.mapping = mapping or {}
        self.mapping_calls: list[str] = []
        self.create_calls = 0
        self.delete_calls = 0
        self.put_mapping_calls = 0

    def exists(self, *, index: str) -> bool:
        return index in self.existing

    def get_mapping(self, *, index: str) -> dict[str, Any]:
        self.mapping_calls.append(index)
        return {index: {"mappings": {"properties": self.mapping}}}

    def create(self, **kwargs: Any) -> None:  # noqa: ARG002
        self.create_calls += 1
        raise AssertionError("diagnostics must not create indexes")

    def delete(self, **kwargs: Any) -> None:  # noqa: ARG002
        self.delete_calls += 1
        raise AssertionError("diagnostics must not delete indexes")

    def put_mapping(self, **kwargs: Any) -> None:  # noqa: ARG002
        self.put_mapping_calls += 1
        raise AssertionError("diagnostics must not update mappings")


class FakeDataClient:
    def __init__(self, existing: set[str] | None = None):
        self.indices = FakeIndices(
            existing or set(),
            {
                "vector": {"type": "knn_vector", "dimension": 768},
                "text": {"type": "text"},
                "private_answer_field": {"type": "text"},
            },
        )
        self.count_calls: list[dict[str, Any]] = []

    def count(self, **kwargs: Any) -> dict[str, int]:
        self.count_calls.append(kwargs)
        return {"count": 7}


class FakeOpenSearch:
    def __init__(self, existing: set[str] | None = None):
        self.endpoint = "https://private-collection.us-east-1.aoss.amazonaws.com"
        self.kb_index = "rag-kb"
        self.cache_index = "rag-cache"
        self.client = FakeDataClient(existing)


def _settings(mode: str = "serverless") -> Any:
    return SimpleNamespace(deployment_mode=mode)


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in ([key] + _strings(item))]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [value] if isinstance(value, str) else []


def test_unknown_action_rejects_before_constructing_client(monkeypatch):
    monkeypatch.setattr(diagnostic, "get_settings", lambda: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(
        diagnostic,
        "OpenSearchClient",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError()),
    )

    assert diagnostic.lambda_handler({"action": "bootstrap"}) == {
        "status": "error",
        "error_type": "unsupported_action",
    }


def test_local_mode_does_not_construct_or_contact_aoss(monkeypatch):
    monkeypatch.setattr(diagnostic, "get_settings", lambda: _settings("local"))
    monkeypatch.setattr(
        diagnostic,
        "OpenSearchClient",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError()),
    )

    assert diagnostic.lambda_handler({"action": "inspect"}) == {
        "status": "error",
        "error_type": "invalid_mode",
    }


def test_inspect_reports_sanitized_metadata_without_sources(monkeypatch):
    client = FakeOpenSearch(existing={"rag-kb", "rag-cache"})
    monkeypatch.setattr(diagnostic, "get_settings", lambda: _settings())
    monkeypatch.setattr(diagnostic, "OpenSearchClient", lambda **kwargs: client)
    monkeypatch.setattr(
        diagnostic,
        "_network_checks",
        lambda endpoint: {"dns_reachable": True, "tcp_reachable": True},
    )

    result = diagnostic.lambda_handler({"action": "inspect"})

    assert result["status"] == "ok"
    assert result["endpoint_host"] == "private-collection.us-east-1.aoss.amazonaws.com"
    assert result["endpoint_tls"] is True
    assert result["indexes"]["kb"]["exists"] is True
    assert result["indexes"]["kb"]["mapping"]["vector_dimension"] == 768
    assert result["indexes"]["kb"]["document_count"] == 7
    assert client.client.count_calls
    assert "_source" not in client.client.count_calls[0]["body"]
    assert client.client.indices.create_calls == 0
    assert client.client.indices.delete_calls == 0
    assert client.client.indices.put_mapping_calls == 0
    assert "private_answer_field" not in _strings(result)
    assert not {"_source", "question", "answer", "tokens", "cookies", "credentials"}.intersection(
        _strings(result)
    )


def test_inspect_reports_missing_indexes_without_count_or_mapping(monkeypatch):
    client = FakeOpenSearch(existing=set())
    monkeypatch.setattr(diagnostic, "get_settings", lambda: _settings())
    monkeypatch.setattr(diagnostic, "OpenSearchClient", lambda **kwargs: client)
    monkeypatch.setattr(
        diagnostic,
        "_network_checks",
        lambda endpoint: {"dns_reachable": False, "tcp_reachable": False},
    )

    result = diagnostic.lambda_handler({"action": "inspect"})

    for item in result["indexes"].values():
        assert item["exists"] is False
        assert item["exists_http_status"] == 404
        assert item["mapping"] is None
        assert item["document_count"] is None
    assert client.client.indices.mapping_calls == []
    assert client.client.count_calls == []


def test_http_failures_return_only_error_type_and_status(monkeypatch):
    client = FakeOpenSearch(existing={"rag-kb", "rag-cache"})

    def denied_exists(*, index: str) -> bool:  # noqa: ARG001
        raise SecretError("secret-token and private document text")

    client.client.indices.exists = denied_exists
    monkeypatch.setattr(diagnostic, "get_settings", lambda: _settings())
    monkeypatch.setattr(diagnostic, "OpenSearchClient", lambda **kwargs: client)
    monkeypatch.setattr(diagnostic, "_network_checks", lambda endpoint: {})

    result = diagnostic.lambda_handler({"action": "inspect"})
    kb = result["indexes"]["kb"]

    assert kb["error_type"] == "SecretError"
    assert kb["http_status"] == 403
    assert "secret-token" not in _strings(result)
    assert "private document text" not in _strings(result)


def test_settings_failure_returns_sanitized_error(monkeypatch):
    monkeypatch.setattr(
        diagnostic,
        "get_settings",
        lambda: (_ for _ in ()).throw(SecretError("secret-token and private document text")),
    )

    result = diagnostic.lambda_handler({"action": "inspect"})

    assert result["status"] == "error"
    assert result["error_type"] == "SecretError"
    assert result["http_status"] == 403
    assert "secret-token" not in _strings(result)
    assert "private document text" not in _strings(result)


def test_client_construction_failure_returns_sanitized_error(monkeypatch):
    monkeypatch.setattr(diagnostic, "get_settings", lambda: _settings())
    monkeypatch.setattr(
        diagnostic,
        "OpenSearchClient",
        lambda **kwargs: (_ for _ in ()).throw(SecretError("credentials=top-secret")),
    )

    result = diagnostic.lambda_handler({"action": "inspect"})

    assert result["status"] == "error"
    assert result["error_type"] == "SecretError"
    assert result["http_status"] == 403
    assert "credentials=top-secret" not in _strings(result)
