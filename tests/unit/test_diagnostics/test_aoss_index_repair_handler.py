"""Fake-client tests for the approval-gated AOSS index repair Lambda."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import src.diagnostics.aoss_index_repair_handler as repair


class SecretError(RuntimeError):
    status_code = 403
    error = {"status": 403, "reason": "backup-token and private answer text"}


class FakeIndices:
    def __init__(
        self,
        existing: set[str],
        mappings: dict[str, dict[str, Any]],
        counts: dict[str, list[int]],
    ) -> None:
        self.existing = set(existing)
        self.mappings = mappings
        self.counts = counts
        self.mapping_calls: list[str] = []
        self.count_calls: list[dict[str, Any]] = []
        self.operations: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.created: list[str] = []

    def exists(self, *, index: str) -> bool:
        self.operations.append(("exists", index))
        return index in self.existing

    def get_mapping(self, *, index: str) -> dict[str, Any]:
        self.operations.append(("mapping", index))
        self.mapping_calls.append(index)
        mapping = self.mappings[index]
        return {index: {"mappings": {"properties": mapping}}}

    def count(self, **kwargs: Any) -> dict[str, int]:  # pragma: no cover - not used here
        raise AssertionError("count belongs to FakeDataClient")

    def delete(self, *, index: str) -> None:
        self.operations.append(("delete", index))
        self.deleted.append(index)
        self.existing.discard(index)

    def create(self, *, index: str, body: dict[str, Any]) -> None:  # noqa: ARG002
        self.operations.append(("create", index))
        self.created.append(index)
        self.existing.add(index)


class FakeDataClient:
    def __init__(self, indices: FakeIndices) -> None:
        self.indices = indices

    def count(self, **kwargs: Any) -> dict[str, int]:
        index = kwargs["index"]
        self.indices.operations.append(("count", index))
        self.indices.count_calls.append(kwargs)
        values = self.indices.counts[index]
        return {"count": values.pop(0)}


class FakeOpenSearch:
    def __init__(
        self,
        existing: set[str] | None = None,
        *,
        kb_mapping: dict[str, Any] | None = None,
        cache_mapping: dict[str, Any] | None = None,
        kb_counts: list[int] | None = None,
        cache_counts: list[int] | None = None,
    ) -> None:
        self.endpoint = "https://private-collection.us-east-1.aoss.amazonaws.com"
        self.kb_index = "rag-kb"
        self.cache_index = "rag-cache"
        self.vector_dim = 768
        self.ensure_calls = 0
        self.indices = FakeIndices(
            existing or set(),
            {"rag-kb": kb_mapping or {}, "rag-cache": cache_mapping or {}},
            {"rag-kb": list(kb_counts or []), "rag-cache": list(cache_counts or [])},
        )
        self.client = FakeDataClient(self.indices)

    def ensure_indexes(self) -> None:
        self.ensure_calls += 1
        self.indices.operations.append(("ensure", "indexes"))
        for index in ("rag-kb", "rag-cache"):
            if not self.indices.exists(index=index):
                self.indices.create(index=index, body={})


def _settings() -> Any:
    return SimpleNamespace(
        deployment_mode="serverless",
        opensearch_kb_index="rag-kb",
        opensearch_cache_index="rag-cache",
    )


def _valid_mapping() -> dict[str, Any]:
    return {
        "vector": {"type": "knn_vector", "dimension": 768},
        "text": {"type": "text"},
    }


def _invalid_mapping() -> dict[str, Any]:
    return {
        "vector": {"type": "knn_vector", "dimension": 1536},
        "text": {"type": "text"},
        "answer": {"type": "text"},
    }


def _approved_event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "action": "repair",
        "stage": "dev",
        "approve": "REBUILD_AOSS_INDEXES:dev",
        "analytics_backup_reference": "arn:aws:dynamodb:us-east-1:123:export/x",
        "analytics_backup_confirmed": True,
    }
    event.update(overrides)
    return event


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in ([key] + _strings(item))]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [value] if isinstance(value, str) else []


def _patch_client(monkeypatch: pytest.MonkeyPatch, client: FakeOpenSearch) -> None:
    monkeypatch.setenv("AOSS_REPAIR_STAGE", "dev")
    monkeypatch.setattr(repair, "get_settings", _settings)
    monkeypatch.setattr(repair, "OpenSearchClient", lambda **kwargs: client)


def test_unknown_action_rejects_before_settings_or_client(monkeypatch):
    monkeypatch.setattr(repair, "get_settings", lambda: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(
        repair,
        "OpenSearchClient",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError()),
    )

    assert repair.lambda_handler({"action": "bootstrap"}) == {
        "status": "error",
        "error_type": "unsupported_action",
    }


def test_inspect_is_read_only_and_returns_no_document_content(monkeypatch):
    client = FakeOpenSearch(
        {"rag-kb", "rag-cache"},
        kb_mapping={**_valid_mapping(), "private_answer": {"type": "text"}},
        cache_mapping=_valid_mapping(),
        kb_counts=[7],
        cache_counts=[3],
    )
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler({"action": "inspect"})

    assert result["status"] == "ok"
    assert result["indexes"]["kb"]["document_count"] == 7
    assert result["indexes"]["cache"]["document_count"] == 3
    assert client.indices.deleted == []
    assert client.indices.created == []
    assert client.ensure_calls == 0
    assert all("_source" not in call["body"] for call in client.indices.count_calls)
    assert "private_answer" not in _strings(result)
    assert not {"answer", "sources", "vector-values", "backup-token"}.intersection(_strings(result))


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [
        ("stage", "prod", "invalid_stage"),
        ("approve", "REBUILD_AOSS_INDEXES:prod", "invalid_approval_token"),
        ("analytics_backup_reference", "", "missing_backup_attestation"),
        ("analytics_backup_confirmed", False, "missing_backup_attestation"),
    ],
)
def test_repair_refuses_invalid_approval_gates(monkeypatch, field, value, error_type):
    client = FakeOpenSearch()
    monkeypatch.setenv("AOSS_REPAIR_STAGE", "dev")
    monkeypatch.setattr(
        repair, "OpenSearchClient", lambda **kwargs: (_ for _ in ()).throw(AssertionError())
    )
    event = _approved_event(**{field: value})

    assert repair.lambda_handler(event) == {"status": "error", "error_type": error_type}
    assert client.ensure_calls == 0


def test_repair_requires_configured_dev_stage(monkeypatch):
    monkeypatch.setenv("AOSS_REPAIR_STAGE", "prod")
    monkeypatch.setattr(
        repair, "OpenSearchClient", lambda **kwargs: (_ for _ in ()).throw(AssertionError())
    )

    assert repair.lambda_handler(_approved_event()) == {
        "status": "error",
        "error_type": "invalid_configured_stage",
    }


@pytest.mark.parametrize(
    ("client_kwargs", "error_type"),
    [
        (
            {
                "existing": {"rag-kb", "rag-cache"},
                "kb_mapping": _valid_mapping(),
                "cache_mapping": _valid_mapping(),
                "kb_counts": [0],
                "cache_counts": [0],
            },
            "valid_mapping",
        ),
        (
            {
                "existing": {"rag-kb", "rag-cache"},
                "kb_mapping": _invalid_mapping(),
                "cache_mapping": _valid_mapping(),
                "kb_counts": [2],
                "cache_counts": [0],
            },
            "non_zero_count",
        ),
        (
            {
                "existing": {"rag-cache"},
                "cache_mapping": _valid_mapping(),
                "cache_counts": [0],
            },
            "missing_target",
        ),
    ],
)
def test_repair_refuses_unsafe_preconditions(monkeypatch, client_kwargs, error_type):
    client = FakeOpenSearch(**client_kwargs)
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler(_approved_event())

    assert result["status"] == "error"
    assert result["error_type"] == error_type
    assert client.indices.deleted == []
    assert client.ensure_calls == 0


def test_repair_refuses_any_failed_preflight_without_leaking_error_text(monkeypatch):
    client = FakeOpenSearch(
        {"rag-kb", "rag-cache"},
        kb_mapping=_invalid_mapping(),
        cache_mapping=_valid_mapping(),
        kb_counts=[0],
        cache_counts=[0],
    )

    def denied_mapping(*, index: str) -> dict[str, Any]:  # noqa: ARG001
        raise SecretError("backup-token and private document text")

    client.indices.get_mapping = denied_mapping  # type: ignore[method-assign]
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler(_approved_event())

    assert result["status"] == "error"
    assert result["error_type"] == "preflight_failed"
    assert result["indexes"]["kb"]["error_type"] == "SecretError"
    assert result["indexes"]["kb"]["http_status"] == 403
    assert "backup-token" not in _strings(result)
    assert "private document text" not in _strings(result)
    assert client.indices.deleted == []


def test_repair_rereads_then_deletes_only_invalid_empty_kb_and_creates_missing_cache(monkeypatch):
    client = FakeOpenSearch(
        {"rag-kb"},
        kb_mapping=_invalid_mapping(),
        kb_counts=[0, 0],
    )
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler(_approved_event())

    assert result["status"] == "ok"
    assert client.indices.deleted == ["rag-kb"]
    assert client.ensure_calls == 1
    assert client.indices.created == ["rag-kb", "rag-cache"]
    assert client.indices.deleted == ["rag-kb"]
    assert client.indices.operations.index(("delete", "rag-kb")) < client.indices.operations.index(
        ("ensure", "indexes")
    )
    assert client.indices.mapping_calls == ["rag-kb", "rag-kb"]
    assert client.indices.count_calls[0]["index"] == "rag-kb"
    assert client.indices.count_calls[1]["index"] == "rag-kb"


def test_repair_never_deletes_existing_cache(monkeypatch):
    client = FakeOpenSearch(
        {"rag-kb", "rag-cache"},
        kb_mapping=_invalid_mapping(),
        cache_mapping=_valid_mapping(),
        kb_counts=[0, 0],
        cache_counts=[4],
    )
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler(_approved_event())

    assert result["status"] == "ok"
    assert client.indices.deleted == ["rag-kb"]
    assert "rag-cache" not in client.indices.created
    assert client.ensure_calls == 1


def test_repair_sanitizes_mutation_failures(monkeypatch):
    client = FakeOpenSearch(
        {"rag-kb"},
        kb_mapping=_invalid_mapping(),
        kb_counts=[0, 0],
    )

    def denied_delete(*, index: str) -> None:  # noqa: ARG001
        raise SecretError("backup-token and private answer text")

    client.indices.delete = denied_delete  # type: ignore[method-assign]
    _patch_client(monkeypatch, client)

    result = repair.lambda_handler(_approved_event())

    assert result["status"] == "error"
    assert result["error_type"] == "SecretError"
    assert result["http_status"] == 403
    assert "backup-token" not in _strings(result)
    assert "private answer text" not in _strings(result)
