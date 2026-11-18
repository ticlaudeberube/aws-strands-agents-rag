# Architecture

The current codebase has two `DEPLOYMENT_MODE` values (`local` and `serverless`) with the same core Strands workflow. `serverless` runs as serverless-local or AWS (cloud):

- Local mode: FastAPI + Ollama + local OpenSearch container
- Serverless-local: the `serverless` code path against local DynamoDB Local, OpenSearch, and Redis containers, with real Bedrock calls
- AWS (cloud) mode: API Gateway + VPC-attached Lambda + Bedrock + OpenSearch Serverless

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

AWS (cloud) mode uses `DEPLOYMENT_MODE=serverless` against the Terraform-deployed stack. The graph below reflects the
Terraform-defined stack. The initial cloud deployment is still pending; see
[AWS_DEPLOYMENT_GAPS.md](AWS_DEPLOYMENT_GAPS.md).

- Regional API Gateway REST API, with Cognito user-pool authorization for chat requests
- VPC-attached chat and document-indexing Lambda functions
- Bedrock for inference and embeddings
- OpenSearch Serverless for vector search
- ElastiCache Redis for caching and DynamoDB for session, analytics, and thresholds
- CloudFront and a private S3 bucket for the static frontend and ingestion documents

### AWS serverless architecture graph

```mermaid
flowchart LR
  user([Browser / user])

  subgraph aws["AWS Region"]
    direction LR

    subgraph edge["Frontend, identity, and API"]
      cf["Amazon CloudFront<br/>HTTPS SPA"]
      apiwaf["AWS WAFv2<br/>regional rate limit"]
      apigw["API Gateway<br/>regional REST API<br/>default stage"]
      cognito["Amazon Cognito<br/>Managed login + User Pool"]
      health["GET /health<br/>mock response"]
      chatroute["POST /chat<br/>JWT required"]
    end

    frontendbucket[("Amazon S3<br/>private frontend/documents bucket")]
    artifactbucket[("Amazon S3<br/>private Lambda artifact bucket<br/>encrypted + versioned")]

    subgraph vpc["VPC · private multi-AZ subnets · no NAT or IGW"]
      chat["AWS Lambda<br/>chat / RAG graph"]
      indexing["AWS Lambda<br/>document indexing"]
      diagnostic["AWS Lambda<br/>private AOSS diagnostic<br/>inspect-only · opt-in"]
      cacheprime["AWS Lambda<br/>private cache prime<br/>dev-only · opt-in"]
      redis[("Amazon ElastiCache<br/>Redis · TLS")]
      aossvpce["AOSS interface<br/>VPC endpoint"]
      bedrockvpce["Bedrock Runtime interface<br/>VPC endpoint"]
      secretsvpce["Secrets Manager interface<br/>VPC endpoint"]
      s3vpce["S3 gateway<br/>VPC endpoint"]
      ddbvpce["DynamoDB gateway<br/>VPC endpoint"]
    end

    opensearch[("Amazon OpenSearch Serverless<br/>vector collection<br/>VPC-only network policy")]
    bedrock["Amazon Bedrock<br/>foundation models + Guardrail"]
    sessionddb[("DynamoDB<br/>session history")]
    analyticsddb[("DynamoDB<br/>analytics / indexing dedup")]
    thresholdsddb[("DynamoDB<br/>runtime thresholds")]
    secrets["AWS Secrets Manager<br/>Tavily + Redis credentials"]
    iam["IAM Lambda execution role<br/>least-privilege policies"]
    diagnosticiam["IAM diagnostic role<br/>AOSS read-only data access"]
    cacheprimeiam["IAM cache-prime role<br/>rag-cache + Titan only"]
    logs["Amazon CloudWatch Logs<br/>Lambda log groups"]
    metrics["Amazon CloudWatch Metrics<br/>StrandsRAG / stage"]
    xray["AWS X-Ray<br/>active tracing"]
    alarm["CloudWatch alarms<br/>errors/total > 10 / 5 min<br/>guardrail blocks<br/>scope embedding errors"]
    sns["Amazon SNS<br/>optional alarm notifications"]

    cf -->|"OAC · frontend/ only"| frontendbucket
    user -->|"HTTPS · SPA"| cf
    user -->|"Automatic redirect"| cognito
    cognito -->|"Hosted sign-in · OAuth callback + tokens"| cf
    user -->|"HTTPS API request"| apiwaf
    apiwaf -->|"WAF-associated API stage"| apigw
    apigw -->|"GET /health"| health
    apigw -->|"POST /chat · Cognito JWT"| chatroute
    chatroute --> chat

    frontendbucket -->|"ObjectCreated · documents/"| indexing
    artifactbucket -. "content-addressed ZIP" .-> chat
    artifactbucket -. "content-addressed ZIP" .-> indexing
    artifactbucket -. "content-addressed ZIP" .-> diagnostic
    artifactbucket -. "content-addressed ZIP" .-> cacheprime
    indexing -->|"read uploaded object"| s3vpce
    s3vpce --> frontendbucket

    chat -->|"cache · TLS 6379"| redis
    chat -->|"vector / hybrid search"| aossvpce
    indexing -->|"embeddings + index writes"| aossvpce
    diagnostic -->|"read-only index metadata/counts"| aossvpce
    cacheprime -->|"Titan embeddings + ID-less cache writes"| aossvpce
    aossvpce --> opensearch

    chat --> bedrockvpce
    indexing --> bedrockvpce
    cacheprime --> bedrockvpce
    bedrockvpce -->|"inference, embeddings, guardrail"| bedrock

    chat --> ddbvpce
    indexing --> ddbvpce
    ddbvpce --> sessionddb
    ddbvpce --> analyticsddb
    ddbvpce --> thresholdsddb

    chat --> secretsvpce
    indexing --> secretsvpce
    secretsvpce --> secrets

    chat -. execution role .-> iam
    indexing -. execution role .-> iam
    diagnostic -. separate execution role .-> diagnosticiam
    cacheprime -. separate execution role .-> cacheprimeiam
    chat -. logs .-> logs
    indexing -. logs .-> logs
    diagnostic -. logs .-> logs
    cacheprime -. logs .-> logs
    chat -. custom metrics .-> metrics
    indexing -. custom metrics .-> metrics
    chat -. active tracing .-> xray
    indexing -. active tracing .-> xray
    diagnostic -. active tracing .-> xray
    cacheprime -. active tracing .-> xray
    metrics --> alarm
    alarm -. optional action .-> sns
  end
```

The REST API's health route is a public mock integration and does not invoke
Lambda. The named `default` stage is protected by the regional WAF web ACL, and
stage throttling provides the 100-rps control. The Lambda deployment ZIP is
uploaded to a separate encrypted, versioned, public-blocked S3 artifact bucket;
its content-addressed object is used by both functions. The frontend/documents
bucket remains separate: CloudFront's origin access control reads only
`frontend/`, while S3 object creation under `documents/` invokes the indexing
Lambda. Lambda traffic to Bedrock, OpenSearch Serverless, Secrets Manager, S3,
and DynamoDB uses the VPC endpoints shown; Redis is reached directly inside the
VPC. Redis and OpenSearch are not publicly reachable. The optional AOSS diagnostic Lambda uses the same private subnets, security group, artifact ZIP, AOSS
endpoint, CloudWatch Logs, and active X-Ray path, but has a separate role with
only AOSS metadata/count permissions. The dev-only cache-prime Lambda uses the
same private VPC path and package but a separate role scoped to `rag-cache` and
Titan v1 embeddings. It accepts only a bounded packaged source and exact
approval token, performs no delete/recreate, and is invoked through the AWS
control plane. Neither operator Lambda is connected to API Gateway or has a
public invoke permission. The frontend has no username/password
form: an unauthenticated browser session redirects to Cognito managed login,
which returns to
the registered frontend callback. Sign-up is invite-only. See [AUTHENTICATION.md](AUTHENTICATION.md) for the
sign-in flow, user management and token handling. Local development bypasses auth entirely, with no Cognito
sign-in and no JWT check.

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
- you need the production cloud stack

See [docs/GETTING_STARTED.md](GETTING_STARTED.md) and [docs/API_SERVER.md](API_SERVER.md) for concrete setup instructions.
