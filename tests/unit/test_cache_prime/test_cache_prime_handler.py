"""Unit tests for the fixed, approval-gated cache-prime Lambda contract."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from src.cache_prime import cache_prime_handler as handler
from src.config.settings import Settings
from src.tools.bedrock_client import BedrockClient

ENDPOINT = "https://abc123.us-east-1.aoss.amazonaws.com"
_SECRET_TEXT = "question-secret answer-secret source-secret token-secret cookie-secret"


def _settings(**updates: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "deployment_mode": "serverless",
        "stage": "dev",
        "aws_region": "us-east-1",
        "opensearch_endpoint": ENDPOINT,
        "opensearch_cache_index": "rag-cache",
        "bedrock_embedding_model_id": "amazon.titan-embed-text-v1",
        "bedrock_embedding_dim": 1536,
        "bedrock_pca_target_dim": 768,
        "bedrock_inference_model_id": "amazon.nova-lite-v1:0",
        "bedrock_model_override": "",
        "bedrock_pca_matrix_uri": None,
    }
    values.update(updates)
    return SimpleNamespace(**values)


def _row(question: str = "What is vector search?") -> dict[str, Any]:
    return {
        "question": question,
        "answer": _SECRET_TEXT,
        "sources": [{"source": _SECRET_TEXT}],
    }


def _event(action: str = "dry_run", **updates: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "action": action,
        "stage": "dev",
        "source": "responses_with_sources",
        "limit": 2,
    }
    if action == "prime":
        event.update(
            {
                "approval": "PRIME_CACHE:dev",
                "preflight_attestation": handler.PREFLIGHT_ATTESTATION,
            }
        )
    event.update(updates)
    return event


class _FakeIndices:
    def __init__(
        self,
        exists: bool = True,
        dimension: int = 768,
        vector_type: str = "knn_vector",
    ) -> None:
        self.exists_value = exists
        self.dimension = dimension
        self.vector_type = vector_type
        self.create_calls = 0

    def exists(self, *, index: str) -> bool:
        assert index == "rag-cache"
        return self.exists_value

    def get_mapping(self, *, index: str) -> dict[str, Any]:
        assert index == "rag-cache"
        return {
            index: {
                "mappings": {
                    "properties": {
                        "vector": {"type": self.vector_type, "dimension": self.dimension},
                        "question": {"type": "text"},
                    }
                }
            }
        }

    def create(self, *, index: str, body: dict[str, Any]) -> None:
        assert index == "rag-cache"
        assert body
        self.create_calls += 1
        self.exists_value = True


class _FakeRawOpenSearch:
    def __init__(
        self,
        exists: bool = True,
        dimension: int = 768,
        vector_type: str = "knn_vector",
    ) -> None:
        self.indices = _FakeIndices(exists, dimension, vector_type)
        self.count_calls = 0

    def count(self, *, index: str, body: dict[str, Any]) -> dict[str, int]:
        assert index == "rag-cache"
        assert body == {"query": {"match_all": {}}}
        self.count_calls += 1
        return {"count": 3}


class _FakeOpenSearch:
    def __init__(
        self,
        existing: bool = False,
        dimension: int = 768,
        vector_type: str = "knn_vector",
    ) -> None:
        self.cache_index = "rag-cache"
        self.vector_dim = 768
        self.client = _FakeRawOpenSearch(exists=True, dimension=dimension, vector_type=vector_type)
        self.existing = existing
        self.ensure_calls = 0
        self.find_calls: list[tuple[str, str]] = []
        self.store_calls: list[dict[str, Any]] = []

    def ensure_cache_index(self) -> None:
        self.ensure_calls += 1

    def find_cached_question(self, question: str, key: str) -> object | None:
        self.find_calls.append((question, key))
        return object() if self.existing else None

    def store_semantic_cache(self, **kwargs: Any) -> None:
        self.store_calls.append(kwargs)


class _FakeBedrock:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.questions: list[str] = []

    def embed_text(self, question: str) -> list[float]:
        self.questions.append(question)
        return [0.0] * 768


def _patch_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[list[dict[str, Any]], list[_FakeOpenSearch]]:
    source = tmp_path / "responses_with_sources.json"
    rows = [_row(), _row("  WHAT   IS vector search? "), _row("Second question")]
    source.write_text(json.dumps({"qa_pairs": rows}), encoding="utf-8")
    monkeypatch.setattr(handler, "_SOURCE_PATH", source)
    clients: list[_FakeOpenSearch] = []

    def make_client(*, settings: Any) -> _FakeOpenSearch:
        client = _FakeOpenSearch()
        clients.append(client)
        return client

    monkeypatch.setattr(handler, "get_settings", lambda: _settings())
    monkeypatch.setattr(handler, "OpenSearchClient", make_client)
    return rows, clients


def test_prime_requires_exact_approval_and_preflight_before_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    def fail_client(**_: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("client constructed before approval")

    monkeypatch.setattr(handler, "OpenSearchClient", fail_client)
    event = _event("prime", approval="PRIME_CACHE:prod")

    result = handler.lambda_handler(event)

    assert result == {"status": "error", "error_type": "invalid_approval_token"}
    assert not called
    result = handler.lambda_handler(_event("prime", preflight_attestation="wrong"))
    assert result == {"status": "error", "error_type": "missing_preflight_attestation"}


@pytest.mark.parametrize("action", [[], {}])
def test_malformed_action_is_rejected_without_raising(action: Any) -> None:
    event = _event()
    event["action"] = action

    assert handler.lambda_handler(event) == {
        "status": "error",
        "error_type": "unsupported_action",
    }


def test_dry_run_loads_fixed_source_without_bedrock_or_opensearch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows, _ = _patch_runtime(monkeypatch, tmp_path)

    def fail_client(**_: Any) -> Any:
        raise AssertionError("dry-run constructed an OpenSearch client")

    def fail_bedrock(**_: Any) -> Any:
        raise AssertionError("dry-run constructed Bedrock")

    monkeypatch.setattr(handler, "OpenSearchClient", fail_client)
    monkeypatch.setattr(handler, "BedrockClient", fail_bedrock)
    result = handler.lambda_handler(_event("dry_run", limit=2))

    assert result == {"status": "ok", "selected": 2, "existing": 0, "written": 0}
    assert len(rows) == 3
    assert _SECRET_TEXT not in json.dumps(result)


def test_inspect_is_read_only_and_returns_only_bounded_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    monkeypatch.setattr(handler, "BedrockClient", lambda **_: pytest.fail("Bedrock called"))

    result = handler.lambda_handler(_event("inspect"))

    assert result["status"] == "ok"
    assert result["cache"]["index"] == "rag-cache"
    assert result["cache"]["document_count"] == 3
    assert _SECRET_TEXT not in json.dumps(result)


def test_source_selection_bounds_and_deduplicates_before_embedding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    fake_bedrock: _FakeBedrock | None = None

    def make_bedrock(*, settings: Any, **_: Any) -> _FakeBedrock:
        nonlocal fake_bedrock
        fake_bedrock = _FakeBedrock(settings)
        return fake_bedrock

    monkeypatch.setattr(handler, "BedrockClient", make_bedrock)
    result = handler.lambda_handler(_event("prime", limit=2))

    assert result == {"status": "ok", "selected": 2, "existing": 0, "written": 2}
    assert fake_bedrock is not None
    assert len(fake_bedrock.questions) == 2


def test_prime_uses_titan_dimensions_and_idless_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, clients = _patch_runtime(monkeypatch, tmp_path)
    fake_bedrock: _FakeBedrock | None = None

    def make_bedrock(*, settings: Any, **_: Any) -> _FakeBedrock:
        nonlocal fake_bedrock
        fake_bedrock = _FakeBedrock(settings)
        return fake_bedrock

    monkeypatch.setattr(handler, "BedrockClient", make_bedrock)
    result = handler.lambda_handler(_event("prime", limit=1))

    assert result["written"] == 1
    assert fake_bedrock is not None
    assert fake_bedrock.settings.bedrock_embedding_model_id == "amazon.titan-embed-text-v1"
    assert fake_bedrock.settings.bedrock_embedding_dim == 1536
    assert fake_bedrock.settings.bedrock_pca_target_dim == 768
    assert len(fake_bedrock.questions) == 1
    assert clients[0].ensure_calls == 1
    assert "id" not in clients[0].store_calls[0]


def test_existing_logical_key_skips_embedding_and_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    fake_os = _FakeOpenSearch(existing=True)
    fake_bedrock = _FakeBedrock(_settings())
    monkeypatch.setattr(handler, "OpenSearchClient", lambda **_: fake_os)
    monkeypatch.setattr(handler, "BedrockClient", lambda **_: fake_bedrock)

    result = handler.lambda_handler(_event("prime", limit=1))

    assert result == {"status": "ok", "selected": 1, "existing": 1, "written": 0}
    assert fake_bedrock.questions == []
    assert fake_os.store_calls == []


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [
        ("stage", "prod", "invalid_stage"),
        ("source", "other", "invalid_source_selector"),
        ("limit", 0, "invalid_limit"),
        ("endpoint", ENDPOINT, "unexpected_target_field"),
        ("index", "other-index", "unexpected_target_field"),
        ("table", "table", "unexpected_target_field"),
        ("function", "function", "unexpected_target_field"),
        ("region", "us-west-2", "unexpected_target_field"),
    ],
)
def test_contract_rejects_stage_region_and_target_overrides(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: Any,
    error_type: str,
) -> None:
    called = False

    def fail_settings() -> Any:
        nonlocal called
        called = True
        raise AssertionError("settings loaded before event contract validation")

    monkeypatch.setattr(handler, "get_settings", fail_settings)
    event = _event("dry_run")
    if field in {"endpoint", "index", "table", "function", "region"}:
        event[field] = value
    else:
        event[field] = value

    result = handler.lambda_handler(event)

    assert result == {"status": "error", "error_type": error_type}
    assert not called


def test_configuration_rejects_non_us_east_1_endpoint_and_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    monkeypatch.setattr(handler, "get_settings", lambda: _settings(aws_region="us-west-2"))
    result = handler.lambda_handler(_event("dry_run"))
    assert result == {"status": "error", "error_type": "invalid_region"}

    monkeypatch.setattr(
        handler,
        "get_settings",
        lambda: _settings(opensearch_endpoint="https://search.us-east-1.es.amazonaws.com"),
    )
    result = handler.lambda_handler(_event("dry_run"))
    assert result == {"status": "error", "error_type": "invalid_endpoint"}


def test_invalid_embedding_dimension_and_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)

    class BadBedrock(_FakeBedrock):
        def embed_text(self, question: str) -> list[float]:
            self.questions.append(question)
            return [0.0] * 7

    monkeypatch.setattr(handler, "BedrockClient", lambda **kwargs: BadBedrock(kwargs["settings"]))
    result = handler.lambda_handler(_event("prime", limit=1))
    assert result == {"status": "error", "error_type": "invalid_embedding_dimension"}
    assert _SECRET_TEXT not in json.dumps(result)

    class SecretErrorOpenSearch(_FakeOpenSearch):
        def ensure_cache_index(self) -> None:
            raise RuntimeError(_SECRET_TEXT)

    monkeypatch.setattr(handler, "OpenSearchClient", lambda **_: SecretErrorOpenSearch())
    result = handler.lambda_handler(_event("prime", limit=1))
    assert result["status"] == "error"
    assert result["error_type"] == "RuntimeError"
    assert _SECRET_TEXT not in json.dumps(result)


def test_prime_rejects_dense_vector_mapping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    client = _FakeOpenSearch(vector_type="dense_vector")
    monkeypatch.setattr(handler, "OpenSearchClient", lambda **_: client)
    monkeypatch.setattr(handler, "BedrockClient", lambda **kwargs: _FakeBedrock(kwargs["settings"]))

    result = handler.lambda_handler(_event("prime", limit=1))

    assert result == {"status": "error", "error_type": "invalid_cache_mapping"}
    assert client.ensure_calls == 0
    assert client.client.indices.create_calls == 0


def test_prime_never_recreates_incompatible_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_runtime(monkeypatch, tmp_path)
    client = _FakeOpenSearch(dimension=1024)
    monkeypatch.setattr(handler, "OpenSearchClient", lambda **_: client)
    monkeypatch.setattr(handler, "BedrockClient", lambda **kwargs: _FakeBedrock(kwargs["settings"]))

    result = handler.lambda_handler(_event("prime", limit=1))

    assert result == {"status": "error", "error_type": "invalid_cache_mapping"}
    assert client.ensure_calls == 0
    assert client.client.indices.create_calls == 0


class _FailingBedrockRuntime:
    def invoke_model(self, **_: Any) -> Any:
        raise RuntimeError(_SECRET_TEXT)


def test_cache_prime_bedrock_logs_are_sanitized(caplog: pytest.LogCaptureFixture) -> None:
    client = BedrockClient(
        settings=cast("Settings", _settings()),
        client=_FailingBedrockRuntime(),
        sanitize_errors=True,
    )

    with caplog.at_level("ERROR", logger="src.tools.bedrock_client"):
        with pytest.raises(RuntimeError):
            client.embed_text("private question")

    assert _SECRET_TEXT not in caplog.text
    assert "Bedrock invoke_model failed for configured model" in caplog.text
