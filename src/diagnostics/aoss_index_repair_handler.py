"""Approval-gated, VPC-only repair for an empty invalid AOSS knowledge index."""

from __future__ import annotations

import os
from typing import Any

from src.config.settings import get_settings
from src.diagnostics.aoss_diagnostic_handler import _error_fields, _inspect
from src.tools.opensearch_client import OpenSearchClient

_EXPECTED_STAGE = "dev"
_EXPECTED_APPROVAL = "REBUILD_AOSS_INDEXES:dev"
_EXPECTED_KB_INDEX = "rag-kb"
_EXPECTED_CACHE_INDEX = "rag-cache"
_EXPECTED_VECTOR_DIMENSION = 768
_ALLOWED_ACTIONS = {"inspect", "repair"}


def _error_result(error_type: str, http_status: int | None = None) -> dict[str, Any]:
    """Return only sanitized repair-control metadata."""
    result: dict[str, Any] = {"status": "error", "error_type": error_type}
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _event_value(event: dict[str, Any], *names: str) -> Any:
    """Read a value from compatible event spellings without exposing it."""
    for name in names:
        if name in event:
            return event[name]
    return None


def _repair_is_approved(event: dict[str, Any]) -> str | None:
    """Validate all non-secret approval gates before constructing an AOSS client."""
    if event.get("stage") != _EXPECTED_STAGE:
        return "invalid_stage"
    if os.getenv("AOSS_REPAIR_STAGE") != _EXPECTED_STAGE:
        return "invalid_configured_stage"
    if _event_value(event, "approve", "approval", "approval_token") != _EXPECTED_APPROVAL:
        return "invalid_approval_token"

    backup_reference = _event_value(
        event,
        "analytics_backup_reference",
        "backup_reference",
    )
    backup_confirmed = _event_value(
        event,
        "analytics_backup_confirmed",
        "backup_confirmed",
    )
    if not isinstance(backup_reference, str) or not backup_reference.strip():
        return "missing_backup_attestation"
    if backup_confirmed is not True:
        return "missing_backup_attestation"
    return None


def _settings_and_client() -> tuple[Any | None, OpenSearchClient | None, dict[str, Any] | None]:
    """Load serverless settings and construct a client with sanitized failures."""
    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 - sanitized operational boundary
        return None, None, _error_result(**_error_fields(exc))

    if getattr(settings, "deployment_mode", "local") != "serverless":
        return settings, None, _error_result("invalid_mode")
    try:
        client = OpenSearchClient(settings=settings)
    except Exception as exc:  # noqa: BLE001 - sanitized operational boundary
        return settings, None, _error_result(**_error_fields(exc))
    return settings, client, None


def _target_configuration_is_valid(settings: Any, client: OpenSearchClient) -> bool:
    """Require the handler's fixed, non-overridable repair targets."""
    return bool(
        getattr(settings, "opensearch_kb_index", None) == _EXPECTED_KB_INDEX
        and getattr(settings, "opensearch_cache_index", None) == _EXPECTED_CACHE_INDEX
        and client.kb_index == _EXPECTED_KB_INDEX
        and client.cache_index == _EXPECTED_CACHE_INDEX
        and client.vector_dim == _EXPECTED_VECTOR_DIMENSION
    )


def _preflight_failed(metadata: dict[str, Any]) -> bool:
    """Identify an inspection failure without inspecting exception text."""
    return "error_type" in metadata


def _mapping_is_invalid(metadata: dict[str, Any]) -> bool:
    """Return whether the summarized KB mapping lacks the desired vector field."""
    mapping = metadata.get("mapping")
    if not isinstance(mapping, dict):
        return True
    return not (
        mapping.get("vector_field") == "vector"
        and mapping.get("vector_type") in {"knn_vector", "dense_vector"}
        and mapping.get("vector_dimension") == _EXPECTED_VECTOR_DIMENSION
    )


def _inspect_indexes(client: OpenSearchClient) -> dict[str, dict[str, Any]]:
    """Inspect only index metadata; the shared inspector never requests sources."""
    return {
        "kb": _inspect(client, _EXPECTED_KB_INDEX),
        "cache": _inspect(client, _EXPECTED_CACHE_INDEX),
    }


def _inspect_action(client: OpenSearchClient) -> dict[str, Any]:
    """Return sanitized index metadata without any mutation."""
    return {"status": "ok", "indexes": _inspect_indexes(client)}


def _repair_action(settings: Any, client: OpenSearchClient) -> dict[str, Any]:
    """Repair only an empty, clearly invalid KB and create missing indexes."""
    if not _target_configuration_is_valid(settings, client):
        return _error_result("invalid_target_configuration")

    preflight = _inspect_indexes(client)
    kb = preflight["kb"]
    cache = preflight["cache"]
    if _preflight_failed(kb) or _preflight_failed(cache):
        return {
            "status": "error",
            "error_type": "preflight_failed",
            "indexes": preflight,
        }
    if not kb.get("exists"):
        return {"status": "error", "error_type": "missing_target", "indexes": preflight}
    if kb.get("document_count") != 0:
        return {"status": "error", "error_type": "non_zero_count", "indexes": preflight}
    if not _mapping_is_invalid(kb):
        return {"status": "error", "error_type": "valid_mapping", "indexes": preflight}

    # This second inspection is the last race-safe delete precondition.
    final_kb = _inspect(client, _EXPECTED_KB_INDEX)
    if _preflight_failed(final_kb):
        return {
            "status": "error",
            "error_type": "preflight_failed",
            "indexes": {"kb": final_kb, "cache": cache},
        }
    if not final_kb.get("exists"):
        return {
            "status": "error",
            "error_type": "missing_target",
            "indexes": {"kb": final_kb, "cache": cache},
        }
    if final_kb.get("document_count") != 0:
        return {
            "status": "error",
            "error_type": "non_zero_count",
            "indexes": {"kb": final_kb, "cache": cache},
        }
    if not _mapping_is_invalid(final_kb):
        return {
            "status": "error",
            "error_type": "valid_mapping",
            "indexes": {"kb": final_kb, "cache": cache},
        }

    try:
        client.client.indices.delete(index=_EXPECTED_KB_INDEX)
        client.ensure_indexes()
    except Exception as exc:  # noqa: BLE001 - sanitized mutation boundary
        return {
            "status": "error",
            "error_type": type(exc).__name__,
            "http_status": _error_fields(exc).get("http_status"),
            "indexes": {"kb": final_kb, "cache": cache},
        }

    return {"status": "ok", "indexes": {"kb": final_kb, "cache": cache}}


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:  # noqa: ARG001
    """Inspect or explicitly repair the two fixed private AOSS indexes."""
    if not isinstance(event, dict) or event.get("action") not in _ALLOWED_ACTIONS:
        return _error_result("unsupported_action")

    if event.get("action") == "repair":
        approval_error = _repair_is_approved(event)
        if approval_error is not None:
            return _error_result(approval_error)

    settings, client, failure = _settings_and_client()
    if failure is not None:
        return failure
    if settings is None or client is None:  # pragma: no cover - defensive typing guard
        return _error_result("client_unavailable")

    if event.get("action") == "inspect":
        if not _target_configuration_is_valid(settings, client):
            return _error_result("invalid_target_configuration")
        try:
            return _inspect_action(client)
        except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
            return {"status": "error", **_error_fields(exc)}

    return _repair_action(settings, client)
