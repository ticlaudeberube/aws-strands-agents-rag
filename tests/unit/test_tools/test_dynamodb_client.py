"""Focused tests for bounded DynamoDB session persistence."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ReadTimeoutError  # type: ignore[import-untyped]

from src.config.settings import Settings
from src.tools.dynamodb_client import DynamoDBClient, SessionWriteError


def _settings() -> Settings:
    return cast(
        Settings,
        SimpleNamespace(
            aws_region="us-east-1",
            dynamodb_session_table="sessions",
            dynamodb_analytics_table=None,
            dynamodb_connect_timeout_seconds=2,
            dynamodb_read_timeout_seconds=3,
            dynamodb_max_attempts=2,
        ),
    )


def test_resource_uses_bounded_timeouts_and_retries() -> None:
    resource = MagicMock()
    with patch("boto3.resource", return_value=resource) as resource_factory:
        client = DynamoDBClient(_settings())
        assert client.resource is resource

    config = resource_factory.call_args.kwargs["config"]
    assert config.connect_timeout == 2
    assert config.read_timeout == 3
    assert config.retries == {"mode": "standard", "total_max_attempts": 2}


def test_persistence_timeout_is_wrapped_without_sensitive_details() -> None:
    table = MagicMock()
    table.put_item.side_effect = ReadTimeoutError(endpoint_url="https://dynamodb.internal")
    resource = MagicMock()
    resource.Table.return_value = table
    client = DynamoDBClient(_settings(), resource=resource)

    with pytest.raises(SessionWriteError, match="DynamoDB session write failed") as error:
        client.persist_turn("session", "question", "answer")

    assert str(error.value) == "DynamoDB session write failed"


def test_persistence_failure_does_not_log_sensitive_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    table = MagicMock()
    table.put_item.side_effect = RuntimeError("upstream secret question answer")
    resource = MagicMock()
    resource.Table.return_value = table
    client = DynamoDBClient(_settings(), resource=resource)

    with caplog.at_level("ERROR"):
        with pytest.raises(SessionWriteError, match="DynamoDB session write failed"):
            client.persist_turn("session-secret", "private question", "private answer")

    assert "session-secret" not in caplog.text
    assert "private question" not in caplog.text
    assert "private answer" not in caplog.text
    assert "upstream secret" not in caplog.text
