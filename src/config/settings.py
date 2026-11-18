"""Configuration settings for the application."""

import logging
import os
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    # Legacy collection-name label passed through to agent methods for metadata
    # parity. The active OpenSearch path uses ``opensearch_kb_index`` ("rag-kb");
    # this value is retained only for response metadata and the CLI default.
    ollama_collection_name: str = Field(
        default="rag_collection",
        validation_alias="OLLAMA_COLLECTION_NAME",
        description="Legacy KB collection label (metadata only; retrieval uses opensearch_kb_index).",
    )
    # Maximum number of tokens for LLM responses
    max_tokens: int = Field(
        default=2000,
        validation_alias="MAX_TOKENS",
        description="Maximum number of tokens for LLM responses.",
    )
    # Response cache similarity threshold (for cache hits)
    response_cache_threshold: float = Field(
        default=0.92,
        validation_alias="RESPONSE_CACHE_THRESHOLD",
        description="Minimum cosine similarity for cache hit (0-1).",
    )

    # Response cache stats limit (number of entries to return in stats)
    response_cache_stats_limit: int = Field(
        default=100,
        validation_alias="RESPONSE_CACHE_STATS_LIMIT",
        description="Number of cache entries to return in stats.",
    )

    # Collection name for response cache
    response_cache_collection_name: str = Field(
        default="response_cache",
        validation_alias="RESPONSE_CACHE_COLLECTION_NAME",
        description="Collection name for cached Q&A pairs.",
    )

    # Embedding dimension for response cache (must match embedding model)
    response_cache_embedding_dim: int = Field(
        default=768,
        validation_alias="RESPONSE_CACHE_EMBEDDING_DIM",
        description="Embedding dimension for response cache (must match embedding model).",
    )

    # Ollama Configuration
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3.2:1b")
    ollama_embed_model: str = os.getenv("OLLAMA_EMBEDDING_MODEL", "nomic-embed-text:v1.5")
    ollama_timeout: int = 30  # Request timeout in seconds
    ollama_pool_size: int = 5  # Connection pool size
    ollama_temperature: float = 0.1  # LLM temperature for generation
    ollama_max_tokens: int = 2000  # Maximum tokens for LLM generation

    # Engine-agnostic vector tuning knobs. Both backends read them.
    vectordb_index_type: str = Field(
        default="HNSW",
        validation_alias="VECTORDB_INDEX_TYPE",
        description="Vector index type (HNSW, IVF_FLAT, FLAT).",
    )
    vectordb_metric_type: str = Field(
        default="COSINE",
        validation_alias="VECTORDB_METRIC_TYPE",
        description="Similarity metric (COSINE, L2, IP).",
    )
    vectordb_hnsw_m: int = Field(
        default=30,
        validation_alias="VECTORDB_HNSW_M",
        description="HNSW max connections per element (graph connectivity).",
    )
    vectordb_hnsw_ef_construction: int = Field(
        default=200,
        validation_alias="VECTORDB_HNSW_EF_CONSTRUCTION",
        description="HNSW build-time beam width (ef_construction).",
    )
    vectordb_ivf_nlist: int = Field(
        default=128,
        validation_alias="VECTORDB_IVF_NLIST",
        description="IVF_FLAT nlist parameter (number of clusters).",
    )
    vectordb_search_ef: int = Field(
        default=64,
        validation_alias="VECTORDB_SEARCH_EF",
        description="HNSW search-time beam width (ef). Higher = better recall, slower. >= top_k.",
    )

    # Hybrid search (BM25 lexical + vector kNN). When enabled, KB retrieval runs
    # separate lexical and vector searches, then fuse their ranked results.
    # This recovers exact-term / rare-token matches (API names, acronyms,
    # version numbers) that pure vector similarity misses. Disable for
    # pure-vector behaviour.
    hybrid_search_enabled: bool = Field(
        default=True,
        validation_alias="HYBRID_SEARCH_ENABLED",
        description="Combine BM25 lexical scoring with vector kNN for KB retrieval.",
    )
    hybrid_search_bm25_weight: float = Field(
        default=0.5,
        gt=0,
        validation_alias="HYBRID_SEARCH_BM25_WEIGHT",
        description="Positive RRF rank weight for the BM25 lexical results.",
    )
    hybrid_search_vector_weight: float = Field(
        default=1.0,
        gt=0,
        validation_alias="HYBRID_SEARCH_VECTOR_WEIGHT",
        description="Positive RRF rank weight for the vector results.",
    )

    # Amazon Bedrock Guardrails are enabled only in serverless mode when both
    # the guardrail ID and immutable version are configured.
    bedrock_guardrail_id: str | None = Field(
        default=None,
        validation_alias="BEDROCK_GUARDRAIL_ID",
        description="Amazon Bedrock Guardrail ID.",
    )
    bedrock_guardrail_version: str | None = Field(
        default=None,
        validation_alias="BEDROCK_GUARDRAIL_VERSION",
        description="Pinned Amazon Bedrock Guardrail version.",
    )

    @model_validator(mode="after")
    def validate_bedrock_guardrail_configuration(self) -> "Settings":
        if bool(self.bedrock_guardrail_id) != bool(self.bedrock_guardrail_version):
            raise ValueError(
                "BEDROCK_GUARDRAIL_ID and BEDROCK_GUARDRAIL_VERSION must be set together."
            )
        return self

    @property
    def use_bedrock_guardrails(self) -> bool:
        """Return True only for configured serverless Guardrails."""
        return (
            self.deployment_mode == "serverless"
            and bool(self.bedrock_guardrail_id)
            and bool(self.bedrock_guardrail_version)
        )

    # Deployment Mode
    # Single source of truth for selecting backends. "local" wires Ollama +
    # Ollama + local vector DB + FastAPI; "serverless" wires Bedrock + OpenSearch + Lambda.
    deployment_mode: Literal["local", "serverless"] = Field(
        default="local",
        validation_alias="DEPLOYMENT_MODE",
        description=(
            'Deployment mode: "local" (Ollama + vector DB + FastAPI) or '
            '"serverless" (Bedrock + OpenSearch + Lambda).'
        ),
    )
    # Local Mode vector store selector (only consulted when deployment_mode ==
    # "local"; serverless always uses OpenSearch Serverless). OpenSearch is the
    # sole engine: Local Mode runs on a local OpenSearch container (Ollama
    # embeddings) for parity with serverless. Retained as a Literal for forward
    # compatibility should another local backend be added.
    local_vector_backend: Literal["opensearch"] = Field(
        default="opensearch",
        validation_alias="LOCAL_VECTOR_BACKEND",
        description='Local Mode vector store engine (currently only "opensearch").',
    )
    # Local OpenSearch connection (plain HTTP, security plugin disabled). Used
    # only when deployment_mode == "local" and local_vector_backend ==
    # "opensearch".
    opensearch_local_host: str = Field(
        default="localhost",
        validation_alias="OPENSEARCH_LOCAL_HOST",
        description="Host for the local OpenSearch container (plain HTTP).",
    )
    opensearch_local_port: int = Field(
        default=9200,
        validation_alias="OPENSEARCH_LOCAL_PORT",
        description="Port for the local OpenSearch container (plain HTTP).",
    )
    # AgentCore Distributed Cache/Session Analytics (for Lambda/Bedrock)
    redis_cache_enabled: bool = Field(
        default=False,
        validation_alias="REDIS_CACHE_ENABLED",
        description="Enable Redis distributed cache for AgentCore.",
    )
    redis_host: str | None = Field(
        default=None, validation_alias="REDIS_HOST", description="Redis host for distributed cache."
    )
    redis_port: int | None = Field(
        default=6379, validation_alias="REDIS_PORT", description="Redis port for distributed cache."
    )
    redis_db: int | None = Field(
        default=0, validation_alias="REDIS_DB", description="Redis DB index for distributed cache."
    )
    embedding_cache_ttl_hours: int = Field(
        default=1,
        validation_alias="EMBEDDING_CACHE_TTL_HOURS",
        description="TTL for embedding cache in hours.",
    )
    search_cache_ttl_hours: int = Field(
        default=24,
        validation_alias="SEARCH_CACHE_TTL_HOURS",
        description="TTL for search cache in hours.",
    )
    use_dynamodb_cache: bool = Field(
        default=False,
        validation_alias="USE_DYNAMODB_CACHE",
        description="Enable DynamoDB for distributed cache (alternative to Redis).",
    )
    dynamodb_cache_table: str | None = Field(
        default=None,
        validation_alias="DYNAMODB_CACHE_TABLE",
        description="DynamoDB table name for distributed cache.",
    )
    agentcore_session_table: str | None = Field(
        default=None,
        validation_alias="AGENTCORE_SESSION_TABLE",
        description="DynamoDB table for AgentCore session analytics.",
    )
    enable_question_analytics: bool = Field(
        default=False,
        validation_alias="ENABLE_QUESTION_ANALYTICS",
        description="Enable question analytics for AgentCore sessions.",
    )

    # ------------------------------------------------------------------
    # Serverless Mode Configuration (deployment_mode == "serverless")
    # ------------------------------------------------------------------
    # All serverless fields have safe defaults so that importing/instantiating
    # Settings in local mode never requires any AWS configuration.

    # Bedrock (LLM inference + embeddings). Default aligns with the Terraform
    # default (infrastructure/terraform/variables.tf) and .env.serverless-local:
    # Amazon Nova Lite needs no one-time Anthropic use-case form and works today
    # via the Converse API, so it is the safe out-of-the-box serverless default.
    bedrock_inference_model_id: str = Field(
        default="amazon.nova-lite-v1:0",
        validation_alias="BEDROCK_INFERENCE_MODEL_ID",
        description="Default Bedrock model ID used for answer generation.",
    )
    bedrock_embedding_model_id: str = Field(
        default="amazon.titan-embed-text-v1",
        validation_alias="BEDROCK_EMBEDDING_MODEL_ID",
        description="Bedrock model ID used for query/document embeddings (1536-dim).",
    )
    bedrock_model_override: str | None = Field(
        default=None,
        validation_alias="BEDROCK_MODEL_OVERRIDE",
        description="Optional Bedrock model ID that overrides the default inference model.",
    )
    bedrock_embedding_dim: int = Field(
        default=1536,
        validation_alias="BEDROCK_EMBEDDING_DIM",
        description="Raw embedding dimension returned by the Bedrock embedding model.",
    )
    bedrock_pca_target_dim: int = Field(
        default=768,
        validation_alias="BEDROCK_PCA_TARGET_DIM",
        description=(
            "Target embedding dimension after PCA reduction, matching the OpenSearch "
            "768-dim k-NN index (and the local nomic-embed-text:v1.5 dimension)."
        ),
    )
    bedrock_pca_matrix_uri: str | None = Field(
        default=None,
        validation_alias="BEDROCK_PCA_MATRIX_URI",
        description=(
            "Location of the pre-computed PCA projection matrix "
            "(e.g. s3://bucket/key.npy or a local .npy path). When unset, a "
            "deterministic built-in projection derived from the matrix dimensions is used."
        ),
    )

    # OpenSearch Serverless (vector store + Layer 4 semantic cache)
    opensearch_endpoint: str | None = Field(
        default=None,
        validation_alias="OPENSEARCH_ENDPOINT",
        description="OpenSearch Serverless collection endpoint (HTTPS, VPC).",
    )
    opensearch_kb_index: str = Field(
        default="rag-kb",
        validation_alias="OPENSEARCH_KB_INDEX",
        description="OpenSearch index name for the knowledge base documents.",
    )
    opensearch_cache_index: str = Field(
        default="rag-cache",
        validation_alias="OPENSEARCH_CACHE_INDEX",
        description="OpenSearch index name for the Layer 4 semantic response cache.",
    )

    # ElastiCache Redis (Layer 2 embedding cache / Layer 3 search result cache)
    redis_endpoint: str | None = Field(
        default=None,
        validation_alias="REDIS_ENDPOINT",
        description="ElastiCache Redis endpoint (TLS) for distributed cache in serverless mode.",
    )
    redis_embedding_ttl: int = Field(
        default=3600,
        validation_alias="REDIS_EMBEDDING_TTL",
        description="TTL in seconds for Layer 2 embedding cache entries (default 1 hour).",
    )
    redis_search_ttl: int = Field(
        default=86400,
        validation_alias="REDIS_SEARCH_TTL",
        description="TTL in seconds for Layer 3 search result cache entries (default 24 hours).",
    )

    # Document indexing pipeline (shared chunking bound)
    max_chunk_length: int = Field(
        default=400,
        validation_alias="MAX_CHUNK_LENGTH",
        description=(
            "Maximum number of tokens per document chunk, shared by the local "
            "document loaders and the serverless indexing pipeline (Requirement 9.2)."
        ),
    )

    # DynamoDB (session history + indexing analytics)
    dynamodb_session_table: str | None = Field(
        default=None,
        validation_alias="DYNAMODB_SESSION_TABLE",
        description="DynamoDB table storing conversation history (TTL 24h).",
    )
    dynamodb_connect_timeout_seconds: int = Field(
        default=2,
        ge=1,
        le=10,
        validation_alias="DYNAMODB_CONNECT_TIMEOUT_SECONDS",
        description="DynamoDB connection timeout for Lambda session persistence.",
    )
    dynamodb_read_timeout_seconds: int = Field(
        default=3,
        ge=1,
        le=10,
        validation_alias="DYNAMODB_READ_TIMEOUT_SECONDS",
        description="DynamoDB response timeout for Lambda session persistence.",
    )
    dynamodb_max_attempts: int = Field(
        default=2,
        ge=1,
        le=4,
        validation_alias="DYNAMODB_MAX_ATTEMPTS",
        description="Total DynamoDB attempts, including the initial request.",
    )
    dynamodb_persistence_min_remaining_ms: int = Field(
        default=5000,
        ge=0,
        le=30000,
        validation_alias="DYNAMODB_PERSISTENCE_MIN_REMAINING_MS",
        description="Skip session persistence below this Lambda time remaining.",
    )
    dynamodb_analytics_table: str | None = Field(
        default=None,
        validation_alias="DYNAMODB_ANALYTICS_TABLE",
        description="DynamoDB table storing per-query/indexing analytics.",
    )
    dynamodb_thresholds_table: str | None = Field(
        default=None,
        validation_alias="DYNAMODB_THRESHOLDS_TABLE",
        description=(
            "DynamoDB table storing runtime-tunable anti-hallucination thresholds "
            "(serverless only). Read once at cold start; each row overrides the "
            "matching settings.py default. Unset → settings.py values are used."
        ),
    )
    dynamodb_chunk_manifest_table: str | None = Field(
        default=None,
        validation_alias="DYNAMODB_CHUNK_MANIFEST_TABLE",
        description="DynamoDB table storing logical chunk leases and completion state.",
    )

    # Secrets Manager (secret identifiers resolved at Lambda cold start)
    secrets_tavily_api_key: str | None = Field(
        default=None,
        validation_alias="SECRETS_TAVILY_API_KEY",
        description="Secrets Manager secret name/ARN holding the Tavily API key.",
    )
    secrets_redis_credentials: str | None = Field(
        default=None,
        validation_alias="SECRETS_REDIS_CREDENTIALS",
        description="Secrets Manager secret name/ARN holding Redis credentials.",
    )

    # Retrieval Tuning (Phase 3B)
    default_top_k: int = int(
        os.getenv("DEFAULT_TOP_K", "10")
    )  # Default number of context chunks for retrieval
    search_comparison_top_k: int = int(
        os.getenv("SEARCH_COMPARISON_TOP_K", "2")
    )  # Top-k for product comparison searches (optimized for speed)
    embedding_cache_ttl: int = int(
        os.getenv("EMBEDDING_CACHE_TTL", "3600")
    )  # Time-to-live for cached embeddings in seconds (3600 = 1 hour)

    # Application Configuration
    log_level: str = "INFO"
    batch_size: int = 10
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    api_port: int = 8000  # API server port (reads API_PORT from .env, defaults to 8000)
    enable_cache_warmup: bool = False  # Enable/disable response cache warmup on startup (reads ENABLE_CACHE_WARMUP from .env)

    # Input Validation Configuration
    min_message_length: int = Field(
        default=2,
        validation_alias="MIN_MESSAGE_LENGTH",
        description="Minimum message length in characters (configurable)",
    )
    max_message_length: int = Field(
        default=5000,
        validation_alias="MAX_MESSAGE_LENGTH",
        description="Maximum message length in characters (API DoS protection)",
    )
    enable_html_sanitization: bool = Field(
        default=True,
        validation_alias="ENABLE_HTML_SANITIZATION",
        description="Enable HTML sanitization using bleach library",
    )
    web_search_timeout: int = 10  # Web search request timeout in seconds
    enable_web_search_supplement: bool = Field(
        default=False,
        validation_alias="ENABLE_WEB_SEARCH_SUPPLEMENT",
    )  # Add web search results as supplementary sources to KB results (off by default)
    web_search_fallback_threshold: float = Field(
        default=0.15,  # Much more restrictive - only fallback when KB truly has no good content
        validation_alias="WEB_SEARCH_FALLBACK_THRESHOLD",
    )  # Minimum average KB relevance score (0-1) before triggering web search fallback (default: 0.15, was 0.5)
    answer_grounding_threshold: float = Field(
        default=0.35,
        validation_alias="ANSWER_GROUNDING_THRESHOLD",
        description=(
            "Minimum fraction (0-1) of a generated answer's content words that "
            "must be supported by retrieved sources before the answer is flagged "
            "as low-grounding (possible hallucination) and annotated with a caveat."
        ),
    )  # Post-generation grounding check threshold (anti-hallucination)
    answer_confidence_threshold: float = Field(
        default=0.45,
        validation_alias="ANSWER_CONFIDENCE_THRESHOLD",
        description=(
            "Heuristic confidence (0-1) below which a generated answer is annotated "
            "with a low-confidence caveat. Applied only when the (stronger) "
            "grounding caveat did not already fire, so the two never stack."
        ),
    )  # Low-confidence caveat threshold (anti-hallucination, soft signal)
    grounding_retry_enabled: bool = Field(
        default=True,
        validation_alias="GROUNDING_RETRY_ENABLED",
        description=(
            "When True, a KB answer that fails the grounding check triggers one "
            "retrieval retry with a widened top_k before the low-grounding caveat "
            "is applied (anti-hallucination soft steer). Set False to disable."
        ),
    )  # One-shot grounding retry toggle (anti-hallucination, soft steer)
    grounding_retry_top_k_multiplier: int = Field(
        default=2,
        ge=1,
        le=10,
        validation_alias="GROUNDING_RETRY_TOP_K_MULTIPLIER",
        description=(
            "Factor applied to top_k on the grounding retry (capped at 50, the "
            "handler's max). Only used when grounding_retry_enabled is True."
        ),
    )  # Widened-retrieval multiplier for the grounding retry
    tavily_api_key: str | None = Field(
        default=None,
        validation_alias="TAVILY_API_KEY",
    )  # Tavily API key for web search (reads TAVILY_API_KEY from .env)

    # Follow-ups: how many recent user questions are joined into the standalone
    # search text (scope check, embedding, KB search).
    followup_user_turns: int = Field(
        default=3,
        ge=1,
        le=20,
        validation_alias="FOLLOWUP_USER_TURNS",
        description="Recent user questions joined for follow-up retrieval and scope (1-20).",
    )

    # Scope gate: minimum cosine similarity between the query embedding and the
    # in-scope anchor descriptions (src/agents/guardrails.py). Unset uses the
    # mode default, calibrated on eval/scope_labels.jsonl and eval/scope_heldout.jsonl.
    scope_similarity_threshold: float | None = Field(
        default=None,
        validation_alias="SCOPE_SIMILARITY_THRESHOLD",
        description="Scope embedding threshold. Default 0.35 serverless (Titan PCA), 0.50 local (nomic).",
    )

    scope_followup_floor: float | None = Field(
        default=None,
        validation_alias="SCOPE_FOLLOWUP_FLOOR",
        description=(
            "Minimum scope similarity of a follow-up's raw question on its own. "
            "Default 0.40 local (nomic), 0.18 serverless (Titan PCA). Calibrated on "
            "eval/scope_labels.jsonl and checked on eval/scope_heldout.jsonl."
        ),
    )

    @property
    def resolved_scope_followup_floor(self) -> float | None:
        """Return the configured follow-up floor, or the default for the active mode."""
        if self.scope_followup_floor is not None:
            return self.scope_followup_floor
        if self.deployment_mode == "serverless":
            return 0.18  # calibrated on Titan PCA embeddings (see the field description)
        return 0.40

    @property
    def resolved_scope_threshold(self) -> float:
        """Return the configured scope threshold, or the default for the active mode."""
        if self.scope_similarity_threshold is not None:
            return self.scope_similarity_threshold
        return 0.35 if self.deployment_mode == "serverless" else 0.50

    # AWS Configuration (optional)
    aws_region: str | None = "us-east-1"
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None


def get_settings() -> Settings:
    """Get application settings."""
    return Settings()
