#!/usr/bin/env python
"""Validate local cache-prime input or delegate an approved write to Lambda.

The default command is a no-network dry run. Approved writes use the AWS
control plane to invoke the dev-only VPC Lambda; this laptop utility never
constructs a private AOSS client for a write.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

logger = logging.getLogger("prime_serverless_cache")
_AOSS_HOST_SUFFIX = ".aoss.amazonaws.com"
_MAX_LIMIT = 100
_PRODUCTION_EMBEDDING_MODEL = "amazon.titan-embed-text-v1"
_EXPECTED_SOURCE_DIM = 1536
_EXPECTED_TARGET_DIM = 768
_EXPECTED_SOURCE_SELECTOR = "responses_with_sources"
_EXPECTED_REGION = "us-east-1"
_DEFAULT_SOURCE = _REPO_ROOT / "data" / "responses_with_sources.json"


def assert_serverless_endpoint(endpoint: str | None) -> str:
    """Return an AOSS hostname or reject local, plain-HTTP, and unset targets."""
    if not endpoint or not endpoint.startswith("https://"):
        raise ValueError("a private HTTPS OpenSearch Serverless endpoint is required")
    host = endpoint[len("https://") :].rstrip("/")
    if not host.endswith(_AOSS_HOST_SUFFIX):
        raise ValueError("the configured endpoint is not an OpenSearch Serverless collection")
    return host


def logical_cache_key(question: str) -> str:
    """Return the production client's deterministic cache identity."""
    from src.tools.opensearch_client import logical_cache_key as production_key

    return production_key(question)


def _safe_sources(value: Any) -> list[dict[str, Any]] | None:
    """Accept only JSON-safe lists of object-shaped source metadata."""
    if not isinstance(value, list):
        return None
    sources: list[dict[str, Any]] = []
    for source in value:
        if not isinstance(source, dict):
            return None
        try:
            json.dumps(source, allow_nan=False)
        except (TypeError, ValueError):
            return None
        sources.append(dict(source))
    return sources


def select_questions(rows: Any, limit: int = _MAX_LIMIT) -> list[dict[str, Any]]:
    """Validate, bound, and logically deduplicate Q&A rows without logging content."""
    safe_limit = max(1, min(int(limit), _MAX_LIMIT))
    if not isinstance(rows, list):
        raise ValueError("the Q&A source must contain a qa_pairs list")

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if len(selected) >= safe_limit:
            break
        if not isinstance(row, dict):
            continue
        question = row.get("question")
        answer = row.get("answer")
        sources = _safe_sources(row.get("sources"))
        if not isinstance(question, str) or not isinstance(answer, str):
            continue
        question = question.strip()
        answer = answer.strip()
        if not question or not answer or "\x00" in question or "\x00" in answer:
            continue
        if len(question) > 2000 or len(answer) > 200000 or sources is None:
            continue
        key = logical_cache_key(question)
        if key in seen:
            continue
        seen.add(key)
        selected.append({"question": question, "answer": answer, "sources": sources})
    return selected


def load_questions(path: Path, limit: int = _MAX_LIMIT) -> list[dict[str, Any]]:
    """Load and validate a top-level ``{"qa_pairs": [...]}`` source file."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("unable to read the approved Q&A source") from exc
    if not isinstance(payload, dict):
        raise ValueError("the Q&A source must be a JSON object")
    return select_questions(payload.get("qa_pairs"), limit)


def embedding_configuration(settings: Any) -> tuple[str, int, int]:
    """Validate and return the production Titan/projection configuration."""
    if getattr(settings, "deployment_mode", None) != "serverless":
        raise ValueError("serverless deployment mode is required")
    model_id = str(getattr(settings, "bedrock_embedding_model_id", ""))
    source_dim = int(getattr(settings, "bedrock_embedding_dim", 0))
    target_dim = int(getattr(settings, "bedrock_pca_target_dim", 0))
    if model_id != _PRODUCTION_EMBEDDING_MODEL or source_dim != _EXPECTED_SOURCE_DIM:
        raise ValueError(
            "the configured embedding must be amazon.titan-embed-text-v1 at 1536 dimensions"
        )
    if target_dim != _EXPECTED_TARGET_DIM:
        raise ValueError("the configured cache projection must target 768 dimensions")
    return model_id, source_dim, target_dim


def prime_cache(
    questions: list[dict[str, Any]],
    *,
    settings: Any,
    write: bool = False,
    opensearch: Any | None = None,
    bedrock: Any | None = None,
    endpoint_override: str | None = None,
    index_override: str | None = None,
    stage: str | None = None,
) -> dict[str, int]:
    """Validate locally or write through injected clients for focused tests.

    The command-line write path does not call this writer. It delegates to the
    VPC Lambda instead, so a laptop cannot construct a private AOSS client.
    """
    if write and (endpoint_override is not None or index_override is not None):
        raise ValueError("write mode does not accept endpoint or index overrides")
    if write:
        configured_stage = (
            getattr(settings, "stage", None) or os.getenv("STAGE") or os.getenv("STRANDS_RAG_STAGE")
        )
        if not stage or configured_stage != stage:
            raise ValueError("write stage must match the configured stage for the target")
        endpoint = getattr(settings, "opensearch_endpoint", None)
        assert_serverless_endpoint(endpoint)
        model_id, source_dim, target_dim = embedding_configuration(settings)
        index = getattr(settings, "opensearch_cache_index", "")
        logger.info(
            "Cache prime configuration: model=%s source_dim=%d target_dim=%d index=%s mode=write",
            model_id,
            source_dim,
            target_dim,
            index,
        )

        if opensearch is None:
            from src.tools.opensearch_client import OpenSearchClient

            opensearch = OpenSearchClient(settings=settings)
        if bedrock is None:
            from src.tools.bedrock_client import BedrockClient

            bedrock = BedrockClient(settings=settings)

        opensearch.ensure_cache_index()
        finder = getattr(opensearch, "find_cached_question", None)
        existing = 0
        written = 0
        for item in questions:
            question = item["question"]
            key = logical_cache_key(question)
            if finder is not None and finder(question, key) is not None:
                existing += 1
                continue
            vector = bedrock.embed_text(question)
            if len(vector) != target_dim:
                raise ValueError("the embedding client returned an incompatible vector dimension")
            # The production client intentionally omits IDs for Classic AOSS.
            opensearch.store_semantic_cache(
                question=question,
                query_vector=vector,
                answer=item["answer"],
                sources=item["sources"],
            )
            written += 1
        return {"selected": len(questions), "existing": existing, "written": written}

    # Dry-run validates only the already-loaded rows. It must work on a laptop
    # with no AWS credentials, local AOSS endpoint, or network access.
    if endpoint_override is not None:
        assert_serverless_endpoint(endpoint_override)
    return {"selected": len(questions), "existing": 0, "written": 0}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate or delegate approval-gated cloud cache priming."
    )
    parser.add_argument(
        "--source",
        type=Path,
        help="Local Q&A source for dry-run validation; Lambda writes use the packaged source.",
    )
    parser.add_argument("--limit", type=int, default=_MAX_LIMIT)
    parser.add_argument("--stage", choices=("dev", "staging", "prod"))
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--invoke-lambda", action="store_true")
    parser.add_argument("--approve")
    parser.add_argument("--preflight-attestation")
    parser.add_argument("--endpoint", help="Read-only endpoint override for dry-run checks")
    parser.add_argument("--index", help="Read-only cache-index override for dry-run checks")
    return parser


def _invoke_lambda(
    *, stage: str, approval: str, preflight_attestation: str, limit: int
) -> dict[str, Any]:
    """Invoke only the stage-derived cache-prime Lambda through AWS CLI."""
    expected_approval = f"PRIME_CACHE:{stage}"
    if approval != expected_approval:
        raise ValueError(f"approval must equal {expected_approval}")
    if stage != "dev":
        raise ValueError("cache-prime Lambda invocation is permitted only for dev")
    payload = {
        "action": "prime",
        "stage": stage,
        "source": _EXPECTED_SOURCE_SELECTOR,
        "limit": limit,
        "approval": approval,
        "preflight_attestation": preflight_attestation,
    }
    function_name = f"strands-rag-{stage}-aoss-cache-prime"
    with tempfile.NamedTemporaryFile(prefix="cache-prime-", suffix=".json") as output:
        command = [
            "aws",
            "lambda",
            "invoke",
            "--region",
            _EXPECTED_REGION,
            "--function-name",
            function_name,
            "--cli-binary-format",
            "raw-in-base64-out",
            "--payload",
            json.dumps(payload, separators=(",", ":")),
            output.name,
        ]
        subprocess.run(command, check=True, capture_output=True, text=True)
        try:
            result = json.loads(Path(output.name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("cache-prime Lambda returned invalid metadata") from exc
    if not isinstance(result, dict):
        raise ValueError("cache-prime Lambda returned invalid metadata")
    return result


def main(argv: list[str] | None = None) -> int:
    """Run the no-network validator or delegate an explicitly approved write."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.limit < 1 or args.limit > _MAX_LIMIT:
        parser.error(f"--limit must be between 1 and {_MAX_LIMIT}")

    if args.write != args.invoke_lambda:
        parser.error("--write must be paired with --invoke-lambda")
    if args.write:
        if not args.stage:
            parser.error("--stage is required with --write")
        expected = f"PRIME_CACHE:{args.stage}"
        if args.approve != expected:
            parser.error(f"--approve must equal {expected} with --write")
        if not args.preflight_attestation:
            parser.error("--preflight-attestation is required with --write")
        if args.endpoint or args.index or args.source:
            parser.error("Lambda write mode accepts only the packaged approved source")
    elif args.approve or args.preflight_attestation:
        parser.error("approval options require --write --invoke-lambda")

    try:
        if args.write:
            result = _invoke_lambda(
                stage=args.stage,
                approval=args.approve,
                preflight_attestation=args.preflight_attestation,
                limit=args.limit,
            )
        else:
            from src.config.settings import get_settings

            settings = get_settings()
            source = args.source or _DEFAULT_SOURCE
            questions = load_questions(source, args.limit)
            result = prime_cache(
                questions,
                settings=settings,
                endpoint_override=args.endpoint,
                index_override=args.index,
            )
    except Exception as exc:  # noqa: BLE001 - keep CLI output metadata-only
        logger.error("Cache priming failed: %s", type(exc).__name__)
        return 2

    status = result.get("status", "ok")
    if status != "ok":
        logger.error(
            "Cache prime returned status=%s error_type=%s", status, result.get("error_type")
        )
        return 2
    logger.info(
        "Cache prime complete: selected=%d existing=%d written=%d stage=%s",
        int(result.get("selected", 0)),
        int(result.get("existing", 0)),
        int(result.get("written", 0)),
        args.stage or "unspecified",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
