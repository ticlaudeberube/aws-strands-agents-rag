#!/usr/bin/env python
"""Preview or remove two malformed records from the dev cloud cache.

The default command is an offline preview of the fixed target list. Cloud
inspection is read-only and requires ``--check --stage dev``. Deletion requires
both ``--delete`` and ``--confirm-delete --stage dev``; every target is fetched
and matched by exact ID and question before any delete request is sent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

EXPECTED_STAGE = "dev"
EXPECTED_REGION = "us-east-1"
EXPECTED_CACHE_INDEX = "rag-cache"
PROTECTED_QUESTION = "What is Milvus?"
_AOSS_HOST_SUFFIX = ".aoss.amazonaws.com"


@dataclass(frozen=True)
class CacheRecord:
    """One exact cloud-cache record allowed by this maintenance script."""

    id: str
    question: str


TARGET_RECORDS = (
    CacheRecord("1%3A0%3AJt2l76EBANb-N6bUNfR2", "What is Milvue"),
    CacheRecord(
        "1%3A0%3Asbsa8KEBZzDwynh0-llt",
        "Is there anuthing I shoudl know about Milvus vector database",
    ),
)


def preview_plan() -> dict[str, Any]:
    """Return the fixed plan without loading settings or contacting AWS."""
    return {
        "status": "preview",
        "mode": "offline",
        "index": EXPECTED_CACHE_INDEX,
        "stage": EXPECTED_STAGE,
        "results": [
            {
                **asdict(record),
                "status": "planned",
                "action": "verify_exact_id_and_question_then_delete",
            }
            for record in TARGET_RECORDS
        ],
    }


def _configured_stage(settings: Any) -> str | None:
    """Read the existing optional stage convention used by cloud operators."""
    return getattr(settings, "stage", None) or os.getenv("STAGE") or os.getenv("STRANDS_RAG_STAGE")


def _validate_cloud_settings(settings: Any, stage: str) -> None:
    """Reject every target other than the configured dev AOSS cache."""
    if stage != EXPECTED_STAGE:
        raise ValueError("deletion and cloud checks require --stage dev")
    if getattr(settings, "deployment_mode", None) != "serverless":
        raise ValueError("DEPLOYMENT_MODE=serverless is required for the cloud cache")
    configured_stage = _configured_stage(settings)
    if configured_stage is not None and configured_stage != EXPECTED_STAGE:
        raise ValueError("configured stage is not dev")
    if getattr(settings, "aws_region", None) != EXPECTED_REGION:
        raise ValueError("AWS_REGION must be us-east-1")
    if getattr(settings, "opensearch_cache_index", None) != EXPECTED_CACHE_INDEX:
        raise ValueError("OPENSEARCH_CACHE_INDEX must be rag-cache")

    endpoint = getattr(settings, "opensearch_endpoint", None)
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        raise ValueError("OPENSEARCH_ENDPOINT must be an HTTPS AOSS endpoint")
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("OPENSEARCH_ENDPOINT is malformed") from exc
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or not hostname
        or not hostname.endswith(f".{EXPECTED_REGION}{_AOSS_HOST_SUFFIX}")
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("OPENSEARCH_ENDPOINT must be a us-east-1 AOSS collection endpoint")


def _raw_client(client: Any) -> Any:
    """Return the underlying OpenSearch client after checking the fixed index."""
    if getattr(client, "cache_index", EXPECTED_CACHE_INDEX) != EXPECTED_CACHE_INDEX:
        raise ValueError("client cache index is not the fixed rag-cache target")
    raw = getattr(client, "client", None)
    if raw is None or not callable(getattr(raw, "get", None)):
        raise ValueError("OpenSearch client does not provide the required read operation")
    return raw


def verify_targets(client: Any) -> list[dict[str, Any]]:
    """Read and exact-match all targets, without making any mutation request."""
    raw = _raw_client(client)
    results: list[dict[str, Any]] = []
    for record in TARGET_RECORDS:
        result: dict[str, Any] = {**asdict(record), "status": "error"}
        try:
            response = raw.get(index=EXPECTED_CACHE_INDEX, id=record.id)
        except Exception as exc:  # noqa: BLE001 - report only safe exception metadata
            result.update({"status": "lookup_failed", "error_type": type(exc).__name__})
            results.append(result)
            continue

        if not isinstance(response, dict):
            result.update({"status": "mismatch", "reason": "incomplete_response"})
            results.append(result)
            continue
        if response.get("found") is not True:
            if response.get("found") is False:
                result["status"] = "missing"
            else:
                result.update({"status": "mismatch", "reason": "incomplete_response"})
            results.append(result)
            continue
        if response.get("_id") != record.id:
            result.update({"status": "mismatch", "reason": "id_mismatch"})
            results.append(result)
            continue

        source = response.get("_source")
        stored_question = source.get("question") if isinstance(source, dict) else None
        if stored_question == PROTECTED_QUESTION:
            result.update({"status": "mismatch", "reason": "protected_question"})
        elif stored_question != record.question:
            result.update({"status": "mismatch", "reason": "question_mismatch"})
        else:
            result["status"] = "verified"
        results.append(result)
    return results


def remove_records(client: Any, *, delete: bool = False) -> dict[str, Any]:
    """Verify all fixed records, then optionally delete only verified records."""
    results = verify_targets(client)
    if any(result.get("status") != "verified" for result in results):
        return {
            "status": "blocked",
            "index": EXPECTED_CACHE_INDEX,
            "stage": EXPECTED_STAGE,
            "results": results,
        }
    if not delete:
        return {
            "status": "preview",
            "index": EXPECTED_CACHE_INDEX,
            "stage": EXPECTED_STAGE,
            "results": results,
        }

    raw = _raw_client(client)
    for result in results:
        try:
            response = raw.delete(index=EXPECTED_CACHE_INDEX, id=result["id"])
            if (
                not isinstance(response, dict)
                or response.get("_id") != result["id"]
                or response.get("result") != "deleted"
            ):
                result.update({"status": "delete_failed", "reason": "unexpected_response"})
            else:
                result["status"] = "deleted"
        except Exception as exc:  # noqa: BLE001 - report only safe exception metadata
            result.update({"status": "delete_failed", "error_type": type(exc).__name__})

    status = (
        "deleted"
        if all(result.get("status") == "deleted" for result in results)
        else "partial_failure"
    )
    return {
        "status": status,
        "index": EXPECTED_CACHE_INDEX,
        "stage": EXPECTED_STAGE,
        "results": results,
    }


def _build_client(settings: Any) -> Any:
    """Build the production client using the repository's SigV4 settings path."""
    from src.tools.opensearch_client import OpenSearchClient

    return OpenSearchClient(settings=settings)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview or remove the two fixed malformed dev rag-cache records."
    )
    parser.add_argument(
        "--stage",
        choices=("dev", "staging", "prod"),
        help="Required as --stage dev for any cloud check or deletion.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read and verify the records in the dev cloud cache without deleting them.",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Delete only after both records pass exact ID and question verification.",
    )
    parser.add_argument(
        "--confirm-delete",
        action="store_true",
        help="Explicitly confirm the dev-only deletion requested by --delete.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the offline preview, read-only check, or explicitly confirmed deletion."""
    parser = _parser()
    args = parser.parse_args(argv)

    if args.check and args.delete:
        parser.error("--check and --delete are mutually exclusive")
    if args.confirm_delete and not args.delete:
        parser.error("--confirm-delete requires --delete")
    if args.delete:
        if args.stage != EXPECTED_STAGE:
            parser.error("--delete requires the explicit target --stage dev")
        if not args.confirm_delete:
            parser.error("--delete requires --confirm-delete")
    elif args.check:
        if args.stage != EXPECTED_STAGE:
            parser.error("--check requires the explicit target --stage dev")
    elif args.stage or args.confirm_delete:
        parser.error("use --stage dev only with --check or --delete")

    if not args.check and not args.delete:
        print(json.dumps(preview_plan(), indent=2))
        return 0

    try:
        # Settings intentionally has safe local defaults, so load the repository
        # dotenv file before resolving the documented cloud configuration.
        load_dotenv(dotenv_path=_REPO_ROOT / ".env", override=False)
        from src.config.settings import get_settings

        settings = get_settings()
        _validate_cloud_settings(settings, args.stage)
        report = remove_records(_build_client(settings), delete=args.delete)
    except Exception as exc:  # noqa: BLE001 - keep operator output metadata-only
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                }
            ),
            file=sys.stderr,
        )
        return 2

    print(json.dumps(report, indent=2))
    return 0 if report["status"] in {"preview", "deleted"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
