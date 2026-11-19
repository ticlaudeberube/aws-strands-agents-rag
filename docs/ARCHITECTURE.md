# Architecture

The current codebase has two `DEPLOYMENT_MODE` values (`local` and `serverless`) with the same core Strands workflow. `serverless` runs as serverless-local or AWS (cloud):

- Local mode: FastAPI + Ollama + local OpenSearch container
- Serverless-local: the `serverless` code path against local DynamoDB Local, OpenSearch, and Redis containers, with real Bedrock calls
- AWS (cloud) mode: CloudFront/S3 frontend, Cognito, API Gateway, VPC-attached Lambda, Bedrock, OpenSearch Serverless, ElastiCache, DynamoDB, and CloudWatch/X-Ray observability

## Shared workflow

```text
User query
  -> topic check and security check (graph nodes, keyword and pattern checks)
  -> route_rag_query: follow-up search text, embedding scope gate (embedding anchors)
  -> cache -> KB -> web (shared_route)
     -> retrieval backend (hybrid BM25 + vector k-NN by default; HYBRID_SEARCH_ENABLED)
     -> answer generation
     -> grounding check
          -> weak? one widened-retrieval retry, then caveat if still weak
     -> source output
```

The graph built by `create_rag_graph` is the shared application flow. The grounding retry and the
scope and security checks are anti-hallucination defenses; see
[docs/ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md) (Layers 3 and 4) for the
full design.

Follow-up questions (requests with prior turns) are handled in the shared router.
The router builds one standalone search text from the most recent
`FOLLOWUP_USER_TURNS` user questions (default 3) and the current question. That
text drives the scope check, embedding, and KB search. Follow-ups skip every cache
layer. Generation sees a transcript of recent turns. A model that rewrites
the follow-up was evaluated and not adopted; the join did better (see
[EVAL_RESULTS.md](EVAL_RESULTS.md#multi-hop-condenser-evaluation)). The difference
between modes is the backend wiring, not the agent logic itself.
The graph uses a vector-store role rather than requiring one vendor's product.
OpenSearch is the vector engine in both modes — a local OpenSearch container for
local mode and OpenSearch Serverless for AWS mode; another provider needs a
compatible adapter and configuration.

Local mode routes answering through the same backend-agnostic `shared_route`
pipeline the serverless Lambda uses (via `LocalOpenSearchAgent`), giving dev/prod
parity on the OpenSearch engine. Embeddings stay Ollama (768-dim) locally and
Bedrock in serverless. `LOCAL_VECTOR_BACKEND` selects the local engine and
currently accepts only `opensearch`. See
[docs/GETTING_STARTED.md](GETTING_STARTED.md) for the setup steps.

Knowledge-base retrieval uses hybrid search by default: a vector k-NN search
and a BM25 search on chunk text are run separately and combined by weighted
Reciprocal Rank Fusion. `HYBRID_SEARCH_BM25_WEIGHT` and
`HYBRID_SEARCH_VECTOR_WEIGHT` weight the ranked lists, not the OpenSearch
similarity scores. The response order follows the fused RRF score, while
`distance` retains the raw vector score when available; lexical-only results
have no vector `distance`. The web-search fallback threshold continues to use
the average numeric vector relevance, not the RRF ranking score.

Local and serverless vector searches share the `VECTORDB_SEARCH_EF` recall
knob (OpenSearch `ef_search`, clamped to at least `top_k`). Optional metadata
filters are applied to both the vector and lexical searches when provided;
retrieval remains unfiltered by default. The semantic response-cache index
continues to use vector-only search. See
[docs/GETTING_STARTED.md](GETTING_STARTED.md) for configuration and tuning.

## Knowledge base

The knowledge base is the Milvus product documentation, downloaded to
`document_loaders/milvus_docs/en` and indexed into OpenSearch (`rag-kb`). The
application answers questions about Milvus from that text. The directory name is
historical.

## Frameworks

**Strands Agents** (`strands-agents`) is an open-source Python SDK for building LLM agents. This project uses it in two places:

- `topic_agent` and `security_agent` in `src/agents/strands_graph_agent.py` are `strands.Agent` instances. Each has a system prompt, a fast model, and no tools (`tools=[]`). They classify a question as in scope or safe.
- The Lambda package installs the `strands-agents[otel]` extra. The ADOT wrapper instruments it at runtime (see the OpenTelemetry section in [ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md)).

The three-node flow is not Strands' multi-agent graph. `create_rag_graph` in the same file builds the node and edge definitions in project code. Retrieval, caching, grounding, web fallback, and answer generation call the project's own clients (`OllamaClient` or `BedrockClient`) directly. No Strands tool or `@tool` function is used.

**AgentCore** is an AWS managed service for running agents, with runtime, memory, gateway, and identity features. This project does not deploy it. The Terraform deploys the Lambda handler (`src.agents.agentcore_handler.lambda_handler`) directly. The handler code is in `src/agents/agentcore_handler.py`.

## Local mode

Local mode is the default path for development and debugging.

- FastAPI app in `api_server.py`
- Ollama for LLM and embeddings
- A local OpenSearch container for retrieval
- Docker Compose for the consolidated `agentcore-rag` local stack

## AWS (cloud) mode

AWS (cloud) mode uses `DEPLOYMENT_MODE=serverless` against the stack deployed to `us-east-1` using Terraform automation (https://d2coghxlhdlkyr.cloudfront.net/). The standard AWS-style diagram below is an AWS MCP read-only snapshot of observed resources, with the repository-defined local boundaries shown separately. It is not a deployment procedure; see [DEPLOYMENT.md](DEPLOYMENT.md) for deployment operations and [AWS_DEPLOYMENT_GAPS.md](AWS_DEPLOYMENT_GAPS.md) for known gaps.

- Regional API Gateway REST API, with Cognito user-pool authorization for chat requests
- VPC-attached chat and document-indexing Lambda functions
- Bedrock for inference and embeddings
- OpenSearch Serverless for vector search
- ElastiCache Redis for caching and DynamoDB for session, analytics, and thresholds
- CloudFront and a private S3 bucket for the static frontend and ingestion documents

### AWS architecture diagram

![High-level AWS architecture diagram](assets/aws-architecture/strands-rag-aws-architecture.svg)

The diagram shows the browser request path and the core RAG flow across the main AWS services.
It omits resource IDs, endpoints, alarms, secrets, and tables. Source:
[Graphviz DOT](assets/aws-architecture/strands-rag-aws-architecture.dot). Resource-level detail is in
[DETAILED_DEPLOYMENT_REFERENCE.md](DETAILED_DEPLOYMENT_REFERENCE.md).

### Bedrock Guardrails

The Terraform stack creates a versioned Bedrock Guardrail and injects its ID and version into the
Lambda environment. The topics below apply to serverless mode. Local mode does not call Bedrock
Guardrails.

- **Runtime checks:** when both the ID and version are set, the router calls `ApplyGuardrail` on
  the input and on the generated answer. Converse requests carry no `guardrailConfig`, so each
  check runs once.
- **Blocked answers:** a blocked answer returns a `guardrail` tier result, with no retry and no
  cache write. API errors are not ignored.
- **Content filters:** prompt attack (input, strength HIGH), hate and misconduct (input and output,
  strength MEDIUM).
- **PII:** email addresses are anonymized. US Social Security numbers, Canadian Social Insurance
  numbers, and Canadian health numbers are blocked.
- **Grounding and relevance:** contextual checks compare the answer with the retrieved chunks. Both
  thresholds default to `0.7`.
- **Topic scope:** enforced by the in-code scope gate, not by a Bedrock denied topic.
- **Tracing:** the application does not request guardrail traces.
- **Policy notes:** [GETTING_STARTED.md](GETTING_STARTED.md#bedrock-guardrails-serverless) covers
  the full policy and sensitive-data handling.

## Mode selection

The switch is controlled by `DEPLOYMENT_MODE` in `.env` and `src/config/settings.py`:

```env
DEPLOYMENT_MODE=local
# or
DEPLOYMENT_MODE=serverless
```

`DEPLOYMENT_MODE` is the only mode switch.

## Runtime responsibilities

- `api_server.py` exposes the OpenAI-compatible REST API
- `src/config/settings.py` selects the active backend stack
- `src/agents/strands_graph_agent.py` builds the shared graph (`create_rag_graph`) and the topic/security/RAG routing
- `src/agents/local_opensearch_agent.py` is the local-mode agent facade over `shared_route`
- `src/agents/guardrails.py` runs the security screen and the embedding scope gate, for both local and serverless modes (see [docs/ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md) Layer 4)
- `src/tools/` contains the retrieval, embedding, cache, and web-search clients
- The app captures sources and response metadata for the frontend and API callers

## Practical guidance

Use local mode when:
- you are developing locally
- you want to save hosting and inference money
- You need offline imporved confidentiality
- You need to measure answer quality and latency with the evaluation harness
- you need quick demos

Use the serverless code path (AWS (cloud) or serverless-local) when:
- you need a cloud managed infrastructure
- you need the deployed dev/cloud stack or an approved staging/production deployment

See [docs/GETTING_STARTED.md](GETTING_STARTED.md) and [docs/API_SERVER.md](API_SERVER.md) for concrete setup instructions.
