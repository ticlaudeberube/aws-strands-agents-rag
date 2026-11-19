"""Unit tests for the serverless indexing pipeline (task 12.1).

Covers the shared chunker's ≤400-token guarantee and the ``IndexingPipeline``
orchestration (idempotency skip, happy-path embed/index/record, and the
per-chunk error-isolation policy). All AWS backends are replaced by in-process
fakes so these tests need no boto3, OpenSearch, Bedrock, or AWS config.

Requirements: 9.2, 9.3, 9.4, 9.5.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import src.indexing.indexing_handler as indexing_handler
from src.indexing.chunking import chunk_text, count_tokens
from src.indexing.indexing_handler import (
    EVENT_DOCUMENT_SKIPPED,
    IndexingPipeline,
    _is_retryable_opensearch_error,
    lambda_handler,
)


# --------------------------------------------------------------------------- #
# In-process fakes (no AWS / boto3)                                           #
# --------------------------------------------------------------------------- #
class FakeBedrock:
    def __init__(self, fail_on: set[str] | None = None):
        self.fail_on = fail_on or set()
        self.calls: list[str] = []

    def embed_text(self, text: str) -> list[float]:
        self.calls.append(text)
        if text in self.fail_on:
            raise RuntimeError("embedding boom")
        return [float(len(text))] * 4


class FakeOpenSearch:
    def __init__(self, fail_doc_ids: dict[str, int] | None = None):
        # doc_id -> number of leading attempts that should raise
        self.fail_doc_ids = fail_doc_ids or {}
        self.indexed: list[dict[str, Any]] = []
        self._attempts: dict[str, int] = {}
        self.ensure_calls = 0

    def ensure_indexes(self) -> None:
        self.ensure_calls += 1

    def index_document(self, *, index, doc_id, vector, text, metadata) -> None:
        self._attempts[doc_id] = self._attempts.get(doc_id, 0) + 1
        if self._attempts[doc_id] <= self.fail_doc_ids.get(doc_id, 0):
            raise RuntimeError("opensearch boom")
        self.indexed.append({"index": index, "doc_id": doc_id, "text": text, "metadata": metadata})


class FakeTable:
    def __init__(self, existing: dict[tuple[str, str], dict] | None = None):
        self.items: dict[tuple[str, str], dict] = dict(existing or {})
        self.puts: list[dict] = []
        self.deletes: list[dict] = []

    def get_item(self, Key):  # noqa: N803 - boto3 kwarg name
        item = self.items.get((Key["doc_key"], Key["etag"]))
        return {"Item": item} if item is not None else {}

    def put_item(self, Item):  # noqa: N803 - boto3 kwarg name
        self.puts.append(Item)
        self.items[(Item["doc_key"], Item["etag"])] = Item

    def delete_item(self, Key):  # noqa: N803 - boto3 kwarg name
        self.deletes.append(Key)
        self.items.pop((Key["doc_key"], Key["etag"]), None)


class FakeDynamoResource:
    """Stands in for a boto3 DynamoDB resource; ``.Table(name)`` -> FakeTable."""

    def __init__(self, table: "FakeTable", manifest_table: Any | None = None):
        self._tables = {
            "analytics": table,
            "manifest": manifest_table or table,
        }

    def Table(self, name):  # noqa: N802 - boto3 resource method name
        return self._tables.get(name, self._tables["analytics"])


class ConditionalFailure(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeManifestTable:
    def __init__(self):
        self.items: dict[str, dict[str, Any]] = {}

    def put_item(
        self, *, Item, ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues
    ):  # noqa: N803, ARG002
        current = self.items.get(Item["chunk_key"])
        now = ExpressionAttributeValues[":now"]
        can_claim = (
            current is None
            or current.get("status") == "retryable"
            or (
                current.get("status") == "processing"
                and int(current.get("lease_expires_at", 0)) < now
            )
        )
        if not can_claim:
            raise ConditionalFailure()
        self.items[Item["chunk_key"]] = dict(Item)

    def get_item(self, *, Key):
        item = self.items.get(Key["chunk_key"])
        return {"Item": dict(item)} if item else {}

    def update_item(
        self,
        *,
        Key,
        UpdateExpression,
        ConditionExpression,
        ExpressionAttributeNames,
        ExpressionAttributeValues,
    ):  # noqa: N803, ARG002
        item = self.items.get(Key["chunk_key"])
        if (
            not item
            or item.get("status") != "processing"
            or item.get("lease_owner") != ExpressionAttributeValues[":owner"]
        ):
            raise ConditionalFailure()
        item["status"] = ExpressionAttributeValues[":status"]
        item["updated_at"] = ExpressionAttributeValues[":updated_at"]


class _StatusError(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class FakeServerlessOpenSearch:
    def __init__(self, *, raise_after_write=False, status_code=None, ensure_failures=0):
        self.raise_after_write = raise_after_write
        self.status_code = status_code
        self.ensure_failures = ensure_failures
        self.ensure_calls = 0
        self.events: list[str] = []
        self.indexed: list[dict[str, Any]] = []
        self.attempts = 0

    def ensure_indexes(self):
        self.events.append("ensure_indexes")
        self.ensure_calls += 1
        if self.ensure_calls <= self.ensure_failures:
            raise RuntimeError("index bootstrap failed")

    def find_by_chunk_key(self, index, chunk_key):  # noqa: ARG002
        for document in self.indexed:
            if document["metadata"].get("chunk_key") == chunk_key:
                return {"_id": document["doc_id"]}
        return None

    def index_document(self, *, index, doc_id, vector, text, metadata) -> None:
        self.events.append("index_document")
        self.attempts += 1
        if self.status_code is not None:
            raise _StatusError(self.status_code)
        self.indexed.append(
            {
                "index": index,
                "doc_id": f"generated-{self.attempts}",
                "vector": vector,
                "text": text,
                "metadata": metadata,
            }
        )
        if self.raise_after_write:
            raise RuntimeError("connection reset")


class FakeS3:
    def __init__(self, body: str):
        self._body = body.encode("utf-8")

    def get_object(self, Bucket, Key):  # noqa: N803 - boto3 kwarg names
        return {"Body": SimpleNamespace(read=lambda: self._body)}


def _settings(*, serverless=False):
    return SimpleNamespace(
        opensearch_kb_index="rag-kb",
        dynamodb_analytics_table="analytics",
        dynamodb_chunk_manifest_table="manifest" if serverless else None,
        deployment_mode="serverless" if serverless else "local",
        max_chunk_length=400,
        aws_region="us-east-1",
    )


def _pipeline(*, body="", bedrock=None, opensearch=None, table=None):
    table = table or FakeTable()
    return IndexingPipeline(
        settings=_settings(),
        bedrock_client=bedrock or FakeBedrock(),
        opensearch_client=opensearch or FakeOpenSearch(),
        s3_client=FakeS3(body),
        dynamodb_resource=FakeDynamoResource(table),
    )


# --------------------------------------------------------------------------- #
# Chunking bound (Requirement 9.2)                                            #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("n_words", [0, 1, 399, 400, 401, 1000, 2500])
def test_chunk_text_never_exceeds_bound(n_words):
    text = " ".join(f"w{i}" for i in range(n_words))
    chunks = chunk_text(text, max_tokens=400)
    assert all(count_tokens(c) <= 400 for c in chunks)
    assert sum(count_tokens(c) for c in chunks) == n_words


def test_chunk_text_hard_splits_single_huge_token():
    chunks = chunk_text("x" * 5000, max_tokens=400)
    assert chunks and all(count_tokens(c) <= 400 for c in chunks)


# --------------------------------------------------------------------------- #
# Idempotency skip (Requirement 9.4)                                          #
# --------------------------------------------------------------------------- #
def test_already_indexed_document_is_skipped(caplog):
    table = FakeTable(
        existing={
            ("documents/a.txt", "etag1"): {
                "doc_key": "documents/a.txt",
                "etag": "etag1",
                "status": "completed",
                "chunk_count": 1,
                "chunk_total": 1,
            }
        }
    )
    bedrock = FakeBedrock()
    os_client = FakeOpenSearch()
    p = _pipeline(body="hello world", bedrock=bedrock, opensearch=os_client, table=table)

    with caplog.at_level("INFO"):
        result = p.process_document("bucket", "documents/a.txt", "etag1")

    assert result["status"] == "skipped"
    # No embedding calls and no OpenSearch writes on the skip path.
    assert bedrock.calls == []
    assert os_client.indexed == []
    assert EVENT_DOCUMENT_SKIPPED in caplog.text


def test_legacy_document_is_skipped_without_reconciliation_marker(caplog):
    table = FakeTable(
        existing={
            ("documents/legacy.txt", "etag1"): {
                "doc_key": "documents/legacy.txt",
                "etag": "etag1",
                "s3_uri": "s3://bucket/documents/legacy.txt",
            }
        }
    )
    bedrock = FakeBedrock()
    os_client = FakeOpenSearch()
    p = _pipeline(body="legacy content", bedrock=bedrock, opensearch=os_client, table=table)

    with caplog.at_level("INFO"):
        result = p.process_document("bucket", "documents/legacy.txt", "etag1")

    assert result["status"] == "skipped"
    assert bedrock.calls == []
    assert os_client.indexed == []


def test_happy_path_indexes_all_chunks_and_records_analytics():
    body = " ".join(f"token{i}" for i in range(850))  # 3 chunks @ 400
    table = FakeTable()
    os_client = FakeOpenSearch()
    p = _pipeline(body=body, opensearch=os_client, table=table)

    result = p.process_document("bucket", "documents/a.txt", "etag1")

    assert result["status"] == "indexed"
    assert result["chunk_count"] == 3
    assert len(os_client.indexed) == 3
    assert all(d["index"] == "rag-kb" for d in os_client.indexed)
    # Analytics record contains all required fields (Req 9.5).
    assert len(table.puts) == 1
    rec = table.puts[0]
    assert rec["doc_key"] == "documents/a.txt"
    assert rec["s3_uri"] == "s3://bucket/documents/a.txt"
    assert rec["chunk_count"] == 3
    assert rec["indexed_at"].endswith("+00:00") or rec["indexed_at"].endswith("Z")


# --------------------------------------------------------------------------- #
# Per-chunk error isolation (design error table)                             #
# --------------------------------------------------------------------------- #
def test_embedding_failure_skips_only_that_chunk():
    body = " ".join(f"t{i}" for i in range(800))  # 2 chunks
    chunks = chunk_text(body, max_tokens=400)
    bedrock = FakeBedrock(fail_on={chunks[0]})
    os_client = FakeOpenSearch()
    p = _pipeline(body=body, bedrock=bedrock, opensearch=os_client)

    result = p.process_document("bucket", "documents/a.txt", "etag1")

    assert result["chunk_total"] == 2
    assert result["chunk_count"] == 1  # one chunk skipped, one indexed
    assert len(os_client.indexed) == 1


def test_opensearch_retry_once_then_succeeds():
    body = " ".join(f"t{i}" for i in range(10))  # 1 chunk
    os_client = FakeOpenSearch(fail_doc_ids={"documents/a.txt_chunk_0000": 1})
    p = _pipeline(body=body, opensearch=os_client)

    result = p.process_document("bucket", "documents/a.txt", "etag1")

    assert result["chunk_count"] == 1  # succeeded on the retry
    assert len(os_client.indexed) == 1


def test_opensearch_double_failure_skips_chunk():
    body = " ".join(f"t{i}" for i in range(10))  # 1 chunk
    os_client = FakeOpenSearch(fail_doc_ids={"documents/a.txt_chunk_0000": 2})
    p = _pipeline(body=body, opensearch=os_client)

    result = p.process_document("bucket", "documents/a.txt", "etag1")

    assert result["chunk_count"] == 0  # retried once, still failed, skipped
    assert os_client.indexed == []


def test_retry_classifier_retries_only_throttles_and_server_errors():
    for status in (400, 401, 404, 422, 499):
        error = RuntimeError(f"HTTP {status}")
        error.status_code = status
        assert not _is_retryable_opensearch_error(error)

    assert not _is_retryable_opensearch_error(RuntimeError("HTTP 422 validation error"))
    assert _is_retryable_opensearch_error(RuntimeError("HTTP 503 unavailable"))


def _serverless_pipeline(*, body, opensearch, analytics=None, manifest=None):
    analytics = analytics or FakeTable()
    manifest = manifest or FakeManifestTable()
    return (
        IndexingPipeline(
            settings=_settings(serverless=True),
            bedrock_client=FakeBedrock(),
            opensearch_client=opensearch,
            s3_client=FakeS3(body),
            dynamodb_resource=FakeDynamoResource(analytics, manifest),
        ),
        analytics,
        manifest,
    )


def test_serverless_initializes_indexes_before_first_write():
    opensearch = FakeServerlessOpenSearch()
    pipeline, _, _ = _serverless_pipeline(body="serverless chunk", opensearch=opensearch)

    result = pipeline.process_document("bucket", "documents/cloud.txt", "etag1")

    assert result["chunk_count"] == 1
    assert opensearch.ensure_calls == 1
    assert opensearch.events.index("ensure_indexes") < opensearch.events.index("index_document")


def test_serverless_initializes_once_for_multiple_chunks():
    opensearch = FakeServerlessOpenSearch()
    pipeline, _, _ = _serverless_pipeline(
        body=" ".join(f"token{i}" for i in range(850)), opensearch=opensearch
    )

    result = pipeline.process_document("bucket", "documents/cloud.txt", "etag1")

    assert result["chunk_count"] == 3
    assert opensearch.ensure_calls == 1


def test_serverless_retries_initialization_after_failure():
    opensearch = FakeServerlessOpenSearch(ensure_failures=1)
    pipeline, _, _ = _serverless_pipeline(body="serverless chunk", opensearch=opensearch)

    with pytest.raises(RuntimeError, match="index bootstrap failed"):
        _ = pipeline.opensearch
    _ = pipeline.opensearch

    assert opensearch.ensure_calls == 2


def test_local_pipeline_does_not_initialize_indexes_from_new_guard():
    opensearch = FakeOpenSearch()
    pipeline = _pipeline(body="local chunk", opensearch=opensearch)

    result = pipeline.process_document("bucket", "documents/local.txt", "etag1")

    assert result["chunk_count"] == 1
    assert opensearch.ensure_calls == 0


def test_serverless_uses_generated_ids_and_completes_manifest():
    pipeline, analytics, manifest = _serverless_pipeline(
        body="serverless chunk", opensearch=FakeServerlessOpenSearch()
    )

    result = pipeline.process_document("bucket", "documents/cloud.txt", "etag1")

    assert result["chunk_count"] == 1
    assert len(analytics.puts) == 1
    assert len(manifest.items) == 1
    assert next(iter(manifest.items.values()))["status"] == "completed"
    assert pipeline.opensearch.indexed[0]["doc_id"].startswith("generated-")


def test_legacy_event_reprocesses_through_manifest_and_replaces_analytics(monkeypatch):
    analytics = FakeTable(
        existing={
            ("documents/legacy.txt", "etag1"): {
                "doc_key": "documents/legacy.txt",
                "etag": "etag1",
                "s3_uri": "s3://bucket/documents/legacy.txt",
            }
        }
    )
    pipeline, _, manifest = _serverless_pipeline(
        body="legacy content", opensearch=FakeServerlessOpenSearch(), analytics=analytics
    )
    monkeypatch.setattr(indexing_handler, "IndexingPipeline", lambda: pipeline)

    result = indexing_handler.lambda_handler(
        {
            "Records": [
                {
                    "s3": {
                        "bucket": {"name": "bucket"},
                        "object": {"key": "documents/legacy.txt", "eTag": "etag1"},
                    }
                }
            ],
            "legacy_reconciliation": True,
        }
    )

    assert result["results"][0]["status"] == "indexed"
    assert analytics.deletes == []
    assert analytics.puts[-1]["status"] == "completed"
    assert analytics.puts[-1]["chunk_count"] == 1
    assert next(iter(manifest.items.values()))["status"] == "completed"
    assert pipeline.opensearch.indexed[0]["doc_id"].startswith("generated-")


def test_serverless_ambiguous_write_is_recovered_without_duplicate():
    opensearch = FakeServerlessOpenSearch(raise_after_write=True)
    pipeline, _, manifest = _serverless_pipeline(body="ambiguous", opensearch=opensearch)

    result = pipeline.process_document("bucket", "documents/cloud.txt", "etag1")

    assert result["chunk_count"] == 1
    assert opensearch.attempts == 1
    assert len(opensearch.indexed) == 1
    assert next(iter(manifest.items.values()))["status"] == "completed"


def test_serverless_deterministic_422_is_not_retried():
    opensearch = FakeServerlessOpenSearch(status_code=422)
    pipeline, _, manifest = _serverless_pipeline(body="invalid", opensearch=opensearch)

    result = pipeline.process_document("bucket", "documents/cloud.txt", "etag1")

    assert result["chunk_count"] == 0
    assert opensearch.attempts == 1
    assert next(iter(manifest.items.values()))["status"] == "retryable"


def test_manifest_lease_fences_completed_rows_and_stale_owner_updates():
    manifest = FakeManifestTable()
    pipeline, _, _ = _serverless_pipeline(
        body="", opensearch=FakeServerlessOpenSearch(), manifest=manifest
    )
    manifest.items["completed"] = {
        "chunk_key": "completed",
        "status": "completed",
        "lease_owner": "old-owner",
        "lease_expires_at": 0,
    }

    assert pipeline._claim_chunk("completed", "doc", "etag", 0) == "completed"

    assert pipeline._claim_chunk("stale", "doc", "etag", 0) == "acquired"
    manifest.items["stale"]["lease_expires_at"] = 0
    other = IndexingPipeline(
        settings=_settings(serverless=True),
        bedrock_client=FakeBedrock(),
        opensearch_client=FakeServerlessOpenSearch(),
        s3_client=FakeS3(""),
        dynamodb_resource=FakeDynamoResource(FakeTable(), manifest),
    )
    assert other._claim_chunk("stale", "doc", "etag", 0) == "acquired"
    with pytest.raises(ConditionalFailure):
        pipeline._mark_chunk("stale", "completed")

    event = {"Records": [{"not_s3": True}]}
    out = lambda_handler(event, None)
    assert out["processed"] == 1
    assert out["results"][0]["status"] == "error"
