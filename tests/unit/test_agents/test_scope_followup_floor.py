"""Tests for the follow-up floor on the scope gate (roadmap item 2 of the scope work)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from src.agents.guardrails import ANCHORS, SCOPE_EMBEDDING_ERROR, ScopeGate
from src.agents.rag_routing import _in_scope

IN_SCOPE_TEXT = "What is Milvus?"
OUT_OF_SCOPE_FOLLOW_UP = "Who is the US president?"
JOINED = f"{IN_SCOPE_TEXT} {OUT_OF_SCOPE_FOLLOW_UP}"
HISTORY = [{"role": "user", "content": IN_SCOPE_TEXT}]


def _make_embed(calls: list[str] | None = None) -> Callable[[str], list[float]]:
    """Anchors and the in-scope turn point along [1, 0]. The off-topic question is
    orthogonal enough to score about 0.30 on its own, and the joined text scores 1.0."""
    vectors: dict[str, list[float]] = {
        IN_SCOPE_TEXT: [1.0, 0.0],
        JOINED: [1.0, 0.0],
        OUT_OF_SCOPE_FOLLOW_UP: [0.30, 0.9539],
    }
    for anchor in ANCHORS:
        vectors.setdefault(anchor, [1.0, 0.0])

    def embed(text: str) -> list[float]:
        if calls is not None:
            calls.append(text)
        return vectors[text]

    return embed


def test_follow_up_rejected_when_raw_question_is_below_floor() -> None:
    calls: list[str] = []
    gate = ScopeGate(embed=_make_embed(calls), threshold=0.5, followup_floor=0.40)
    # Router-style call: the joined text is passed as the question, with its vector.
    allowed = gate.allows(JOINED, [1.0, 0.0], None, standalone_question=OUT_OF_SCOPE_FOLLOW_UP)
    assert allowed is False
    assert OUT_OF_SCOPE_FOLLOW_UP in calls


def test_follow_up_accepted_when_raw_question_clears_floor() -> None:
    gate = ScopeGate(embed=_make_embed(), threshold=0.5, followup_floor=0.40)
    allowed = gate.allows(JOINED, [1.0, 0.0], None, standalone_question=IN_SCOPE_TEXT)
    assert allowed is True


def test_history_path_applies_the_floor_to_the_raw_question() -> None:
    gate = ScopeGate(embed=_make_embed(), threshold=0.5, followup_floor=0.40)
    # Local-agent style call: the gate joins the prior turn itself.
    assert (
        gate.allows(
            OUT_OF_SCOPE_FOLLOW_UP, None, HISTORY, standalone_question=OUT_OF_SCOPE_FOLLOW_UP
        )
        is False
    )


def test_no_floor_keeps_the_joined_decision() -> None:
    calls: list[str] = []
    gate = ScopeGate(embed=_make_embed(calls), threshold=0.5, followup_floor=None)
    assert gate.allows(JOINED, [1.0, 0.0], None, standalone_question=OUT_OF_SCOPE_FOLLOW_UP) is True
    assert OUT_OF_SCOPE_FOLLOW_UP not in calls


def test_no_standalone_question_skips_the_floor_and_its_embedding() -> None:
    calls: list[str] = []
    gate = ScopeGate(embed=_make_embed(calls), threshold=0.5, followup_floor=0.40)
    assert gate.allows(JOINED, [1.0, 0.0], None) is True
    assert OUT_OF_SCOPE_FOLLOW_UP not in calls


def test_floor_is_checked_only_after_the_joined_decision_passes() -> None:
    calls: list[str] = []
    gate = ScopeGate(embed=_make_embed(calls), threshold=1.01, followup_floor=0.40)
    assert (
        gate.allows(JOINED, [1.0, 0.0], None, standalone_question=OUT_OF_SCOPE_FOLLOW_UP) is False
    )
    assert OUT_OF_SCOPE_FOLLOW_UP not in calls


def test_standalone_embedding_error_rejects_and_emits_metric() -> None:
    base = _make_embed()
    emitted: list[str] = []

    def flaky(text: str) -> list[float]:
        if text == OUT_OF_SCOPE_FOLLOW_UP:
            raise RuntimeError("embedding service down")
        return base(text)

    gate = ScopeGate(embed=flaky, threshold=0.5, followup_floor=0.40)
    allowed = gate.allows(
        JOINED,
        [1.0, 0.0],
        None,
        standalone_question=OUT_OF_SCOPE_FOLLOW_UP,
        metric_emitter=emitted.append,
    )
    assert allowed is False
    assert emitted == [SCOPE_EMBEDDING_ERROR]


def test_in_scope_helper_forwards_standalone_question_only_when_set() -> None:
    received: dict[str, object] = {}

    def gate(question, vector, history, **kwargs):  # type: ignore[no-untyped-def]
        received.update(kwargs)
        return True

    assert _in_scope(gate, JOINED, None, None) is True
    assert "standalone_question" not in received
    assert _in_scope(gate, JOINED, None, None, OUT_OF_SCOPE_FOLLOW_UP) is True
    assert received["standalone_question"] == OUT_OF_SCOPE_FOLLOW_UP


def test_resolved_floor_defaults_per_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.config.settings import Settings

    monkeypatch.delenv("SCOPE_FOLLOWUP_FLOOR", raising=False)
    monkeypatch.setenv("DEPLOYMENT_MODE", "local")
    assert Settings().resolved_scope_followup_floor == 0.40

    monkeypatch.setenv("DEPLOYMENT_MODE", "serverless")
    assert Settings().resolved_scope_followup_floor == 0.18

    monkeypatch.setenv("SCOPE_FOLLOWUP_FLOOR", "0.3")
    assert Settings().resolved_scope_followup_floor == 0.3
