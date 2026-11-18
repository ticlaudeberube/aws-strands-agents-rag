"""OpenSearch Serverless vector store + Layer 4 semantic cache (Serverless Mode).

This module provides :class:`OpenSearchClient`, the sole vector-store engine for
both knowledge-base retrieval + document indexing and the Layer 4 semantic
response cache. In serverless mode it wraps the ``opensearch-py`` library against
an Amazon OpenSearch Serverless collection endpoint; in Local Mode
:meth:`OpenSearchClient.for_local` points the same client at a local OpenSearch
container over plain HTTP.

Two indexes back the system (see the design document, section "3b.
OpenSearchClient"):

- ``rag-kb``    — knowledge base documents (768-dim k-NN HNSW, cosine).
- ``rag-cache`` — Layer 4 semantic response cache (768-dim k-NN HNSW, cosine).

Both indexes use the HNSW algorithm with ``m=30`` / ``ef_construction=200`` and
cosine similarity (Requirements 4.1, 4.6).

The class conforms structurally to the :class:`~src.tools.interfaces.VectorStore`
and :class:`~src.tools.interfaces.SemanticCache` protocols so the
``create_rag_graph`` factory can inject it into the shared Strands graph without
the node logic branching on deployment mode.

Local-mode import safety
-------------------------
``opensearch-py`` is a serverless-only dependency. The import is guarded so this
module imports cleanly in local mode even when the package is not installed:
the ``opensearchpy`` symbols are imported lazily and a missing dependency only
raises when an :class:`OpenSearchClient` is actually constructed, never at
module import time.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from src.config.settings import Settings

logger = logging.getLogger(__name__)

__all__ = ["OpenSearchClient", "logical_cache_key"]

# Fallback HNSW parameters, used only when settings are unavailable
# (Requirements 4.1, 4.6). The live values are read from Settings in __init__ so
# local and serverless stay in sync and are tunable via the same env vars rather
# than being hardcoded here.
HNSW_M = 30
HNSW_EF_CONSTRUCTION = 200
VECTOR_DIM = 768
SPACE_TYPE = "cosinesimil"  # OpenSearch cosine similarity space


def logical_cache_key(question: str) -> str:
    """Return a stable key for a cache question's logical identity."""
    canonical = " ".join(question.split()).casefold()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _import_opensearchpy() -> Any:
    """Lazily import ``opensearch-py``.

    Imported inside this helper (rather than at module top) so the module can be
    imported in local mode without the serverless-only ``opensearch-py``
    dependency installed. Raises a clear error only when an OpenSearch client is
    actually constructed.
    """
    try:
        import opensearchpy  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - exercised only without the dep
        raise ImportError(
            "opensearch-py is required for serverless mode (OpenSearchClient). "
            "Install it with `pip install opensearch-py`. It is not needed in "
            "local mode."
        ) from exc
    return opensearchpy


class OpenSearchClient:
    """OpenSearch Serverless vector store + semantic cache client.

    Serverless-mode implementation of both the :class:`VectorStore` and
    :class:`SemanticCache` protocols. Backs the ``rag-kb`` knowledge base index
    and the ``rag-cache`` Layer 4 semantic cache index.
    """

    def __init__(
        self,
        settings: "Settings | None" = None,
        client: Any = None,
    ) -> None:
        """Initialize the OpenSearch client.

        Args:
            settings: Application settings. When omitted, loaded via
                ``get_settings()``. Provides the endpoint and index names
                (``opensearch_endpoint`` / ``opensearch_kb_index`` /
                ``opensearch_cache_index``) and the vector dimension
                (``bedrock_pca_target_dim``).
            client: Optional pre-constructed ``opensearchpy.OpenSearch`` instance
                (useful for tests and Lambda cold-start reuse). When omitted, a
                client is constructed from ``settings``.
        """
        if settings is None:
            from src.config.settings import get_settings

            settings = get_settings()

        self.settings = settings
        self.endpoint = settings.opensearch_endpoint
        self.serverless = getattr(settings, "deployment_mode", "local") == "serverless"
        self.kb_index = settings.opensearch_kb_index
        self.cache_index = settings.opensearch_cache_index
        self.vector_dim = settings.bedrock_pca_target_dim or VECTOR_DIM
        # HNSW params sourced from the shared vectordb_* settings so both
        # backends stay in sync and are tunable via the same env vars (fall back
        # to the module constants only if a setting is missing).
        self.hnsw_m = getattr(settings, "vectordb_hnsw_m", None) or HNSW_M
        self.hnsw_ef_construction = (
            getattr(settings, "vectordb_hnsw_ef_construction", None) or HNSW_EF_CONSTRUCTION
        )
        self.search_ef = getattr(settings, "vectordb_search_ef", None) or 64
        # Hybrid search (BM25 + vector) config. Read once here so both modes
        # share the same tunables via the same env vars.
        self.hybrid_search_enabled = bool(getattr(settings, "hybrid_search_enabled", False))
        self.hybrid_bm25_weight = float(getattr(settings, "hybrid_search_bm25_weight", 0.5))
        self.hybrid_vector_weight = float(getattr(settings, "hybrid_search_vector_weight", 1.0))

        if client is not None:
            self.client = client
        else:
            self.client = self._build_client()

    @classmethod
    def for_local(cls, settings: "Settings | None" = None) -> "OpenSearchClient":
        """Build an OpenSearchClient for a local, plain-HTTP OpenSearch container.

        Used by Local Mode when ``local_vector_backend == "opensearch"``. Builds
        a plain-HTTP ``opensearchpy.OpenSearch`` transport (no TLS, no SigV4,
        security plugin disabled) pointed at ``settings.opensearch_local_host`` /
        ``opensearch_local_port`` and injects it, bypassing the cloud transport
        in :meth:`_build_client`. The cloud path is unchanged when this
        classmethod is not used (an injected client is simply passed through).
        """
        if settings is None:
            from src.config.settings import get_settings

            settings = get_settings()

        opensearchpy = _import_opensearchpy()
        host = getattr(settings, "opensearch_local_host", None) or "localhost"
        port = int(getattr(settings, "opensearch_local_port", None) or 9200)
        raw = opensearchpy.OpenSearch(
            hosts=[{"host": host, "port": port}],
            http_auth=None,
            use_ssl=False,
            verify_certs=False,
            ssl_show_warn=False,
        )
        logger.info("Built local OpenSearch client for http://%s:%d", host, port)
        return cls(settings=settings, client=raw)

    def _build_client(self) -> Any:
        """Construct an ``opensearchpy.OpenSearch`` client for the endpoint."""
        opensearchpy = _import_opensearchpy()

        if not self.endpoint:
            raise ValueError(
                "settings.opensearch_endpoint is not configured; it is required "
                "to construct an OpenSearchClient in serverless mode."
            )

        host = self.endpoint.replace("https://", "").replace("http://", "").rstrip("/")

        auth = self._build_auth(opensearchpy)

        return opensearchpy.OpenSearch(
            hosts=[{"host": host, "port": 443}],
            http_auth=auth,
            use_ssl=True,
            verify_certs=True,
            connection_class=opensearchpy.RequestsHttpConnection,
            pool_maxsize=20,
        )

    def _build_auth(self, opensearchpy: Any) -> Any:
        """Build SigV4 auth for OpenSearch Serverless (service ``aoss``).

        Falls back to ``None`` when AWS SigV4 helpers are unavailable so that an
        explicitly injected ``client`` path is never blocked.
        """
        try:
            import boto3  # type: ignore[import-untyped]
            from opensearchpy import AWSV4SignerAuth  # type: ignore[import-untyped]
        except ImportError:  # pragma: no cover - optional at runtime
            logger.warning(
                "boto3/AWSV4SignerAuth unavailable; constructing OpenSearch client "
                "without SigV4 auth. Provide a pre-built client for tests."
            )
            return None

        region = getattr(self.settings, "aws_region", None) or "us-east-1"
        credentials = boto3.Session().get_credentials()
        return AWSV4SignerAuth(credentials, region, "aoss")

    # ------------------------------------------------------------------
    # VectorStore protocol
    # ------------------------------------------------------------------
    def knn_search(
        self,
        index: str,
        query_vector: list[float],
        k: int = 10,
        filters: dict | None = None,
        query_text: str | None = None,
    ) -> list[dict]:
        """k-NN search over ``index`` using HNSW (cosine), with a recall knob.

        Returns up to ``k`` documents ranked **non-increasing** by relevance
        score (highest first) in the shape ``{"id", "text", "metadata",
        "distance"}`` where ``distance`` carries the OpenSearch ``_score``
        (Requirements 4.2).

        Hybrid search
        -------------
        When ``settings.hybrid_search_enabled`` is true, ``query_text`` is
        provided, and ``index`` is not the semantic cache, vector and lexical
        results are retrieved separately and combined by weighted reciprocal
        rank fusion. The ``distance`` field remains the raw vector score for
        vector matches; lexical-only matches have no vector ``distance``. This
        keeps downstream relevance thresholds on the same scale. Hybrid mode
        applies metadata filters to both searches.

        Args:
            index: Index to search.
            query_vector: Query embedding.
            k: Max number of results (top_k).
            filters: Optional OpenSearch filter query (e.g.
                ``{"term": {"metadata.source": "official"}}``) applied to
                both vector and lexical retrieval. ``None`` (default) means no
                metadata filtering.
            query_text: Optional raw query string. Required to activate the BM25
                lexical clause of hybrid search; ``None`` forces pure vector.

        The HNSW search-time beam width (``ef_search``) is set from
        ``settings.vectordb_search_ef``, clamped to at least ``k``; higher values
        trade latency for recall.
        """
        knn_clause: dict[str, Any] = {
            "vector": query_vector,
            "k": k,
            # ef_search must be >= k to return k candidates; shared recall knob.
            "method_parameters": {"ef_search": max(self.search_ef, k)},
        }
        if filters:
            knn_clause["filter"] = filters

        use_hybrid = (
            self.hybrid_search_enabled
            and index != self.cache_index
            and bool(query_text and query_text.strip())
        )
        if use_hybrid:
            vector_response = self.client.search(
                index=index,
                body={"size": k, "query": {"knn": {"vector": knn_clause}}},
            )
            lexical_query: dict[str, Any] = {"match": {"text": {"query": query_text}}}
            if filters:
                lexical_query = {
                    "bool": {
                        "must": [lexical_query],
                        "filter": filters,
                    }
                }
            lexical_response = self.client.search(
                index=index,
                body={"size": k, "query": lexical_query},
            )
            return self._fuse_hybrid_results(
                self._parse_search_hits(vector_response),
                self._parse_search_hits(lexical_response),
                k=k,
            )

        response = self.client.search(
            index=index,
            body={"size": k, "query": {"knn": {"vector": knn_clause}}},
        )
        results = self._parse_search_hits(response)
        results.sort(key=lambda item: item.get("distance", 0.0), reverse=True)
        return results

    def _parse_search_hits(self, response: dict[str, Any]) -> list[dict[str, Any]]:
        """Convert OpenSearch hits to the shared vector-store result shape."""
        hits = (response or {}).get("hits", {}).get("hits", [])
        results: list[dict[str, Any]] = []
        for hit in hits:
            source = hit.get("_source", {}) or {}
            metadata = source.get("metadata", {})
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (json.JSONDecodeError, TypeError):
                    metadata = {}
            results.append(
                {
                    "id": hit.get("_id"),
                    "text": source.get("text", ""),
                    "metadata": metadata,
                    "distance": hit.get("_score", 0.0),
                }
            )
        return results

    def _fuse_hybrid_results(
        self,
        vector_hits: list[dict[str, Any]],
        lexical_hits: list[dict[str, Any]],
        k: int,
        rrf_k: int = 60,
    ) -> list[dict[str, Any]]:
        """Fuse ranked retrieval lists without conflating BM25 and vector scores."""
        documents: dict[str, dict[str, Any]] = {}
        scores: dict[str, float] = {}

        for rank, hit in enumerate(vector_hits, start=1):
            doc_id = str(hit.get("id") or hit.get("text", ""))
            documents[doc_id] = dict(hit)
            scores[doc_id] = self.hybrid_vector_weight / (rrf_k + rank)

        for rank, hit in enumerate(lexical_hits, start=1):
            doc_id = str(hit.get("id") or hit.get("text", ""))
            if doc_id not in documents:
                lexical_only = dict(hit)
                lexical_only["distance"] = None
                documents[doc_id] = lexical_only
            scores[doc_id] = scores.get(doc_id, 0.0) + (self.hybrid_bm25_weight / (rrf_k + rank))

        ranked_ids = sorted(scores, key=scores.__getitem__, reverse=True)[:k]
        results = []
        for doc_id in ranked_ids:
            document = documents[doc_id]
            document["rrf_score"] = scores[doc_id]
            results.append(document)
        return results

    def _index_write_kwargs(
        self,
        *,
        index: str,
        body: dict[str, Any],
        doc_id: str | None = None,
    ) -> dict[str, Any]:
        """Build an index request with mode-specific refresh behavior.

        Local OpenSearch supports an immediate ``refresh=True`` write. Classic
        OpenSearch Serverless rejects that refresh policy, so serverless writes
        omit the parameter and use the service's normal refresh behavior.
        """
        kwargs: dict[str, Any] = {"index": index, "body": body}
        if not self.serverless:
            kwargs["refresh"] = True
        if doc_id:
            kwargs["id"] = doc_id
        return kwargs

    def index_document(
        self,
        index: str,
        doc_id: str | None,
        vector: list[float],
        text: str,
        metadata: dict,
    ) -> None:
        """Index a document, omitting caller IDs for Classic AOSS vector writes.

        Local OpenSearch retains explicit-ID upserts. Classic OpenSearch
        Serverless VECTORSEARCH collections require an ID-less document write,
        so the serverless path stores logical identity in the document instead.
        The serverless request also omits the unsupported ``refresh=True``
        parameter.
        """
        document = {
            "vector": vector,
            "text": text,
            "metadata": metadata or {},
        }
        if metadata and metadata.get("chunk_key"):
            # A top-level keyword field makes exact logical-key recovery
            # independent of dynamic mapping under the metadata object.
            document["chunk_key"] = metadata["chunk_key"]
        effective_id = None if self.serverless else doc_id
        self.client.index(
            **self._index_write_kwargs(index=index, body=document, doc_id=effective_id)
        )
        logger.debug("Indexed document %s into %s", effective_id or "(auto-id)", index)

    def find_by_chunk_key(self, index: str, chunk_key: str) -> dict[str, Any] | None:
        """Find a stored chunk by its deterministic logical key.

        The top-level keyword field is used for new writes. The metadata
        fallback lets recovery discover chunks written by an earlier build that
        stored the key only inside ``metadata``.
        """
        body = {
            "size": 1,
            "_source": False,
            "query": {
                "bool": {
                    "should": [
                        {"term": {"chunk_key": chunk_key}},
                        {"term": {"metadata.chunk_key.keyword": chunk_key}},
                    ],
                    "minimum_should_match": 1,
                }
            },
        }
        response = self.client.search(index=index, body=body)
        hits = (response or {}).get("hits", {}).get("hits", [])
        return hits[0] if hits else None

    # ------------------------------------------------------------------
    # SemanticCache protocol
    # ------------------------------------------------------------------
    def search_semantic_cache(
        self,
        query_vector: list[float],
        threshold: float = 0.92,
    ) -> dict | None:
        """Cosine-similarity search of the ``rag-cache`` Layer 4 cache.

        Returns the best cache entry as a dict when its cosine similarity is at
        or above ``threshold`` (default 0.92), otherwise ``None`` (cache miss).
        The returned shape mirrors the local semantic cache entry:
        ``{"question", "response", "sources", "similarity", "distance"}``.
        """
        body = {
            "size": 1,
            "query": {
                "knn": {
                    "vector": {
                        "vector": query_vector,
                        "k": 1,
                    }
                }
            },
        }

        response = self.client.search(index=self.cache_index, body=body)
        hits = (response or {}).get("hits", {}).get("hits", [])
        if not hits:
            return None

        best = hits[0]
        score = best.get("_score", 0.0)
        if score < threshold:
            logger.debug("Semantic cache miss: score %.4f < threshold %.4f", score, threshold)
            return None

        source = best.get("_source", {}) or {}
        sources = source.get("sources", [])
        if isinstance(sources, str):
            try:
                sources = json.loads(sources)
            except (json.JSONDecodeError, TypeError):
                sources = []

        return {
            "question": source.get("question", ""),
            "response": source.get("answer", ""),
            "sources": sources,
            "similarity": score,
            "distance": score,
        }

    def store_semantic_cache(
        self,
        question: str,
        query_vector: list[float],
        answer: str,
        sources: list[dict],
    ) -> None:
        """Store a cache entry with a deterministic logical key.

        Classic AOSS receives no explicit document ID. The key is stored in the
        document so a later write can find the logical entry before creating a
        second auto-ID document.
        """
        document = {
            "question": question,
            "cache_key": logical_cache_key(question),
            "vector": query_vector,
            "answer": answer,
            "sources": sources or [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.client.index(**self._index_write_kwargs(index=self.cache_index, body=document))
        logger.debug("Stored semantic cache entry in %s", self.cache_index)

    def find_cached_question(
        self, question: str, cache_key: str | None = None
    ) -> dict[str, Any] | None:
        """Find a cache entry by key or exact question without answer/source data.

        The first query covers the current keyword mapping without reading any
        document fields. Older cache indexes mapped ``question`` as text and
        have no ``cache_key`` field, so a bounded phrase query requests only the
        question field and verifies the normalized value client-side.
        """
        key = cache_key or logical_cache_key(question)
        body = {
            "size": 1,
            "_source": False,
            "query": {
                "bool": {
                    "should": [
                        {"term": {"cache_key": key}},
                        {"term": {"question.keyword": question}},
                    ],
                    "minimum_should_match": 1,
                }
            },
        }
        response = self.client.search(index=self.cache_index, body=body)
        hits = (response or {}).get("hits", {}).get("hits", [])
        if hits:
            first_hit = hits[0]
            if isinstance(first_hit, dict):
                return first_hit

        # Compatibility with the original text-only question mapping. Do not
        # request answers or sources; compare the returned question exactly by
        # the same logical-key normalization used for new records.
        legacy_body = {
            "size": 100,
            "_source": ["question"],
            "query": {"match_phrase": {"question": question}},
        }
        legacy_response = self.client.search(index=self.cache_index, body=legacy_body)
        for hit in (legacy_response or {}).get("hits", {}).get("hits", []):
            stored_question = (hit.get("_source", {}) or {}).get("question")
            if isinstance(stored_question, str) and logical_cache_key(stored_question) == key:
                if isinstance(hit, dict):
                    return hit
        return None

    def list_cached_questions(self, limit: int = 100) -> list[dict[str, str]]:
        """Return question metadata only from the private semantic cache."""
        safe_limit = max(1, min(int(limit), 100))
        body = {
            "size": safe_limit,
            "_source": ["question", "created_at"],
            "sort": [{"created_at": {"order": "desc"}}],
            "query": {"match_all": {}},
        }
        response = self.client.search(index=self.cache_index, body=body)
        seen: set[str] = set()
        result: list[dict[str, str]] = []
        for hit in (response or {}).get("hits", {}).get("hits", []):
            source = hit.get("_source", {}) or {}
            question = source.get("question", "")
            if not isinstance(question, str) or not question.strip() or question in seen:
                continue
            seen.add(question)
            result.append({"id": str(hit.get("_id", "")), "question": question})
        return result

    # ------------------------------------------------------------------
    # Index management
    # ------------------------------------------------------------------
    def _knn_index_body(self, extra_properties: dict | None = None) -> dict:
        """Build the index creation body for a 768-dim HNSW cosine k-NN index."""
        properties: dict[str, Any] = {
            "vector": {
                "type": "knn_vector",
                "dimension": self.vector_dim,
                "method": {
                    "name": "hnsw",
                    "space_type": SPACE_TYPE,
                    "engine": "nmslib",
                    "parameters": {
                        "m": self.hnsw_m,
                        "ef_construction": self.hnsw_ef_construction,
                    },
                },
            },
            "text": {"type": "text"},
            "metadata": {"type": "object", "enabled": True},
            "chunk_key": {"type": "keyword"},
        }
        if extra_properties:
            properties.update(extra_properties)

        return {
            "settings": {"index": {"knn": True}},
            "mappings": {"properties": properties},
        }

    def ensure_indexes(self) -> None:
        """Create both indexes if absent, tolerating concurrent creators."""
        self._ensure_index(self.kb_index, self._knn_index_body())
        self.ensure_cache_index()

    def _ensure_index(self, index: str, body: dict[str, Any]) -> None:
        if self.client.indices.exists(index=index):
            return
        try:
            self.client.indices.create(index=index, body=body)
        except Exception as exc:  # concurrent create can report 400/409
            status = getattr(exc, "status_code", None)
            if status is None:
                status = (
                    getattr(exc, "error", {}).get("status")
                    if isinstance(getattr(exc, "error", None), dict)
                    else None
                )
            if int(status or 0) not in (400, 409) or not self.client.indices.exists(index=index):
                raise
        logger.info("Ensured OpenSearch index: %s", index)

    def ensure_cache_index(self) -> None:
        """Create only the cache index when an approved cache operation needs it."""
        if self.client.indices.exists(index=self.cache_index):
            return
        cache_body = self._knn_index_body(
            extra_properties={
                "question": {
                    "type": "text",
                    "fields": {"keyword": {"type": "keyword", "ignore_above": 4096}},
                },
                "cache_key": {"type": "keyword"},
                "answer": {"type": "text"},
                "sources": {"type": "object", "enabled": True},
                "created_at": {"type": "date"},
            }
        )
        try:
            self._ensure_index(self.cache_index, cache_body)
        except Exception:
            raise
