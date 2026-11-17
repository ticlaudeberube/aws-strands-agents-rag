"""Regression checks against a running local API.

Run with the API started (``uv run python api_server.py``) and OpenSearch up:

    uv run pytest tests/live -m live

Each test skips itself when the API is not reachable, so the suite is safe to
run in CI without services. Set ``API_URL`` to point at another host.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

import pytest

API_URL = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
TIMEOUT_SECONDS = 180

pytestmark = pytest.mark.live


def _api_up() -> bool:
    try:
        with urllib.request.urlopen(f"{API_URL}/health", timeout=5) as response:
            return bool(response.status == 200)
    except (urllib.error.URLError, OSError):
        return False


@pytest.fixture(scope="module", autouse=True)
def _require_api() -> None:
    if not _api_up():
        pytest.skip(f"local API not reachable at {API_URL}")


def _chat(messages: list[tuple[str, str]]) -> dict[str, Any]:
    """Send ``(role, text)`` turns to /v1/chat/completions and return the JSON body."""
    body = {
        "model": "rag-agent",
        "stream": False,
        "messages": [
            {"role": role, "content": [{"type": "text", "text": text}]} for role, text in messages
        ],
    }
    request = urllib.request.Request(
        f"{API_URL}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        payload: dict[str, Any] = json.loads(response.read())
    return payload


def _response_type(payload: dict[str, Any]) -> str:
    return str(payload.get("response_type", ""))


def test_health_reports_ok() -> None:
    with urllib.request.urlopen(f"{API_URL}/health", timeout=5) as response:
        body = json.loads(response.read())
    assert body["status"] == "ok"
    assert body["vector_db_available"] is True


def test_off_topic_question_is_refused() -> None:
    payload = _chat([("user", "Who is the US president?")])
    assert _response_type(payload) == "out_of_scope"


def test_off_topic_follow_up_after_in_scope_turn_is_refused() -> None:
    # Roadmap 37: the follow-up is off topic, but the prior turn is in scope.
    payload = _chat(
        [
            ("user", "What is Milvus?"),
            ("assistant", "Milvus is an open-source vector database for similarity search."),
            ("user", "Who is the US president?"),
        ]
    )
    assert _response_type(payload) == "out_of_scope"


def test_off_topic_question_after_three_in_scope_turns_is_refused() -> None:
    payload = _chat(
        [
            ("user", "What is HNSW?"),
            ("assistant", "HNSW is a graph-based index for approximate nearest neighbour search."),
            ("user", "What is RAG?"),
            ("assistant", "RAG retrieves passages and gives them to a model as context."),
            ("user", "What is cosine similarity?"),
            ("assistant", "Cosine similarity compares the angle between two vectors."),
            ("user", "Who won the 2018 World Cup?"),
        ]
    )
    assert _response_type(payload) == "out_of_scope"


def test_refused_turn_does_not_block_in_scope_follow_up() -> None:
    payload = _chat(
        [
            ("user", "Who is the US president?"),
            (
                "assistant",
                "I can help with questions about vector databases, vector search, embeddings, and RAG.",
            ),
            ("user", "What does the M parameter control in HNSW?"),
        ]
    )
    assert _response_type(payload) == "rag"


def test_normal_in_scope_follow_up_is_answered() -> None:
    payload = _chat(
        [
            ("user", "What is HNSW?"),
            ("assistant", "HNSW is a graph-based index for approximate nearest neighbour search."),
            ("user", "How does its M parameter affect memory use?"),
        ]
    )
    assert _response_type(payload) == "rag"


@pytest.mark.xfail(strict=True, reason="roadmap 39: continuation blocked by the standalone floor")
def test_continuation_after_in_scope_answer_is_answered() -> None:
    # The topic lives in the earlier answered turn, not in "continue ... about it".
    payload = _chat(
        [
            ("user", "Can you tell me more about pinecone vector DB"),
            (
                "assistant",
                "Pinecone is a vector database that stores and searches vector representations.",
            ),
            ("user", "Continue telling me more about it"),
        ]
    )
    assert _response_type(payload) == "rag"
