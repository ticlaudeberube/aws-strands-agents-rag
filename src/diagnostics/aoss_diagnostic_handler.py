"""Read-only, VPC-only diagnostics for private OpenSearch Serverless."""

from __future__ import annotations

import logging
import socket
from typing import Any
from urllib.parse import urlsplit

from src.config.settings import get_settings
from src.tools.opensearch_client import OpenSearchClient

logger = logging.getLogger(__name__)

_ALLOWED_ACTION = "inspect"
_NETWORK_TIMEOUT_SECONDS = 2
_MAX_MAPPING_PROPERTIES = 100


def _parse_endpoint(endpoint: str | None) -> Any:
    """Parse an endpoint without propagating malformed configuration details."""
    try:
        return urlsplit(endpoint or "")
    except ValueError:
        return urlsplit("")


def _http_status(exc: Exception) -> int | None:
    """Extract only a numeric HTTP status from an OpenSearch exception."""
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
    if value is None or not 100 <= value <= 599:
        return None
    return value


def _error_fields(exc: Exception) -> dict[str, Any]:
    """Return exception metadata without including exception text or payloads."""
    return {
        "error_type": type(exc).__name__,
        "http_status": _http_status(exc),
    }


def _mapping_summary(mapping: Any, index: str) -> dict[str, Any]:
    """Reduce an OpenSearch mapping to bounded, non-document metadata."""
    index_mapping = mapping.get(index, {}) if isinstance(mapping, dict) else {}
    mappings = index_mapping.get("mappings", {}) if isinstance(index_mapping, dict) else {}
    properties = mappings.get("properties", {}) if isinstance(mappings, dict) else {}
    if not isinstance(properties, dict):
        properties = {}
    vector = properties.get("vector", {})
    if not isinstance(vector, dict):
        vector = {}
    dimension = vector.get("dimension")
    if isinstance(dimension, bool) or not isinstance(dimension, (int, float)):
        dimension = None
    elif int(dimension) != dimension or not 0 < int(dimension) <= 100_000:
        dimension = None
    else:
        dimension = int(dimension)
    vector_type = vector.get("type")
    if not isinstance(vector_type, str) or vector_type not in {"knn_vector", "dense_vector"}:
        vector_type = None
    return {
        "vector_field": "vector" if "vector" in properties else None,
        "vector_type": vector_type,
        "vector_dimension": dimension,
        "property_count": min(len(properties), _MAX_MAPPING_PROPERTIES),
    }


def _inspect(client: OpenSearchClient, index: str) -> dict[str, Any]:
    """Inspect one index without requesting document sources or writing data."""
    result: dict[str, Any] = {
        "index": index,
        "exists": False,
        "exists_http_status": None,
        "mapping_http_status": None,
        "count_http_status": None,
        "mapping": None,
        "document_count": None,
    }
    try:
        exists = bool(client.client.indices.exists(index=index))
        result["exists"] = exists
        result["exists_http_status"] = 200 if exists else 404
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        result.update(_error_fields(exc))
        return result

    if not result["exists"]:
        return result

    try:
        mapping = client.client.indices.get_mapping(index=index)
        result["mapping"] = _mapping_summary(mapping, index)
        result["mapping_http_status"] = 200
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        result.update(_error_fields(exc))
        return result

    try:
        response = client.client.count(index=index, body={"query": {"match_all": {}}})
        count = response.get("count") if isinstance(response, dict) else None
        result["document_count"] = int(count) if isinstance(count, int) and count >= 0 else None
        result["count_http_status"] = 200
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        result.update(_error_fields(exc))
    return result


def _network_checks(endpoint: str | None) -> dict[str, Any]:
    """Check private-endpoint DNS and TCP reachability without exposing addresses."""
    parsed = _parse_endpoint(endpoint)
    host = parsed.hostname
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else None)
    except ValueError:
        port = None
    result: dict[str, Any] = {
        "dns_reachable": False,
        "dns_address_count": 0,
        "tcp_reachable": False,
        "tcp_port": port,
    }
    if not host or port is None:
        result["error_type"] = "invalid_endpoint"
        return result

    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        result["dns_reachable"] = bool(addresses)
        result["dns_address_count"] = min(len(addresses), 32)
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        result.update(_error_fields(exc))
        return result

    if not result["dns_reachable"]:
        return result
    connection = None
    try:
        connection = socket.create_connection((host, port), timeout=_NETWORK_TIMEOUT_SECONDS)
        result["tcp_reachable"] = True
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        result.update(_error_fields(exc))
    finally:
        if connection is not None:
            connection.close()
    return result


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:  # noqa: ARG001
    """Inspect only index metadata. No event can mutate indexes."""
    if not isinstance(event, dict) or event.get("action") != _ALLOWED_ACTION:
        return {"status": "error", "error_type": "unsupported_action"}

    try:
        settings = get_settings()
        if getattr(settings, "deployment_mode", "local") != "serverless":
            return {"status": "error", "error_type": "invalid_mode"}

        client = OpenSearchClient(settings=settings)
        endpoint = client.endpoint
    except Exception as exc:  # noqa: BLE001 - sanitized diagnostic boundary
        return {"status": "error", **_error_fields(exc)}

    parsed = _parse_endpoint(endpoint)
    output: dict[str, Any] = {
        "status": "ok",
        "endpoint_host": parsed.hostname,
        "endpoint_tls": parsed.scheme == "https",
        "network": _network_checks(endpoint),
        "indexes": {
            "kb": _inspect(client, client.kb_index),
            "cache": _inspect(client, client.cache_index),
        },
    }
    return output
