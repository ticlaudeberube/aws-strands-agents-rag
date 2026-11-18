"""Offline safety tests for the dev cloud-cache removal utility."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.remove_serverless_cache_records import (
    PROTECTED_QUESTION,
    TARGET_RECORDS,
    main,
    preview_plan,
    remove_records,
)


class _FakeRawOpenSearch:
    def __init__(self, documents: dict[str, str]) -> None:
        self.documents = documents
        self.get_calls: list[tuple[str, str]] = []
        self.delete_calls: list[tuple[str, str]] = []

    def get(self, *, index: str, id: str) -> dict[str, Any]:
        self.get_calls.append((index, id))
        if id not in self.documents:
            return {"_id": id, "found": False}
        return {"_id": id, "found": True, "_source": {"question": self.documents[id]}}

    def delete(self, *, index: str, id: str) -> dict[str, str]:
        self.delete_calls.append((index, id))
        return {"_id": id, "result": "deleted"}


class _FakeClient:
    cache_index = "rag-cache"

    def __init__(self, documents: dict[str, str]) -> None:
        self.client = _FakeRawOpenSearch(documents)


def _matching_documents() -> dict[str, str]:
    return {record.id: record.question for record in TARGET_RECORDS}


def test_default_preview_is_offline_and_excludes_valid_record() -> None:
    report = preview_plan()

    assert report["status"] == "preview"
    assert [result["id"] for result in report["results"]] == [
        record.id for record in TARGET_RECORDS
    ]
    assert PROTECTED_QUESTION not in [result["question"] for result in report["results"]]


def test_verified_deletion_only_targets_exact_records() -> None:
    client = _FakeClient(_matching_documents())

    report = remove_records(client, delete=True)

    assert report["status"] == "deleted"
    assert client.client.get_calls == [("rag-cache", record.id) for record in TARGET_RECORDS]
    assert client.client.delete_calls == [("rag-cache", record.id) for record in TARGET_RECORDS]
    assert all(result["status"] == "deleted" for result in report["results"])
    assert all(record.id != "valid-milvus-id" for record in TARGET_RECORDS)


def test_question_mismatch_blocks_all_deletes() -> None:
    documents = _matching_documents()
    documents[TARGET_RECORDS[0].id] = "What is Milvus?"
    client = _FakeClient(documents)

    report = remove_records(client, delete=True)

    assert report["status"] == "blocked"
    assert report["results"][0]["reason"] == "protected_question"
    assert report["results"][1]["status"] == "verified"
    assert client.client.delete_calls == []


def test_id_mismatch_blocks_all_deletes() -> None:
    client = _FakeClient(_matching_documents())
    original_get = client.client.get

    def mismatched_get(*, index: str, id: str) -> dict[str, Any]:
        result = original_get(index=index, id=id)
        if id == TARGET_RECORDS[1].id:
            result["_id"] = "a-different-id"
        return result

    client.client.get = mismatched_get  # type: ignore[method-assign]

    report = remove_records(client, delete=True)

    assert report["status"] == "blocked"
    assert report["results"][1]["reason"] == "id_mismatch"
    assert client.client.delete_calls == []


def test_delete_requires_confirmation_and_explicit_dev(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as missing_confirmation:
        main(["--delete", "--stage", "dev"])
    assert missing_confirmation.value.code == 2
    assert "--confirm-delete" in capsys.readouterr().err

    with pytest.raises(SystemExit) as wrong_stage:
        main(["--delete", "--stage", "prod", "--confirm-delete"])
    assert wrong_stage.value.code == 2
    assert "--stage dev" in capsys.readouterr().err


def test_valid_question_is_never_a_target() -> None:
    assert all(record.question != PROTECTED_QUESTION for record in TARGET_RECORDS)
    assert all(record.id != "1%3A0%3Avalid-milvus" for record in TARGET_RECORDS)


def test_incomplete_success_response_blocks_all_deletes() -> None:
    client = _FakeClient(_matching_documents())

    def incomplete_get(*, index: str, id: str) -> dict[str, Any]:
        return {"_id": id, "_source": {"question": client.client.documents[id]}}

    client.client.get = incomplete_get  # type: ignore[method-assign]

    report = remove_records(client, delete=True)

    assert report["status"] == "blocked"
    assert all(result["reason"] == "incomplete_response" for result in report["results"])
    assert client.client.delete_calls == []
