"""Tests for the authenticated serverless cache-question route."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

from src.agents import agentcore_handler as handler


class _CacheListing:
    def __init__(self, questions: list[dict[str, Any]] | None = None) -> None:
        self.questions = questions or []
        self.limits: list[int] = []

    def list_cached_questions(self, limit: int) -> list[dict[str, Any]]:
        self.limits.append(limit)
        return self.questions


def _event() -> dict[str, Any]:
    return {"httpMethod": "GET", "path": "/cache/questions"}


def test_cache_questions_route_returns_only_bounded_metadata() -> None:
    listing = _CacheListing(
        [
            {
                "id": "cache-1",
                "question": "What is vector search?",
                "answer": "private answer",
                "sources": [{"url": "private-source"}],
            },
            {"id": "cache-2", "question": "What is vector search?"},
            {"id": "cache-3", "question": "How does HNSW work?"},
        ]
    )

    with (
        patch.object(handler, "get_settings", return_value=object()),
        patch.object(
            handler,
            "_get_graph",
            return_value={"backends": {"vector_store": listing}},
        ),
    ):
        response = handler.lambda_handler(_event())

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body == {
        "questions": [
            {"id": "cache-1", "question": "What is vector search?"},
            {"id": "cache-3", "question": "How does HNSW work?"},
        ]
    }
    assert listing.limits == [100]
    assert "private answer" not in response["body"]
    assert "private-source" not in response["body"]


def test_cache_questions_route_returns_empty_list_for_empty_cache() -> None:
    listing = _CacheListing([])

    with (
        patch.object(handler, "get_settings", return_value=object()),
        patch.object(handler, "_get_graph", return_value={"backends": {"vector_store": listing}}),
    ):
        response = handler.lambda_handler(_event())

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"questions": []}
    assert listing.limits == [100]


def test_cache_questions_route_sanitizes_backend_failures() -> None:
    with (
        patch.object(handler, "get_settings", return_value=object()),
        patch.object(
            handler,
            "_get_graph",
            side_effect=RuntimeError("private backend details"),
        ),
    ):
        response = handler.lambda_handler(_event())

    assert response["statusCode"] == 500
    body = json.loads(response["body"])
    assert body == {
        "error_code": handler.ERR_INTERNAL,
        "message": "Cached questions are temporarily unavailable.",
    }
    assert "private backend details" not in response["body"]
