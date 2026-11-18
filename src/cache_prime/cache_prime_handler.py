"""Approval-gated, dev-only cache priming for private OpenSearch Serverless."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from src.config.settings import get_settings
from src.tools.bedrock_client import BedrockClient
from src.tools.opensearch_client import OpenSearchClient, logical_cache_key

_MAX_LIMIT = 100
_EXPECTED_ACTIONS = {"dry_run", "inspect", "prime"}
_EXPECTED_STAGE = "dev"
_EXPECTED_REGION = "us-east-1"
_EXPECTED_APPROVAL = "PRIME_CACHE:dev"
PREFLIGHT_ATTESTATION = "AOSS_PREFLIGHT:dev"
_EXPECTED_SOURCE = "responses_with_sources"
_EXPECTED_SOURCE_DIMENSION = 1536
_EXPECTED_TARGET_DIMENSION = 768
_EXPECTED_EMBEDDING_MODEL = "amazon.titan-embed-text-v1"
_EXPECTED_CACHE_INDEX = "rag-cache"
_AOSS_HOST_SUFFIX = ".aoss.amazonaws.com"
_SOURCE_PATH = Path(__file__).resolve().parents[2] / "data" / "responses_with_sources.json"
_ALLOWED_FIELDS = {
    "action",
    "stage",
    "source",
    "limit",
    "approval",
    "preflight_attestation",
}
_MAX_METADATA_COUNT = 1_000_000_000


def _http_status(exc: Exception) -> int | None:
    """Extract only a valid HTTP status from a client exception."""
    status = getattr(exc, "status_code", None)
    if status is None:
        error = getattr(exc, "error", None)
        if isinstance(error, dict):
            status = error.get("status")
    if status is None:
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            status = response.get("status") or response.get("status_code")
    try:
        value = int(status) if status is not None else None
    except (TypeError, ValueError):
        return None
    return value if value is not None and 100 <= value <= 599 else None


def _error_fields(exc: Exception) -> dict[str, Any]:
    """Return metadata only, never exception text or response payloads."""
    return {"error_type": type(exc).__name__, "http_status": _http_status(exc)}


def _error(error_type: str, http_status: int | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "error", "error_type": error_type}
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _safe_sources(value: Any) -> list[dict[str, Any]] | None:
    """Accept only JSON-safe source metadata objects."""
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


def select_questions(rows: Any, limit: int) -> list[dict[str, Any]]:
    """Validate and logically deduplicate bounded Q&A rows without exposing content."""
    if not isinstance(rows, list):
        raise ValueError("invalid_source_schema")
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if len(selected) >= limit:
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


def _load_questions(limit: int) -> list[dict[str, Any]]:
    """Load only the fixed packaged Q&A source."""
    try:
        payload = json.loads(_SOURCE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("source_unavailable") from exc
    if not isinstance(payload, dict):
        raise ValueError("invalid_source_schema")
    return select_questions(payload.get("qa_pairs"), limit)


def _validate_event(event: Any) -> dict[str, Any] | None:
    """Validate the closed invocation schema before loading settings or clients."""
    if not isinstance(event, dict):
        return _error("unsupported_action")
    if set(event) - _ALLOWED_FIELDS:
        return _error("unexpected_target_field")
    action = event.get("action")
    if not isinstance(action, str) or action not in _EXPECTED_ACTIONS:
        return _error("unsupported_action")
    if event.get("stage") != _EXPECTED_STAGE:
        return _error("invalid_stage")
    if event.get("source") != _EXPECTED_SOURCE:
        return _error("invalid_source_selector")
    limit = event.get("limit")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_LIMIT:
        return _error("invalid_limit")

    if action == "prime":
        if event.get("approval") != _EXPECTED_APPROVAL:
            return _error("invalid_approval_token")
        if event.get("preflight_attestation") != PREFLIGHT_ATTESTATION:
            return _error("missing_preflight_attestation")
    elif "approval" in event or "preflight_attestation" in event:
        return _error("unexpected_target_field")
    return None


def _configured_stage(settings: Any) -> str | None:
    return getattr(settings, "stage", None) or os.getenv("STAGE") or os.getenv("STRANDS_RAG_STAGE")


def _validate_configuration(settings: Any) -> dict[str, Any] | None:
    """Validate every fixed target before constructing a production client."""
    if getattr(settings, "deployment_mode", None) != "serverless":
        return _error("invalid_mode")
    if _configured_stage(settings) != _EXPECTED_STAGE:
        return _error("invalid_configured_stage")
    if getattr(settings, "aws_region", None) != _EXPECTED_REGION:
        return _error("invalid_region")
    if getattr(settings, "opensearch_cache_index", None) != _EXPECTED_CACHE_INDEX:
        return _error("invalid_target_configuration")
    if getattr(settings, "bedrock_embedding_model_id", None) != _EXPECTED_EMBEDDING_MODEL:
        return _error("invalid_embedding_configuration")
    if getattr(settings, "bedrock_embedding_dim", None) != _EXPECTED_SOURCE_DIMENSION:
        return _error("invalid_embedding_configuration")
    if getattr(settings, "bedrock_pca_target_dim", None) != _EXPECTED_TARGET_DIMENSION:
        return _error("invalid_embedding_configuration")

    endpoint = getattr(settings, "opensearch_endpoint", None)
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        return _error("invalid_endpoint")
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or not parsed.hostname
        or not parsed.hostname.endswith(_AOSS_HOST_SUFFIX)
        or _EXPECTED_REGION not in parsed.hostname
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        return _error("invalid_endpoint")
    return None


def _mapping_is_compatible(mapping: Any) -> bool:
    if not isinstance(mapping, dict):
        return False
    if "vector_dimension" in mapping:
        return (
            mapping.get("vector_field") == "vector"
            and mapping.get("vector_type") == "knn_vector"
            and mapping.get("vector_dimension") == _EXPECTED_TARGET_DIMENSION
        )
    mappings = mapping.get("mappings", {})
    properties = mappings.get("properties", {}) if isinstance(mappings, dict) else {}
    vector = properties.get("vector", {}) if isinstance(properties, dict) else {}
    return (
        isinstance(vector, dict)
        and vector.get("type") == "knn_vector"
        and vector.get("dimension") == _EXPECTED_TARGET_DIMENSION
    )


def _inspect_cache(client: OpenSearchClient) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Inspect bounded index metadata without requesting document sources."""
    raw_client = getattr(client, "client", None)
    indices = getattr(raw_client, "indices", None)
    if indices is None:
        return None, _error("client_unavailable")
    raw_client_any: Any = raw_client
    metadata: dict[str, Any] = {
        "index": _EXPECTED_CACHE_INDEX,
        "exists": False,
        "exists_http_status": None,
        "mapping": None,
        "mapping_http_status": None,
        "document_count": None,
        "count_http_status": None,
    }
    try:
        exists = bool(indices.exists(index=_EXPECTED_CACHE_INDEX))
        metadata["exists"] = exists
        metadata["exists_http_status"] = 200 if exists else 404
        if not exists:
            return metadata, None
        mapping = indices.get_mapping(index=_EXPECTED_CACHE_INDEX)
        index_mapping = mapping.get(_EXPECTED_CACHE_INDEX, {}) if isinstance(mapping, dict) else {}
        mappings = index_mapping.get("mappings", {}) if isinstance(index_mapping, dict) else {}
        properties = mappings.get("properties", {}) if isinstance(mappings, dict) else {}
        vector = properties.get("vector", {}) if isinstance(properties, dict) else {}
        metadata["mapping"] = {
            "vector_field": (
                "vector" if isinstance(properties, dict) and "vector" in properties else None
            ),
            "vector_type": vector.get("type") if isinstance(vector, dict) else None,
            "vector_dimension": vector.get("dimension") if isinstance(vector, dict) else None,
            "property_count": min(len(properties) if isinstance(properties, dict) else 0, 100),
        }
        metadata["mapping_http_status"] = 200
        response = raw_client_any.count(
            index=_EXPECTED_CACHE_INDEX, body={"query": {"match_all": {}}}
        )
        count = response.get("count") if isinstance(response, dict) else None
        if isinstance(count, int) and 0 <= count <= _MAX_METADATA_COUNT:
            metadata["document_count"] = count
        metadata["count_http_status"] = 200
    except Exception as exc:  # noqa: BLE001 - sanitized operational boundary
        return None, _error("preflight_failed", _http_status(exc))
    return metadata, None


def _preflight_cache(client: OpenSearchClient) -> dict[str, Any] | None:
    """Reject an existing incompatible index; never delete or recreate it."""
    raw_client = getattr(client, "client", None)
    if raw_client is None or getattr(raw_client, "indices", None) is None:
        return None
    metadata, failure = _inspect_cache(client)
    if failure is not None:
        return failure
    if metadata and metadata.get("exists") and not _mapping_is_compatible(metadata.get("mapping")):
        return _error("invalid_cache_mapping")
    return None


def _load_settings() -> tuple[Any | None, dict[str, Any] | None]:
    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 - sanitized configuration boundary
        return None, {"status": "error", **_error_fields(exc)}
    failure = _validate_configuration(settings)
    return settings, failure


def _settings_and_client() -> tuple[Any | None, OpenSearchClient | None, dict[str, Any] | None]:
    settings, failure = _load_settings()
    if failure is not None or settings is None:
        return settings, None, failure or _error("client_unavailable")
    try:
        client = OpenSearchClient(settings=settings)
    except Exception as exc:  # noqa: BLE001 - sanitized client boundary
        return settings, None, {"status": "error", **_error_fields(exc)}
    if (
        client.cache_index != _EXPECTED_CACHE_INDEX
        or client.vector_dim != _EXPECTED_TARGET_DIMENSION
    ):
        return settings, None, _error("invalid_target_configuration")
    return settings, client, None


def _prime(
    questions: list[dict[str, Any]],
    settings: Any,
    client: OpenSearchClient,
    bedrock: BedrockClient,
) -> dict[str, Any]:
    failure = _preflight_cache(client)
    if failure is not None:
        return failure
    try:
        client.ensure_cache_index()
    except Exception as exc:  # noqa: BLE001 - sanitized AOSS boundary
        return {"status": "error", **_error_fields(exc)}

    finder = getattr(client, "find_cached_question", None)
    if not callable(finder):
        return _error("client_unavailable")
    existing = 0
    written = 0
    for item in questions:
        question = item["question"]
        key = logical_cache_key(question)
        try:
            if finder(question, key) is not None:
                existing += 1
                continue
            vector = bedrock.embed_text(question)
            if not isinstance(vector, list) or len(vector) != _EXPECTED_TARGET_DIMENSION:
                return _error("invalid_embedding_dimension")
            # store_semantic_cache intentionally has no ID parameter. Classic AOSS
            # assigns the physical ID while cache_key provides logical identity.
            client.store_semantic_cache(
                question=question,
                query_vector=vector,
                answer=item["answer"],
                sources=item["sources"],
            )
            written += 1
        except Exception as exc:  # noqa: BLE001 - sanitized mutation boundary
            return {"status": "error", **_error_fields(exc)}
    return {"status": "ok", "selected": len(questions), "existing": existing, "written": written}


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:  # noqa: ARG001
    """Handle only fixed, approval-gated dev cache operations."""
    failure = _validate_event(event)
    if failure is not None:
        return failure

    action = event["action"]
    settings, settings_failure = _load_settings()
    if action == "dry_run":
        if settings_failure is not None:
            return settings_failure
        try:
            questions = _load_questions(event["limit"])
        except ValueError as exc:
            return _error(str(exc))
        except Exception as exc:  # noqa: BLE001 - sanitized source boundary
            return {"status": "error", **_error_fields(exc)}
        return {"status": "ok", "selected": len(questions), "existing": 0, "written": 0}

    if settings_failure is not None or settings is None:
        return settings_failure or _error("client_unavailable")
    _, client, client_failure = _settings_and_client()
    if client_failure is not None or client is None:
        return client_failure or _error("client_unavailable")

    if action == "inspect":
        metadata, inspect_failure = _inspect_cache(client)
        if inspect_failure is not None:
            return inspect_failure
        return {"status": "ok", "index": _EXPECTED_CACHE_INDEX, "cache": metadata}

    try:
        questions = _load_questions(event["limit"])
    except ValueError as exc:
        return _error(str(exc))
    except Exception as exc:  # noqa: BLE001 - sanitized source boundary
        return {"status": "error", **_error_fields(exc)}
    try:
        bedrock = BedrockClient(settings=settings, sanitize_errors=True)
    except Exception as exc:  # noqa: BLE001 - sanitized client boundary
        return {"status": "error", **_error_fields(exc)}
    return _prime(questions, settings, client, bedrock)
