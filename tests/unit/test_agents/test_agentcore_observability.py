"""Tests for sanitized serverless timing and error observability."""

from __future__ import annotations

from unittest.mock import MagicMock

from src.tools import cloudwatch_metrics as cw


def test_structured_log_contains_numeric_stage_timings_only() -> None:
    logger = MagicMock()

    entry = cw.emit_structured_log(
        request_id="request-1",
        session_id="session-1",
        tier_used="kb",
        latency_ms=12.6,
        cache_hit=False,
        stage_timings_ms={
            "validation": 1.25,
            "opensearch": 10.5,
            "question": 999,
        },
        stage_errors=["redis", "answer text", "question"],
        extra={"question": "private question", "answer": "private answer"},
        logger_=logger,
    )

    assert entry["latency_ms"] == 13
    assert entry["stage_timings_ms"] == {"validation": 1, "opensearch": 10}
    assert entry["stage_errors"] == ["redis"]
    assert "question" not in entry["stage_timings_ms"]
    assert "private question" not in str(entry)
    assert "private answer" not in str(entry)
    logger.info.assert_called_once()


def test_stage_metrics_are_numeric_and_sanitized() -> None:
    client = MagicMock()
    emitter = cw.MetricsEmitter(client=client)

    emitter.record_stage_timing("bedrock", 42.5)
    emitter.record_stage_timing("not-a-stage", 1000)
    emitter.record_stage_error("bedrock")
    emitter.record_stage_error("answer text")

    metrics = emitter.flush()
    names = {metric["MetricName"] for metric in metrics}
    assert names == {"stage/bedrock_ms", "errors/bedrock"}
    assert all(isinstance(metric["Value"], float) for metric in metrics)
    assert all("answer text" not in str(metric) for metric in metrics)
