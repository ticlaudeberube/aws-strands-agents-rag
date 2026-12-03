# Implementation Plan: Weaviate Provider + Graph RAG

## Problem Statement
The current OpenSearch deployment is too expensive for the use case. We need a cost-effective alternative that also supports Graph RAG for better context management and responses.

## Requirements
- Scale: < 10K documents, low QPS
- Hybrid retrieval: vector search + graph traversal
- Self-hosted/local-first, migration-ready to cloud
- Cost-effective vs. OpenSearch

## Background
Based on codebase analysis, OpenSearch is currently used for:
- **rag-kb index**: 768-dim HNSW vector search for knowledge base retrieval
- **rag-cache index**: Semantic response cache with cosine similarity
- **Hybrid search**: BM25 + vector k-NN with Reciprocal Rank Fusion (RRF)

The project switched from Milvus to OpenSearch for AWS parity. Now exploring Weaviate as a lighter, cost-effective alternative.

## Proposed Solution
Replace OpenSearch with **Weaviate** via a provider abstraction pattern:
1. Keep OpenSearch working via config (`VECTOR_DB_PROVIDER=opensearch`)
2. Add Weaviate as new provider (`VECTOR_DB_PROVIDER=weaviate`)
3. Add Graph RAG layer with `GRAPH_RAG_ENABLED=true`

## Task Breakdown

### Task 1: Define vector store provider interfaces
- **Objective**: Formalize the VectorStore and SemanticCache protocols
- **Implementation**: Review src/tools/interfaces.py, ensure both providers implement the same methods
- **Test**: Existing OpenSearch tests pass with protocol
- **Demo**: Interface contract is clear

### Task 2: Create Weaviate provider implementing the same interfaces
- **Objective**: Add Weaviate as a drop-in replacement for OpenSearch
- **Implementation**:
  - Create src/tools/providers/weaviate_provider.py
  - Implement all VectorStore and SemanticCache methods
  - Use same HNSW config (768-dim, cosine similarity)
  - Support both local (Docker) and cloud modes
- **Test**: Unit tests for each method
- **Demo**: Weaviate client indexes and searches like OpenSearch

### Task 3: Create vector store factory
- **Objective**: Config-driven provider selection
- **Implementation**:
  - Create src/tools/vector_store_factory.py
  - Read VECTOR_DB_PROVIDER from settings ("opensearch" or "weaviate")
  - Factory returns the appropriate client instance
  - Keep existing settings (host, port, index names) working for both
- **Test**: Switching VECTOR_DB_PROVIDER returns different client
- **Demo**: Change one env var, app uses different backend

### Task 4: Add Weaviate to docker-compose for local dev
- **Objective**: Local Weaviate container
- **Implementation**:
  - Add weaviate service to docker/docker-compose.yml
  - Configure port 8080 (HTTP)
- **Test**: Container starts and responds to health check
- **Demo**: Weaviate dashboard accessible (if available)

### Task 5: Add knowledge graph storage
- **Objective**: Graph structure for entity-relationship extraction
- **Implementation**:
  - Create src/tools/graph_store.py
  - Simple SQLite (local) / can extend to PostgreSQL (cloud)
  - Tables: entities, relationships
  - Methods: add_entity, add_relationship, get_related_entities, find_entities_in_text
- **Test**: CRUD operations on entities/relationships
- **Demo**: Add "AWS" entity, relate to "Lambda" entity, query returns relationship

### Task 6: Implement Graph RAG retriever
- **Objective**: Hybrid retrieval combining vector search + graph traversal
- **Implementation**:
  - Create src/tools/graph_rag_retriever.py
  - Flow: vector_search -> extract_entities -> graph_traversal -> expand_context
  - Returns combined context with sources from both paths
- **Test**: Integration test with indexed docs
- **Demo**: Query returns vector matches + related entities from graph

### Task 7: Wire provider into existing agent
- **Objective**: Agent uses factory-provided backend
- **Implementation**:
  - Update local_opensearch_agent.py to use factory
  - Add GRAPH_RAG_ENABLED setting to toggle hybrid mode
  - Existing code paths remain unchanged
- **Test**: Chat works with both OpenSearch and Weaviate
- **Demo**: Switch VECTOR_DB_PROVIDER, chat continues working

### Task 8: Update config and docs
- **Objective**: Document new options
- **Implementation**:
  - Add VECTOR_DB_PROVIDER, WEAVIATE_HOST, WEAVIATE_PORT to settings
  - Update .env.example
  - Update docs/GETTING_STARTED.md with provider selection
  - Add docs/GRAPH_RAG.md explaining the feature
- **Test**: Settings load correctly
- **Demo**: User reads docs and configures Weaviate

## Key Benefits
- OpenSearch stays functional - just set VECTOR_DB_PROVIDER=opensearch
- Weaviate added as option - set VECTOR_DB_PROVIDER=weaviate
- No changes needed to existing loaders
- Graph RAG is an optional enhancement on top

## Configuration
- `VECTOR_DB_PROVIDER`: "opensearch" | "weaviate" (default: opensearch)
- `WEAVIATE_HOST`: localhost (default)
- `WEAVIATE_PORT`: 8080 (default)
- `GRAPH_RAG_ENABLED`: true | false (default: false)
---

## Implementation Plan: Weaviate Provider + Vector DB Terraform Restructure

### Problem Statement
Replace expensive OpenSearch Serverless with cost-effective Weaviate Cloud (WCS Free tier), using provider abstraction for easy switching.

---

### Part 1: Code Changes (Tasks 1-3)

**Task 1: Define vector store provider interfaces**
- Review existing `src/tools/interfaces.py` for current contracts
- Add `VectorStore` protocol with methods:
  - `add_documents(documents: list[dict]) -> None`
  - `search(query: str, top_k: int) -> list[dict]`
  - `delete(document_ids: list[str]) -> None`
  - `get_documents(ids: list[str]) -> list[dict]`
- Add `SemanticCache` protocol with methods:
  - `get(key: str) -> str | None`
  - `set(key: str, value: str, ttl: int) -> None`
  - `delete(key: str) -> None`
  - `clear() -> None`
- Test: Existing OpenSearch code satisfies the protocols
- Demo: Clear interface contract documented

**Task 2: Create Weaviate provider**
- Create `src/tools/providers/weaviate_provider.py`
- Implement VectorStore protocol:
  - Connect to WCS cluster (or local Docker for dev)
  - Use HNSW vector index with 768-dim vectors (or 1536 to match embeddings)
  - Support CRUD operations
- Implement SemanticCache protocol:
  - Use Weaviate's built-in BM25 or vector search for cache lookups
  - Handle TTL with Weaviate properties
- Support both local (Docker: `http://localhost:8080`) and WCS cloud modes
- Handle authentication (API key for WCS, no auth for local)
- Test: Unit tests for each protocol method
- Demo: Index documents, search, and cache work identically to OpenSearch

**Task 3: Create vector store factory**
- Create `src/tools/vector_store_factory.py`
- Read `VECTOR_DB_PROVIDER` from settings ("opensearch" or "weaviate")
- Factory returns appropriate client: `OpenSearchClient` or `WeaviateProvider`
- Pass settings (hosts, ports, index names) to appropriate provider
- Test: Toggle `VECTOR_DB_PROVIDER` env var returns different provider
- Demo: Single config change switches entire backend

---

### Part 2: Terraform Changes

**Restructure existing Terraform to separate vector DBs:**

```
infrastructure/terraform/
├── main/                           # Lambdas, API, Cognito, CloudFront (current root)
├── vector-dbs/
│   ├── aoss/
│   │   ├── main.tf                 # Collection, access policy, index config
│   │   ├── variables.tf
│   │   ├── outputs.tf
│   │   └── environments/
│   │       ├── dev.tfvars
│   │       ├── staging.tfvars
│   │       └── prod.tfvars
│   └── weaviate/
│       ├── main.tf                 # WCS Free tier cluster via provider
│       ├── variables.tf
│       ├── outputs.tf
│       └── environments/
│           ├── dev.tfvars          # Use WCS free tier
│           ├── staging.tfvars
│           └── prod.tfvars
```

**Weaviate Terraform (weaviate/):**
- Use `weaviate/weaviate` provider (or REST API via null_resource/http)
- Create WCS cluster: Free tier (500MB, 500 QPS)
- Output: `weaviate_endpoint`, `weaviate_api_key` (from WCS console)
- State: Independent S3 state per stage

**AOSS Terraform (aoss/):**
- Move existing AOSS config from root to `vector-dbs/aoss/`
- Keep current collection ID reference pattern
- Output: `aoss_endpoint`, `aoss_collection_id`

**Main Stack Updates:**
- Replace hardcoded AOSS references with Terraform data sources
- Example: `data "terraform_remote_state" "weaviate" { ... }`
- Or use SSM Parameter Store for dynamic endpoint resolution

---

### Configuration

**Environment Variables:**
- `VECTOR_DB_PROVIDER`: "opensearch" | "weaviate" (default: opensearch)
- `WEAVIATE_HOST`: Weaviate endpoint URL
- `WEAVIATE_API_KEY`: WCS API key (or leave empty for local)
- `WEAVIATE_INDEX_NAME`: "rag-kb" (default)
- `GRAPH_RAG_ENABLED`: true | false (default: false)

**Files to Update:**
- `src/config/settings.py` - Add new settings
- `.env.example` - Document new variables
- `docs/GETTING_STARTED.md` - Provider selection guide
- `docker/docker-compose.yml` - Add local Weaviate container

---

### Dependencies
- Task 1 before Task 2
- Task 2 before Task 3
- Terraform restructure independent but needed before production Weaviate deployment
