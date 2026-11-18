"""No-network tests for the approval-gated cloud cache priming utility."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import scripts.prime_serverless_cache as primer
from scripts.prime_serverless_cache import (
    assert_serverless_endpoint,
    embedding_configuration,
    load_questions,
    main,
    prime_cache,
    select_questions,
)

ENDPOINT = "https://abc123.us-east-1.aoss.amazonaws.com"


def _settings(**updates: Any) -> Any:
    values = {
        "deployment_mode": "serverless",
        "stage": "dev",
        "opensearch_endpoint": ENDPOINT,
        "opensearch_cache_index": "rag-cache",
        "bedrock_embedding_model_id": "amazon.titan-embed-text-v1",
        "bedrock_embedding_dim": 1536,
        "bedrock_pca_target_dim": 768,
    }
    values.update(updates)
    return SimpleNamespace(**values)


def _row(question: str = "What is vector search?") -> dict[str, Any]:
    return {
        "question": question,
        "answer": "A private answer that must not be logged.",
        "sources": [{"document_name": "guide.md", "metadata": {"source": "docs"}}],
    }


class _NoCall:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"dry-run called {name}")


class _FakeBedrock:
    def __init__(self) -> None:
        self.questions: list[str] = []

    def embed_text(self, question: str) -> list[float]:
        self.questions.append(question)
        return [0.0] * 768


class _FakeOpenSearch:
    def __init__(self, existing: bool = False) -> None:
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


def test_select_questions_filters_malformed_rows_bounds_and_deduplicates() -> None:
    rows = [
        _row(),
        _row("  WHAT   IS vector search? "),
        {"question": "", "answer": "answer", "sources": []},
        {"question": "valid", "answer": "answer", "sources": "unsafe"},
        {"question": "second", "answer": "answer", "sources": []},
    ]

    selected = select_questions(rows, limit=1)

    assert [item["question"] for item in selected] == ["What is vector search?"]


def test_load_questions_accepts_approved_source_schema() -> None:
    rows = load_questions(Path("data/responses_with_sources.json"), limit=2)

    assert len(rows) == 2
    assert all(set(row) == {"question", "answer", "sources"} for row in rows)
    assert all(isinstance(row["sources"], list) for row in rows)


def test_dry_run_validates_without_calling_clients() -> None:
    result = prime_cache(
        [_row()],
        settings=_settings(),
        opensearch=_NoCall(),
        bedrock=_NoCall(),
    )

    assert result == {"selected": 1, "existing": 0, "written": 0}


def test_embedding_configuration_selects_titan_projection_dimensions() -> None:
    assert embedding_configuration(_settings()) == (
        "amazon.titan-embed-text-v1",
        1536,
        768,
    )


def test_rejects_non_production_embedding_model() -> None:
    with pytest.raises(ValueError):
        embedding_configuration(_settings(bedrock_embedding_model_id="amazon.titan-embed-text-v2"))


def test_write_rejects_stage_target_mismatch() -> None:
    with pytest.raises(ValueError, match="configured stage"):
        prime_cache(
            [_row()],
            settings=_settings(stage="prod"),
            write=True,
            stage="dev",
            opensearch=_FakeOpenSearch(),
            bedrock=_FakeBedrock(),
        )


def test_write_without_injected_clients_requires_lambda_delegation() -> None:
    with pytest.raises(ValueError, match="use --invoke-lambda"):
        prime_cache(
            [_row()],
            settings=_settings(),
            write=True,
            stage="dev",
        )


def test_write_skips_existing_logical_key_and_uses_idless_store() -> None:
    fake_os = _FakeOpenSearch()
    fake_bedrock = _FakeBedrock()

    result = prime_cache(
        [_row()],
        settings=_settings(),
        write=True,
        stage="dev",
        opensearch=fake_os,
        bedrock=fake_bedrock,
    )

    assert result == {"selected": 1, "existing": 0, "written": 1}
    assert fake_os.ensure_calls == 1
    assert len(fake_bedrock.questions) == 1
    assert fake_os.store_calls[0]["question"] == "What is vector search?"
    assert "id" not in fake_os.store_calls[0]

    existing_os = _FakeOpenSearch(existing=True)
    existing_bedrock = _FakeBedrock()
    result = prime_cache(
        [_row()],
        settings=_settings(),
        write=True,
        stage="dev",
        opensearch=existing_os,
        bedrock=existing_bedrock,
    )
    assert result == {"selected": 1, "existing": 1, "written": 0}
    assert existing_bedrock.questions == []


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "http://localhost:9200",
        "https://localhost:9200",
        "https://search.us-east-1.es.amazonaws.com",
    ],
)
def test_endpoint_rejection_happens_before_embedding(endpoint: str | None) -> None:
    fake_bedrock = _FakeBedrock()
    with pytest.raises(ValueError):
        prime_cache(
            [_row()],
            settings=_settings(opensearch_endpoint=endpoint),
            write=True,
            stage="dev",
            opensearch=_FakeOpenSearch(),
            bedrock=fake_bedrock,
        )
    assert fake_bedrock.questions == []


def test_write_requires_stage_bound_approval(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--write",
                "--invoke-lambda",
                "--stage",
                "dev",
                "--approve",
                "PRIME_CACHE:prod",
                "--preflight-attestation",
                "AOSS_PREFLIGHT:dev",
            ]
        )

    assert exc_info.value.code == 2
    assert "PRIME_CACHE:dev" in capsys.readouterr().err


def test_write_rejects_target_overrides(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--write",
                "--invoke-lambda",
                "--stage",
                "dev",
                "--approve",
                "PRIME_CACHE:dev",
                "--preflight-attestation",
                "AOSS_PREFLIGHT:dev",
                "--endpoint",
                ENDPOINT,
            ]
        )

    assert exc_info.value.code == 2
    assert "only the packaged approved source" in capsys.readouterr().err


def test_dry_run_does_not_require_private_endpoint_or_aws_configuration() -> None:
    result = prime_cache(
        [_row()],
        settings=_settings(
            deployment_mode="local",
            opensearch_endpoint=None,
            bedrock_embedding_model_id="local-model",
        ),
    )

    assert result == {"selected": 1, "existing": 0, "written": 0}


def test_invoke_lambda_uses_dev_function_and_fixed_region(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **_: Any) -> None:
        captured["command"] = command
        Path(command[-1]).write_text(
            '{"status":"ok","selected":1,"existing":0,"written":1}', encoding="utf-8"
        )

    monkeypatch.setattr(primer.subprocess, "run", fake_run)
    result = primer._invoke_lambda(
        stage="dev",
        approval="PRIME_CACHE:dev",
        preflight_attestation="AOSS_PREFLIGHT:dev",
        limit=1,
    )

    assert result == {"status": "ok", "selected": 1, "existing": 0, "written": 1}
    command = captured["command"]
    assert command[0:5] == ["aws", "lambda", "invoke", "--region", "us-east-1"]
    assert command[command.index("--function-name") + 1] == "strands-rag-dev-aoss-cache-prime"
    assert "responses_with_sources" in command[command.index("--payload") + 1]


def test_invoke_lambda_rejects_non_dev_without_running_aws() -> None:
    with pytest.raises(ValueError, match="only for dev"):
        primer._invoke_lambda(
            stage="staging",
            approval="PRIME_CACHE:staging",
            preflight_attestation="AOSS_PREFLIGHT:staging",
            limit=1,
        )


def test_endpoint_guard_returns_aoss_host() -> None:
    assert assert_serverless_endpoint(ENDPOINT + "/") == "abc123.us-east-1.aoss.amazonaws.com"
