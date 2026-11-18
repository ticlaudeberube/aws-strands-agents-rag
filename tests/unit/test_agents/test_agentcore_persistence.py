"""Tests for fail-open, deadline-aware session persistence."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

from src.agents import agentcore_handler as handler
from src.tools.dynamodb_client import SessionWriteError


class _Result:
    answer = "computed answer"
    sources: list[dict] = []
    tier_used = "kb"
    cache_hit = False
    confidence_score = 0.9
    grounding_score = 0.9
    web_search_unavailable = False


class _DDB:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.persist_calls = 0

    def load_history(self, _session_id: str) -> list[dict]:
        return []

    def persist_turn(self, _session_id: str, _question: str, _answer: str) -> None:
        self.persist_calls += 1
        if self.error is not None:
            raise self.error


class _Context:
    def __init__(self, remaining_ms: int) -> None:
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self) -> int:
        return self.remaining_ms


def _invoke(ddb: _DDB, context: Any) -> tuple[dict[str, Any], MagicMock]:
    event = {"body": json.dumps({"question": "question", "session_id": "session"})}

    def shared_route(_question: str, **_kwargs: Any) -> _Result:
        return _Result()

    with (
        patch.object(handler, "_get_ddb_client", return_value=ddb),
        patch.object(handler, "_get_graph", return_value={"shared_route": shared_route}),
        patch.object(handler.cw, "MetricsEmitter") as emitter_factory,
        patch.object(handler.cw, "emit_structured_log"),
    ):
        response = handler.lambda_handler(event, context)

    assert response["statusCode"] == 200
    return json.loads(response["body"]), emitter_factory.return_value


def test_persistence_failure_returns_computed_answer() -> None:
    body, metrics = _invoke(_DDB(SessionWriteError("private details")), None)

    assert body["answer"] == "computed answer"
    metrics.record_error.assert_called_once()
    metrics.record_stage_error.assert_any_call("dynamodb_persistence")
    metrics.flush.assert_called_once_with(publish_cloudwatch=False)


def test_persistence_timeout_failure_returns_computed_answer() -> None:
    body, _metrics = _invoke(_DDB(SessionWriteError("timeout details")), None)

    assert body["answer"] == "computed answer"


def test_persistence_is_skipped_near_lambda_deadline() -> None:
    ddb = _DDB()
    body, metrics = _invoke(ddb, _Context(remaining_ms=4999))

    assert body["answer"] == "computed answer"
    assert ddb.persist_calls == 0
    metrics.record_error.assert_called_once()
    metrics.record_stage_error.assert_any_call("dynamodb_persistence")
