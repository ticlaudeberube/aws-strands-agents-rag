#!/usr/bin/env python
"""Approval-gated recovery for incomplete serverless indexing records.

The default operation is a bounded, read-only dry run. Write mode asynchronously
re-drives only selected S3 records through the stage's indexing Lambda. It never
deletes analytics, manifest, or OpenSearch data.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, cast
from urllib.parse import urlparse

_MAX_SELECTION = 100
_APPROVAL_PREFIX = "REDRIVE_INDEXING"
_LEGACY_APPROVAL_PREFIX = "RECONCILE_LEGACY_INDEXING"
_SUPPORTED_STAGES = ("dev", "staging", "prod")
_REQUIRED_REGION = "us-east-1"
_CURRENT_FIELDS = ("status", "chunk_count", "chunk_total")
_LEGACY_RECONCILIATION_MARKER = "legacy_reconciliation"


def _approval_token(stage: str) -> str:
    """Return the approval value bound to the derived stage targets."""
    return f"{_APPROVAL_PREFIX}:{stage}"


def _legacy_approval_token(stage: str) -> str:
    """Return the distinct approval value for legacy reconciliation writes."""
    return f"{_LEGACY_APPROVAL_PREFIX}:{stage}"


def _is_retryable_record(item: dict[str, Any]) -> bool:
    """Return true for partial or explicitly incomplete current analytics rows."""
    # Legacy rows lack the fields needed to prove that the normal handler will
    # reprocess them. Exclude them from the approved path until manually
    # reconciled rather than selecting a no-op redrive.
    if any(field not in item or item[field] is None for field in _CURRENT_FIELDS):
        return False
    if item.get("status") != "completed":
        return True
    try:
        total = int(item.get("chunk_total", 0))
        count = int(item.get("chunk_count", 0))
    except (TypeError, ValueError):
        return False
    return total > 0 and count < total


def _has_legacy_fields(item: dict[str, Any]) -> bool:
    """Return true when an analytics row predates one or more current fields."""
    return any(field not in item or item[field] is None for field in _CURRENT_FIELDS)


def _valid_legacy_identity(item: dict[str, Any]) -> bool:
    """Require the identifiers needed to retry a legacy analytics row safely."""
    doc_key = item.get("doc_key")
    etag = item.get("etag")
    return (
        isinstance(doc_key, str)
        and bool(doc_key.strip())
        and isinstance(etag, str)
        and bool(etag.strip())
    )


def _s3_parts(item: dict[str, Any]) -> tuple[str, str, str] | None:
    """Return validated bucket, key, and etag values without reading S3."""
    uri = item.get("s3_uri")
    etag = item.get("etag")
    if not isinstance(uri, str) or not uri.strip() or not isinstance(etag, str):
        return None
    try:
        parsed = urlparse(uri)
        # Credentials, ports, query strings, fragments, and parameters make the
        # source ambiguous for a Lambda S3 event and are intentionally rejected.
        if (
            parsed.scheme != "s3"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.params
            or parsed.port is not None
        ):
            return None
        bucket = parsed.hostname
    except ValueError:
        return None
    key = parsed.path.lstrip("/")
    if (
        not bucket
        or not key
        or bucket != parsed.netloc
        or re.search(r"\s", bucket)
        or not etag.strip()
    ):
        return None
    return bucket, key, etag


def _s3_record(item: dict[str, Any]) -> dict[str, Any]:
    """Build the minimal S3 event record accepted by the indexing Lambda."""
    parts = _s3_parts(item)
    if parts is None:
        raise ValueError("analytics record has an unusable S3 reference")
    bucket, key, etag = parts
    return {
        "s3": {
            "bucket": {"name": bucket},
            "object": {"key": key, "eTag": etag},
        }
    }


def select_candidates(table: Any, limit: int) -> list[dict[str, Any]]:
    """Scan at most a bounded number of retryable current-format records."""
    candidates: list[dict[str, Any]] = []
    scan_kwargs = {
        "ProjectionExpression": "doc_key, etag, s3_uri, chunk_count, chunk_total, #status",
        "ExpressionAttributeNames": {"#status": "status"},
        "Limit": limit,
    }
    response = table.scan(**scan_kwargs)
    while True:
        for item in response.get("Items", []):
            if _is_retryable_record(item):
                candidates.append(item)
                if len(candidates) >= limit:
                    return candidates
        key = response.get("LastEvaluatedKey")
        if not key:
            return candidates
        response = table.scan(ExclusiveStartKey=key, **scan_kwargs)


def select_legacy_candidates(table: Any, limit: int) -> list[dict[str, Any]]:
    """Select only safely retryable legacy rows, without resolving or reading S3."""
    candidates: list[dict[str, Any]] = []
    scan_kwargs = {
        "ProjectionExpression": "doc_key, etag, s3_uri, chunk_count, chunk_total, #status",
        "ExpressionAttributeNames": {"#status": "status"},
        "Limit": limit,
    }
    response = table.scan(**scan_kwargs)
    while True:
        for item in response.get("Items", []):
            s3_parts = _s3_parts(item)
            if (
                _has_legacy_fields(item)
                and _valid_legacy_identity(item)
                and s3_parts is not None
                and s3_parts[1] == item["doc_key"]
            ):
                candidates.append(item)
                if len(candidates) >= limit:
                    return candidates
        key = response.get("LastEvaluatedKey")
        if not key:
            return candidates
        response = table.scan(ExclusiveStartKey=key, **scan_kwargs)


def _load_clients(region: str, table_name: str) -> tuple[Any, Any]:
    try:
        import boto3
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("boto3 is required for the recovery utility") from exc
    resource = boto3.resource("dynamodb", region_name=region)
    return resource.Table(table_name), boto3.client("lambda", region_name=region)


def redrive(
    candidates: list[dict[str, Any]],
    *,
    lambda_client: Any,
    function_name: str,
    legacy_reconciliation: bool = False,
) -> int:
    """Invoke the indexing Lambda asynchronously for each approved candidate."""
    for item in candidates:
        event: dict[str, Any] = {"Records": [_s3_record(item)]}
        if legacy_reconciliation:
            event[_LEGACY_RECONCILIATION_MARKER] = True
        lambda_client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps(event).encode("utf-8"),
        )
    return len(candidates)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dry-run or approve bounded indexing recovery.")
    parser.add_argument("--stage", choices=_SUPPORTED_STAGES)
    parser.add_argument("--region", default=_REQUIRED_REGION)
    parser.add_argument("--table-name")
    parser.add_argument("--function-name")
    parser.add_argument(
        "--limit", type=int, required=True, help="Maximum records to select (1-100)."
    )
    parser.add_argument("--write", action="store_true", help="Perform approved Lambda re-drive.")
    parser.add_argument(
        "--reconcile-legacy",
        action="store_true",
        help="Select legacy analytics rows with valid original S3 references.",
    )
    parser.add_argument(
        "--analytics-backup-attested",
        action="store_true",
        help="Attest that a point-in-time analytics backup was recorded before writing.",
    )
    parser.add_argument(
        "--approve",
        help="Required in write mode: a stage-bound recovery approval token.",
    )
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not 1 <= args.limit <= _MAX_SELECTION:
        parser.error(f"--limit must be between 1 and {_MAX_SELECTION}")
    if args.reconcile_legacy:
        if not args.stage:
            parser.error("--stage is required with --reconcile-legacy")
        if args.region != _REQUIRED_REGION:
            parser.error("--reconcile-legacy is restricted to --region us-east-1")
        if args.table_name or args.function_name:
            parser.error("legacy reconciliation derives its stage-bound targets")
        if args.write:
            if not args.analytics_backup_attested:
                parser.error("--analytics-backup-attested is required with legacy --write")
            expected_approval = _legacy_approval_token(args.stage)
            if args.approve != expected_approval:
                parser.error(f"--approve {expected_approval} is required with legacy --write")
        return
    if args.write:
        if not args.stage:
            parser.error("--stage is required with --write")
        if args.table_name or args.function_name:
            parser.error("--table-name and --function-name are read-only dry-run overrides")
        expected_approval = _approval_token(args.stage)
        if args.approve != expected_approval:
            parser.error(f"--approve {expected_approval} is required with --write")


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)

    table_name: str
    function_name: str
    if args.reconcile_legacy:
        table_name = f"strands-rag-{args.stage}-analytics"
        function_name = f"strands-rag-{args.stage}-indexing"
    else:
        table_name = cast(
            str,
            args.table_name or (f"strands-rag-{args.stage}-analytics" if args.stage else None),
        )
        if not table_name:
            parser.error("--table-name is required for a dry run without --stage")
        function_name = args.function_name or f"strands-rag-{args.stage}-indexing"

    try:
        table, lambda_client = _load_clients(args.region, table_name)
        candidates = (
            select_legacy_candidates(table, args.limit)
            if args.reconcile_legacy
            else select_candidates(table, args.limit)
        )
        print(json.dumps({"dry_run": not args.write, "selected": len(candidates)}))
        if not args.write:
            return 0
        count = redrive(
            candidates,
            lambda_client=lambda_client,
            function_name=function_name,
            legacy_reconciliation=args.reconcile_legacy,
        )
        print(json.dumps({"redriven": count, "deletions": 0}))
        return 0
    except Exception as exc:  # noqa: BLE001 - sanitized operator-facing CLI error
        print(json.dumps({"error": type(exc).__name__}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
