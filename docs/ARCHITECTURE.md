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
layer. Generation sees a transcript of recent turns. A condenser that rewrites
the follow-up with a model was removed: it did not beat the join on the eval (see
[EVAL_LOCAL.md](EVAL_LOCAL.md#multi-hop-condenser-evaluation)). The difference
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

**Strands Agents** (`strands-agents`, pinned to `>=1.27.0` in `pyproject.toml`) is an open-source Python SDK for building LLM agents. This project uses it in two places:

- `topic_agent` and `security_agent` in `src/agents/strands_graph_agent.py` are `strands.Agent` instances. Each has a system prompt, a fast model, and no tools (`tools=[]`). They classify a question as in scope or safe.
- The Lambda package installs the `strands-agents[otel]` extra. The ADOT wrapper instruments it at runtime (see the OpenTelemetry section in [ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md)).

The three-node flow is not Strands' multi-agent graph. `create_rag_graph` in the same file builds the node and edge definitions in project code. Retrieval, caching, grounding, web fallback, and answer generation call the project's own clients (`OllamaClient` or `BedrockClient`) directly. No Strands tool or `@tool` function is used.

**AgentCore** is an AWS managed service for running agents, with runtime, memory, gateway, and identity features. This project does not deploy it. The Terraform deploys the Lambda handler (`src.agents.agentcore_handler.lambda_handler`) directly. The source package keeps the handler in `src/agents/agentcore_handler.py`; the name remains in the Docker Compose project name (`agentcore-rag`) and in the `bedrock-agentcore` MCP server, which gives Kiro access to AgentCore documentation and resources during development.

## Local mode

Local mode is the default path for development and debugging.

- FastAPI app in `api_server.py`
- Ollama for LLM and embeddings
- A local OpenSearch container for retrieval
- Docker Compose for the consolidated `agentcore-rag` local stack

## AWS (cloud) mode

AWS (cloud) mode uses `DEPLOYMENT_MODE=serverless` against the deployed `dev` stack in `us-east-1`. The standard AWS-style diagram below is an AWS MCP read-only snapshot of observed resources, with the repository-defined local boundaries shown separately. It is not a deployment procedure; see [DEPLOYMENT.md](DEPLOYMENT.md) for deployment operations and [AWS_DEPLOYMENT_GAPS.md](AWS_DEPLOYMENT_GAPS.md) for known gaps.

- Regional API Gateway REST API, with Cognito user-pool authorization for chat requests
- VPC-attached chat and document-indexing Lambda functions
- Bedrock for inference and embeddings
- OpenSearch Serverless for vector search
- ElastiCache Redis for caching and DynamoDB for session, analytics, and thresholds
- CloudFront and a private S3 bucket for the static frontend and ingestion documents

### AWS architecture diagram

The primary diagram is a high-level presentation view of the AWS deployment. It shows the browser request path and the core RAG flow through the major AWS services without resource IDs, endpoint details, alarms, secrets, tables, local-mode internals, or evidence annotations.

The editable source is [Graphviz DOT](assets/aws-architecture/strands-rag-aws-architecture.dot). The rendered display artifact is available as [SVG](assets/aws-architecture/strands-rag-aws-architecture.svg) and [PNG](assets/aws-architecture/strands-rag-aws-architecture.png).

The service symbols are bundled from the [official AWS Architecture Icons](https://aws.amazon.com/architecture/icons/) set. The DOT source references bundled PNG renders so Graphviz can reproduce the diagram locally; the original SVG icon assets remain in `assets/aws-architecture/icons/` for inspection and reuse.

![High-level AWS architecture diagram](assets/aws-architecture/strands-rag-aws-architecture.svg)

For implementation and deployment evidence only, the [detailed Graphviz source](assets/aws-architecture/strands-rag-aws-architecture-detailed.dot), [detailed SVG](assets/aws-architecture/strands-rag-aws-architecture-detailed.svg), and [detailed PNG](assets/aws-architecture/strands-rag-aws-architecture-detailed.png) preserve the earlier resource-level view. The detailed artifacts are reference material, not the primary presentation diagram.

### Detailed deployment reference

The detailed reference distinguishes observed deployed resources from local-only components and from Terraform-intended or unconfirmed relationships. The deployed inventory is the `dev` environment in `us-east-1`, inspected read-only through the connected AWS MCP server. Repository evidence comes from the Terraform modules and the shared graph implementation. The detailed reference does not claim that the logical `rag-kb` or `rag-cache` indexes contain data.

The deployed dev/cloud path is Browser → CloudFront and private S3 frontend → Cognito managed login → regional API Gateway REST API → chat Lambda → shared topic/security/RAG graph → Bedrock, OpenSearch Serverless, Redis, DynamoDB, Secrets Manager, and observability. S3 `documents/` object creation invokes the indexing Lambda. The deployed cache-prime Lambda is shown as an operator-only path. AgentCore, a diagnostic or repair Lambda, SNS alarm actions, NAT, and an internet gateway are not shown as deployed components because the inspection did not find them.

The live inspection left one relationship unresolved. The AOSS network policy returned `AllowFromPublic=true` and a source VPC endpoint that differs from the active managed endpoint, so the detailed reference does not label AOSS access as confirmed private-only. The `strands-rag-dev-waf` Web ACL is confirmed on the API Gateway `default` stage; CloudFront has no WebACL ID, so WAF is not associated with CloudFront.

The REST API's `/health` route is a public mock integration and does not invoke Lambda. The observed `default` stage also exposes Cognito-authorized `/chat`, `GET /cache/questions` (both proxying to the chat Lambda), and CORS `OPTIONS` routes. CloudFront distribution `E396PGKL9XA204` reads the private S3 bucket through SigV4 Origin Access Control for the `frontend/` prefix; S3 object creation under `documents/` invokes the indexing Lambda. Lambda traffic to Bedrock, OpenSearch Serverless, Secrets Manager, S3, and DynamoDB uses the observed VPC endpoints. Redis is reached inside the VPC. The detailed reference leaves AOSS private-only access explicitly unconfirmed because live state does not match the Terraform-intended relationship. It shows the confirmed API Gateway `default` stage WAF association separately from CloudFront, which has no WebACL association.

The dev-only cache-prime Lambda is shown as an operator-only path and is not connected to API Gateway. The source package also contains an `agentcore_handler`, but AgentCore is not deployed; Terraform deploys Lambda directly. The frontend has no username/password form: an unauthenticated browser session redirects to Cognito managed login and returns to the registered frontend callback. Sign-up is invite-only. See [AUTHENTICATION.md](AUTHENTICATION.md) for the sign-in flow, user management, and token handling. Local development bypasses AWS authentication.

The synchronous cloud chat path records sanitized numeric timings for validation,
DynamoDB history and persistence, graph/RAG routing, and the available Bedrock,
Guardrail, Redis, and OpenSearch calls. Session persistence uses bounded
DynamoDB connect/read timeouts and total attempts. The handler checks Lambda's
remaining time before starting a write and fails open when the reserve is too
small or a write times out, preserving the computed response. CloudWatch
receives stage duration and stage-error metrics through EMF logging; direct
CloudWatch metric API publishing stays off the request critical path. Logs
contain no question text, answers, retrieved text, tokens, cookies, credentials,
or authorization values. The REST API Gateway integration limit is 29,000 ms,
independent of the Lambda timeout, so this persistence guard does not remove the
API Gateway synchronous ceiling. The browser contract remains synchronous while
normal cloud p95/p99 measurements are collected. A 202/status-polling queue is a
separately approved future migration, not an automatic timeout fix. Existing
evidence is deployment history and local validation unless a qualified
CloudWatch/X-Ray measurement says otherwise.


Both AWS Lambda functions use active X-Ray tracing, which does not depend on
ADOT. The Terraform `enable_otel` setting separately controls the chat Lambda's
`AWS_LAMBDA_EXEC_WRAPPER` variable. The wrapper may be enabled only after a
compatible ADOT Lambda layer is attached and verified to provide
`/opt/otel-instrument`; adding `aws-opentelemetry-distro` to the ZIP does not
create that `/opt` path. The dev stage sets `enable_otel = false` because the
deployed dev functions have no such layer. The chat and indexing functions
therefore start without the wrapper in dev while both retain X-Ray Active
tracing. Staging and production keep the existing default of `true` and need
the compatible layer before deployment.

### Bedrock Guardrails

The Terraform stack creates a versioned Bedrock Guardrail and injects its ID
and version into the Lambda environment. When serverless mode has both values,
the router calls `ApplyGuardrail` on the input and again on the generated
answer (the question as `query`, the answer as `guard_content`, retrieved chunks
as `grounding_source`). Converse requests carry no `guardrailConfig`, so each
check runs once. A blocked answer returns a `guardrail` tier result with no
retry and no cache write; API errors are not silently ignored.

The current Terraform policy includes prompt-attack, hate/misconduct, PII, and
contextual grounding/relevance filters. Topic scope is enforced by the
in-code scope gate, not by a Bedrock denied topic. Email addresses are
anonymized; configured US and Canadian identifiers are blocked. The grounding
and relevance thresholds default to `0.7`. Trace is disabled by default.
Local mode does not call Bedrock Guardrails. See
[docs/GETTING_STARTED.md](GETTING_STARTED.md#bedrock-guardrails-serverless) for
the full policy and sensitive-data notes.

## Mode selection

The switch is controlled by `DEPLOYMENT_MODE` in `.env` and `src/config/settings.py`:

```env
DEPLOYMENT_MODE=local
# or
DEPLOYMENT_MODE=serverless
```

This is the actual source of truth in the current project. There is no supported legacy `use_agentcore` toggle in the live configuration.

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
- you want Ollama with a local OpenSearch vector DB
- you need offline or quick demos

Use the serverless code path (AWS (cloud) or serverless-local) when:
- you are deploying to AWS
- you want Bedrock/OpenSearch managed infrastructure
- you need the deployed dev/cloud stack or an approved staging/production deployment

See [docs/GETTING_STARTED.md](GETTING_STARTED.md) and [docs/API_SERVER.md](API_SERVER.md) for concrete setup instructions.
