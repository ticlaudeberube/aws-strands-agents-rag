"""Tests for the scope/embedding_error metric (roadmap item 20)."""

from __future__ import annotations

from src.agents.guardrails import SCOPE_EMBEDDING_ERROR, ScopeGate
from src.agents.rag_routing import _in_scope


def _fake_embed(_text: str) -> list[float]:
    return [1.0, 0.0]


def _broken_embed(_text: str) -> list[float]:
    raise RuntimeError("embedding service down")


def test_embedding_failure_emits_metric_and_rejects() -> None:
    emitted: list[str] = []
    gate = ScopeGate(embed=_broken_embed, threshold=0.5)
    assert gate.allows("What is HNSW?", metric_emitter=emitted.append) is False
    assert emitted == [SCOPE_EMBEDDING_ERROR]


def test_successful_check_emits_nothing() -> None:
    emitted: list[str] = []
    gate = ScopeGate(embed=_fake_embed, threshold=0.5)
    assert gate.allows("What is HNSW?", metric_emitter=emitted.append) is True
    assert emitted == []


def test_embedding_failure_without_emitter_still_rejects() -> None:
    gate = ScopeGate(embed=_broken_embed, threshold=0.5)
    assert gate.allows("What is HNSW?") is False


def test_in_scope_helper_passes_emitter_only_when_set() -> None:
    calls: list[tuple[object, ...]] = []

    def gate_without_emitter(question: str, vector: object, history: object) -> bool:
        calls.append((question, vector, history))
        return True

    assert _in_scope(gate_without_emitter, "q", None, None) is True
    assert calls == [("q", None, None)]

    seen: list[object] = []

    def gate_with_emitter(question, vector, history, metric_emitter=None) -> bool:  # type: ignore[no-untyped-def]
        seen.append(metric_emitter)
        return True

    emitter = lambda name: None  # noqa: E731
    assert _in_scope(gate_with_emitter, "q", None, emitter) is True
    assert seen == [emitter]
