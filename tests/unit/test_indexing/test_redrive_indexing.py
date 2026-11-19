"""Tests for dry-run and approval gates in the indexing recovery utility."""

from __future__ import annotations

import json

import pytest

import scripts.redrive_indexing as redrive_indexing
from scripts.redrive_indexing import main, redrive, select_candidates, select_legacy_candidates


class _Table:
    def __init__(self, items):
        self.items = items
        self.calls: list[dict[str, object]] = []
        self.deletes = []

    def scan(self, **kwargs):
        self.calls.append(kwargs)
        return {"Items": self.items}

    def delete_item(self, **kwargs):
        self.deletes.append(kwargs)


class _Lambda:
    def __init__(self, error: Exception | None = None):
        self.calls: list[dict[str, object]] = []
        self.error = error

    def invoke(self, **kwargs):
        if self.error:
            raise self.error
        self.calls.append(kwargs)


def _legacy_item(**overrides):
    item = {
        "doc_key": "documents/legacy.txt",
        "etag": "etag-1",
        "s3_uri": "s3://source-bucket/documents/legacy.txt",
    }
    item.update(overrides)
    return item


def test_select_candidates_keeps_zero_and_partial_rows():
    table = _Table(
        [
            {"doc_key": "a", "status": "completed", "chunk_count": 0, "chunk_total": 2},
            {"doc_key": "b", "status": "completed", "chunk_count": 2, "chunk_total": 2},
        ]
    )

    assert [item["doc_key"] for item in select_candidates(table, 10)] == ["a"]


def test_redrive_only_invokes_selected_records():
    client = _Lambda()
    count = redrive(
        [{"s3_uri": "s3://bucket/documents/a.txt", "etag": "e1"}],
        lambda_client=client,
        function_name="strands-rag-dev-indexing",
    )

    assert count == 1
    assert client.calls[0]["InvocationType"] == "Event"


def test_select_candidates_excludes_legacy_rows_without_current_fields():
    table = _Table(
        [
            {"doc_key": "legacy", "etag": "e1", "s3_uri": "s3://bucket/legacy.txt"},
            {
                "doc_key": "partial",
                "etag": "e2",
                "s3_uri": "s3://bucket/partial.txt",
                "status": "incomplete",
                "chunk_count": 0,
                "chunk_total": 1,
            },
        ]
    )

    assert [item["doc_key"] for item in select_candidates(table, 10)] == ["partial"]


@pytest.mark.parametrize("field", ["status", "chunk_count", "chunk_total"])
def test_select_candidates_excludes_nullable_legacy_fields(field):
    item = {
        "doc_key": "legacy",
        "etag": "e1",
        "s3_uri": "s3://bucket/legacy.txt",
        "status": "incomplete",
        "chunk_count": 0,
        "chunk_total": 1,
    }
    item[field] = None

    assert select_candidates(_Table([item]), 10) == []


def test_select_legacy_candidates_requires_identity_and_unambiguous_s3_reference():
    table = _Table(
        [
            _legacy_item(),
            _legacy_item(s3_uri="s3://source-bucket/other-key.txt"),
            _legacy_item(doc_key="documents/other-key.txt"),
            _legacy_item(doc_key="", s3_uri="s3://source-bucket/empty-key.txt"),
            _legacy_item(etag="", s3_uri="s3://source-bucket/empty-etag.txt"),
            _legacy_item(s3_uri=""),
            _legacy_item(s3_uri="not-s3://source-bucket/file.txt"),
            _legacy_item(s3_uri="s3://source-bucket"),
            _legacy_item(s3_uri="s3://source-bucket/file.txt?versionId=1"),
            {"doc_key": "missing-uri", "etag": "etag-2"},
            {
                **_legacy_item(),
                "status": "incomplete",
                "chunk_count": 0,
                "chunk_total": 1,
            },
        ]
    )

    assert [item["doc_key"] for item in select_legacy_candidates(table, 10)] == [
        "documents/legacy.txt"
    ]


def test_select_legacy_candidates_rejects_doc_key_s3_key_mismatch():
    table = _Table(
        [
            _legacy_item(s3_uri="s3://source-bucket/other-key.txt"),
            _legacy_item(doc_key="documents/other-key.txt"),
        ]
    )

    assert select_legacy_candidates(table, 10) == []


def test_select_legacy_candidates_is_bounded():
    table = _Table(
        [
            _legacy_item(
                doc_key=f"documents/{index}.txt",
                s3_uri=f"s3://source-bucket/documents/{index}.txt",
            )
            for index in range(10)
        ]
    )

    selected = select_legacy_candidates(table, 3)

    assert len(selected) == 3
    assert table.calls[0]["Limit"] == 3


def test_legacy_event_uses_original_s3_shape_without_document_content():
    client = _Lambda()
    redrive(
        [_legacy_item()],
        lambda_client=client,
        function_name="strands-rag-dev-indexing",
        legacy_reconciliation=True,
    )

    payload = json.loads(client.calls[0]["Payload"])
    assert payload == {
        "Records": [
            {
                "s3": {
                    "bucket": {"name": "source-bucket"},
                    "object": {"key": "documents/legacy.txt", "eTag": "etag-1"},
                }
            }
        ],
        "legacy_reconciliation": True,
    }
    assert "document contents" not in json.dumps(payload)


def test_legacy_dry_run_does_not_invoke_lambda(monkeypatch, capsys):
    table = _Table([_legacy_item()])
    client = _Lambda()
    monkeypatch.setattr(redrive_indexing, "_load_clients", lambda region, name: (table, client))

    assert (
        main(["--reconcile-legacy", "--stage", "dev", "--region", "us-east-1", "--limit", "1"]) == 0
    )

    assert client.calls == []
    assert table.deletes == []
    assert json.loads(capsys.readouterr().out) == {"dry_run": True, "selected": 1}


@pytest.mark.parametrize("stage", ["dev", "staging", "prod"])
def test_legacy_mode_derives_each_supported_stage(monkeypatch, stage):
    calls = []
    table = _Table([])
    monkeypatch.setattr(
        redrive_indexing,
        "_load_clients",
        lambda region, name: calls.append((region, name)) or (table, _Lambda()),
    )

    assert main(["--reconcile-legacy", "--stage", stage, "--limit", "1"]) == 0
    assert calls == [("us-east-1", f"strands-rag-{stage}-analytics")]


def test_legacy_mode_rejects_unknown_stage(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--reconcile-legacy", "--stage", "qa", "--limit", "1"])

    assert exc_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_legacy_write_requires_backup_attestation_and_distinct_approval(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--write",
                "--approve",
                "RECONCILE_LEGACY_INDEXING:dev",
            ]
        )
    assert exc_info.value.code == 2
    assert "--analytics-backup-attested" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--write",
                "--analytics-backup-attested",
                "--approve",
                "REDRIVE_INDEXING:dev",
            ]
        )
    assert exc_info.value.code == 2
    assert "RECONCILE_LEGACY_INDEXING:dev" in capsys.readouterr().err


def test_legacy_write_rejects_region_and_target_overrides(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--region",
                "us-west-2",
                "--limit",
                "1",
            ]
        )
    assert exc_info.value.code == 2
    assert "us-east-1" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--table-name",
                "other-table",
            ]
        )
    assert exc_info.value.code == 2
    assert "stage-bound" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--function-name",
                "other-function",
            ]
        )
    assert exc_info.value.code == 2
    assert "stage-bound" in capsys.readouterr().err


def test_legacy_write_invokes_only_after_all_gates(monkeypatch, capsys):
    table = _Table([_legacy_item()])
    client = _Lambda()
    monkeypatch.setattr(redrive_indexing, "_load_clients", lambda region, name: (table, client))

    assert (
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--region",
                "us-east-1",
                "--limit",
                "1",
                "--analytics-backup-attested",
                "--write",
                "--approve",
                "RECONCILE_LEGACY_INDEXING:dev",
            ]
        )
        == 0
    )

    assert len(client.calls) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "redriven": 1,
        "deletions": 0,
    }


def test_write_rejects_target_overrides_and_requires_stage_bound_approval(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--write",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--approve",
                "REDRIVE_INDEXING:dev",
                "--table-name",
                "strands-rag-prod-analytics",
            ]
        )
    assert exc_info.value.code == 2
    assert "read-only dry-run overrides" in capsys.readouterr().err


def test_write_rejects_unbound_approval(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--write", "--stage", "dev", "--limit", "1", "--approve", "REDRIVE_INDEXING"])
    assert exc_info.value.code == 2
    assert "REDRIVE_INDEXING:dev" in capsys.readouterr().err


def test_write_requires_stage_and_approval(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--write", "--limit", "1"])
    assert exc_info.value.code == 2
    assert "--stage is required" in capsys.readouterr().err


def test_write_error_output_is_sanitized(monkeypatch, capsys):
    table = _Table([_legacy_item()])
    client = _Lambda(RuntimeError("failed for s3://secret-bucket/private/document.txt"))
    monkeypatch.setattr(redrive_indexing, "_load_clients", lambda region, name: (table, client))

    assert (
        main(
            [
                "--reconcile-legacy",
                "--stage",
                "dev",
                "--limit",
                "1",
                "--analytics-backup-attested",
                "--write",
                "--approve",
                "RECONCILE_LEGACY_INDEXING:dev",
            ]
        )
        == 2
    )

    captured = capsys.readouterr()
    assert "secret-bucket" not in captured.out + captured.err
    assert "private/document.txt" not in captured.out + captured.err
    assert "RuntimeError" in captured.err
