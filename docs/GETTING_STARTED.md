# Getting Started

`DEPLOYMENT_MODE` in `.env` and `src/config/settings.py` selects one of two values: `local` or `serverless`. The `serverless` value covers two setups, serverless-local and AWS (cloud).

## Deployment modes

Three runtime setups exist. They differ in where the backends run, not in the agent logic:

| Name | `DEPLOYMENT_MODE` | Where the backends run |
|------|-------------------|------------------------|
| Local | `local` | Ollama on the host, OpenSearch container, no AWS |
| Serverless-local | `serverless` | DynamoDB Local, OpenSearch, and Redis containers, with real Bedrock calls. See [SERVERLESS_LOCAL.md](SERVERLESS_LOCAL.md). |
| AWS (cloud) | `serverless` | Terraform-deployed stack in AWS (`us-east-1`). See [DEPLOYMENT.md](DEPLOYMENT.md). |

`serverless` names the managed-service code path. Serverless-local and AWS (cloud) both use it.

### Which mode to use

| Mode | Use when | Bedrock calls and cost | Security controls |
|---|---|---|---|
| Local | Developing or debugging; measuring answer quality and latency; quick demos; questions and documents must stay on your machine | None | Security screen and scope gate only. No Cognito sign-in, WAF, or Bedrock Guardrails. |
| Serverless-local | Testing the Lambda handler, Bedrock calls, and DynamoDB session history before a deploy | Yes. Each chat message costs money. Use it for a few targeted runs, not bulk evaluation. | Same code path as AWS. Bedrock Guardrails apply when the guardrail ID and version are set. No Cognito sign-in or WAF. |
| AWS (cloud) | Using the deployed app; running managed AWS services (API Gateway, Lambda, OpenSearch Serverless, ElastiCache, DynamoDB); changing an approved staging or production stack | Yes | Cognito sign-in, WAF on the API stage, and Bedrock Guardrails |

When a question uses web search, the query goes to Tavily (`api.tavily.com`) in every mode. In
local mode, that query leaves the machine.

### What costs money

| Mode | Free | Billed |
|------|------|--------|
| Local | Ollama (CPU, on the host), OpenSearch container, Docker | Optional Tavily web search (API key) |
| Serverless-local | DynamoDB Local, OpenSearch, and Redis containers | Bedrock inference and embeddings, per token, on every chat message. Optional Tavily web search. |
| AWS (cloud) | Gateway VPC endpoints (S3, DynamoDB) | Billed while the stack exists, even when idle: OpenSearch Serverless OCUs (`indexing_ocu` and `search_ocu` in each `.tfvars`), ElastiCache node hours, interface VPC endpoints (`aoss`, `bedrock-runtime`, `secretsmanager`) per hour per AZ, WAF, CloudWatch logs and alarms, Secrets Manager secrets, Cognito users. Lambda, API Gateway, DynamoDB, CloudFront, S3, and Bedrock are usage-based. |

Current sizing from the `.tfvars` files:

| Setting | dev | staging | prod |
|---------|-----|---------|------|
| OpenSearch OCUs (indexing / search) | 2 / 2 | 4 / 4 | 6 / 6 |
| Redis node type | `cache.t4g.small` | `cache.t4g.medium` | `cache.r6g.large` |
| Availability zones | 2 | 2 | 3 |

NAT gateway is disabled (`enable_nat_gateway = false`), so Lambda reaches AWS services through VPC endpoints. Check current prices in the AWS pricing pages for `us-east-1`. This document does not list dollar amounts.

### Keeping costs down

- Stop local containers you are not using: `docker compose stop`.
- In serverless-local, keep test runs short. Do not run evaluation sets against Bedrock unless you need the result.
- Do not source `.env.serverless-local` in the shell you use for local-mode runs. The Bedrock settings then override local mode. See [SERVERLESS_LOCAL.md](SERVERLESS_LOCAL.md).
- For AWS (cloud), tear down `dev` when you are not testing it. The OpenSearch OCU minimums and the ElastiCache node run whether or not traffic arrives. Run `terraform destroy` only with explicit approval for that stage.

## Local quick start

1. Copy the environment template:

```bash
cp .env.example .env
```

2. Set local mode:

```env
DEPLOYMENT_MODE=local
```

3. Start required services. Pull the Ollama models the defaults use, then start
   only OpenSearch. The compose file's `rag-api` service also publishes port 8000,
   which conflicts with `api_server.py`:

```bash
ollama pull llama3.2:1b
ollama pull nomic-embed-text:v1.5
docker compose -f docker/docker-compose.yml up -d opensearch
```

4. Start the API:

```bash
uv run python api_server.py
```

5. Verify the app:

```bash
curl http://localhost:8000/health
```

### Use a local chatbot client

The local setup supports two chatbot clients. Load documents into the local
OpenSearch index before asking knowledge-base questions; the ingestion commands
are in [Local vector backend (OpenSearch)](#local-vector-backend-opensearch).

- **Interactive CLI.** Run this from the repository root:

  ```bash
  uv run python chatbots/interactive_chat.py
  ```

  The CLI creates a `LocalOpenSearchAgent` directly. It connects to Ollama and
  a local OpenSearch container using the settings in `.env`; it does not call
  the FastAPI server. Ollama must be running with the configured generation and
  embedding models. The defaults are `llama3.2:1b` and `nomic-embed-text:v1.5`;
  override them with `OLLAMA_MODEL` and `OLLAMA_EMBEDDING_MODEL` in `.env` when
  needed. OpenSearch must also be running. The CLI supports `/help`,
  `/collections`, `/quit`, and `/exit`.

- **React web chatbot.** Node.js and npm are required. Keep
  `uv run python api_server.py` running in one terminal, then start the UI in
  another from the repository root:

  ```bash
  bash chatbots/build.sh dev
  ```

  Open [http://localhost:3000](http://localhost:3000). The `dev` helper installs
  `chatbots/react-chatbot` dependencies when `node_modules` is missing and runs
  the React development server. It does not start the API, Ollama, OpenSearch,
  or document ingestion. In local mode the browser connects to the API at
  `http://localhost:8000` by default and sends chat requests to
  `/v1/chat/completions`. Set `REACT_APP_API_HOST` and `REACT_APP_API_PORT`
  before starting the helper if the API uses another host or port.

For the client source and UI-specific options, see
[chatbots/README.md](../chatbots/README.md).

## Serverless quick start

1. Copy the environment template:

```bash
cp .env.example .env
```

2. Set serverless mode:

```env
DEPLOYMENT_MODE=serverless
```

3. Fill in the AWS values required by the current implementation, including:

```env
AWS_REGION=us-east-1
BEDROCK_INFERENCE_MODEL_ID=amazon.nova-lite-v1:0
BEDROCK_EMBEDDING_MODEL_ID=amazon.titan-embed-text-v1
OPENSEARCH_ENDPOINT=https://...
DYNAMODB_CHUNK_MANIFEST_TABLE=strands-rag-dev-chunk-manifest
REDIS_ENDPOINT=...
TAVILY_API_KEY=...
```

4. For serverless-local, follow [SERVERLESS_LOCAL.md](SERVERLESS_LOCAL.md). For AWS
   deployment, follow the approval-gated Terraform workflow in
   [DEPLOYMENT.md](DEPLOYMENT.md).

## Common commands

```bash
# local API
uv run python api_server.py

# local chat
uv run python chatbots/interactive_chat.py

# health check
curl http://localhost:8000/health
```

## Configuration

The settings file is the live source of truth for runtime selection:

- `src/config/settings.py`
- `.env.example` (every runtime variable is listed here with its default)

Key defaults in code: `llama3.2:1b` for Ollama generation, `nomic-embed-text:v1.5`
for Ollama embeddings, `amazon.nova-lite-v1:0` for Bedrock generation, and
`FOLLOWUP_USER_TURNS=3`. Local `.env` files may override them. The serverless
DynamoDB client uses bounded botocore calls by default:
`DYNAMODB_CONNECT_TIMEOUT_SECONDS=2`, `DYNAMODB_READ_TIMEOUT_SECONDS=3`, and
`DYNAMODB_MAX_ATTEMPTS=2` (including the initial attempt). These three settings
apply to the shared session-history client in the Lambda handler and in
serverless-local, including history reads and writes. The
`DYNAMODB_PERSISTENCE_MIN_REMAINING_MS=5000` setting is different: the handler
uses it only when a Lambda context reports remaining invocation time, so
serverless-local does not skip persistence based on that reserve. Local mode
does not use this serverless DynamoDB client. A write failure or skipped write
does not discard the already-computed answer.

The app does not rely on a legacy `use_agentcore` flag. The supported switch is `DEPLOYMENT_MODE`.

### Scope gate threshold

Queries are checked against eight in-scope anchor descriptions by embedding
similarity (see [ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md#layer-4--in-code-guardrails-security--scope-gate)).
Set `SCOPE_SIMILARITY_THRESHOLD` to override the mode default: `0.50` for local
(`nomic-embed-text`) and `0.35` for serverless (Titan). Change it only after
re-running `scripts/eval_scope.py` on both labeled sets.

Follow-ups also need their raw question to clear a floor on its own, so a
follow-up cannot pass only because an earlier in-scope turn is joined to it.
Set `SCOPE_FOLLOWUP_FLOOR` to override the default: `0.40` for local and `0.18` for
serverless (Titan). Both were calibrated on `eval/scope_labels.jsonl` and checked on
`eval/scope_heldout.jsonl`.

Refused questions (off-topic or security) are not kept as conversation history. The serverless
handler does not store them, and the local history drops them, so a later follow-up is not
joined to off-topic text.

### Follow-up history depth

`FOLLOWUP_USER_TURNS` (code default `3`, range 1-20) sets how many recent user
questions are joined into the search text for a follow-up. The same value applies
in local and serverless mode. The project `.env` and `.env.serverless-local` set it
to `10`, the value measured in [EVAL_LOCAL.md](EVAL_RESULTS.md#long-history-cases-depth-3-vs-depth-10).
Deployments that do not read those files (for example Lambda) use the code default
unless the variable is set in their environment.

### Local vector backend (OpenSearch)

In local mode the vector store is a local OpenSearch container, matching the
serverless engine for dev/prod parity. Embeddings stay Ollama
(`nomic-embed-text:v1.5`, 768-dim). `LOCAL_VECTOR_BACKEND` selects the local
engine and currently accepts only `opensearch` (the default).

To run Local Mode end-to-end:

```bash
# 1. Start the consolidated local stack (OpenSearch + Redis + DynamoDB):
docker compose -f docker/docker-compose.yml up -d opensearch

# 2. Point the app at it and ingest documents (Ollama embeddings, no AWS):
export DEPLOYMENT_MODE=local
export LOCAL_VECTOR_BACKEND=opensearch
uv run python scripts/ingest_local_opensearch.py --docs ./data/docs

# 3. Run the API server as usual:
uv run python api_server.py
```

To ingest into OpenSearch Serverless instead, use the serverless script. It uses
Bedrock Titan and refuses any endpoint that is not a serverless collection. Local
and serverless vectors are not interchangeable, so use one script per target:
```bash
export OPENSEARCH_ENDPOINT=https://<collection-id>.<region>.aoss.amazonaws.com
uv run python scripts/ingest_serverless_opensearch.py --docs ./data/docs
```

The Layer 2/3 cache defaults to in-process (`InMemoryCache`); set
`REDIS_CACHE_ENABLED=true` (with a local Redis on `REDIS_ENDPOINT`, default
`localhost:6379`) to use Redis instead for a fuller prod-parity backend set.

### Hybrid search (BM25 + vector)

Knowledge-base retrieval uses hybrid search by default in both local and
serverless modes. It runs a vector k-NN search and a BM25 lexical search over
chunk text separately, then combines their rankings with weighted Reciprocal
Rank Fusion (RRF). This can improve retrieval for exact terms and rare tokens
such as API names, acronyms, and version numbers. The semantic response-cache
index remains vector-only.

The positive `HYBRID_SEARCH_BM25_WEIGHT` and `HYBRID_SEARCH_VECTOR_WEIGHT`
settings control the relative contribution of each result ranking during RRF;
they are not boosts on OpenSearch scores. Metadata filters, when supplied by a
caller, constrain both searches. The `distance` field remains the raw vector
score for documents returned by k-NN; lexical-only matches have no vector score
and are excluded from the average vector-relevance calculation used for web
fallback. RRF determines result order, not the relevance threshold.

No index migration is needed for existing indexes that already map chunk
`text` as a searchable text field. Configure these values in `.env` (see
`.env.example`), or set `HYBRID_SEARCH_ENABLED=false` to use vector-only
knowledge-base retrieval.

### Bedrock Guardrails (serverless)

The Terraform serverless stack provisions a Bedrock Guardrail, creates an
immutable numbered version, and passes its ID and version to the chat Lambda.
The Lambda execution role receives `bedrock:ApplyGuardrail` scoped to that
Guardrail. Guardrails are active only when `DEPLOYMENT_MODE=serverless` and
both `BEDROCK_GUARDRAIL_ID` and `BEDROCK_GUARDRAIL_VERSION` are configured;
these two settings must be provided together.

The provisioned policy currently:

- Checks prompt attacks on input (`HIGH`) and hate/misconduct on input and
  output (`MEDIUM`).
- Anonymizes email addresses; blocks US Social Security Numbers, Canadian
  Social Insurance Numbers, and Canadian health numbers.
- Uses contextual grounding and query relevance thresholds of `0.7`.

At entry to the shared RAG router (after the topic and security checks), a
serverless query is screened with `ApplyGuardrail` using source `INPUT` before
semantic-cache lookup. A blocked query returns a refusal without proceeding;
if the Guardrail anonymizes PII, the sanitized query is used for embedding,
cache lookup, and generation. Converse requests do not carry a
`guardrailConfig`, so each check runs once. Throttled `ApplyGuardrail` calls
are retried with the same backoff as model calls.

After RAG generation, the application calls `ApplyGuardrail` with the question
marked as `query`, the answer marked as `guard_content`, and retrieved text
marked as `grounding_source`. The shared router refuses to generate when its
selected sources contain no usable text. If the output check blocks the answer,
the router returns the Guardrail's refusal with `tier_used="guardrail"`, emits
the `answer/guardrail_blocked` metric, and skips the grounding retry and cache
writes. PII anonymization rewrites the answer without counting as a block. If an
`ApplyGuardrail` call fails or returns an unexpected action, the error is
surfaced rather than silently returning unchecked content. Semantic-cache hits
are input-screened and run through the OUTPUT Guardrail using the current query
and cached source text; entries without usable cached source text are refused.
Cache hits still do not make a Converse call. Local mode does not invoke
Bedrock Guardrails.

The guardrail version is replaced whenever the guardrail definition changes
(`replace_triggered_by`), so a `terraform apply` rolls the Lambda to the new
version number.

PII anonymization affects the response, not the original content sent to
Bedrock. If Bedrock model invocation logging is enabled, review CloudWatch log
encryption, access controls, and retention before processing sensitive or
regulated data.

## What is actually supported

- Local mode uses Ollama and a local OpenSearch container.
- Serverless mode uses Bedrock, OpenSearch, Redis/DynamoDB, and AWS Lambda.
- Web search is optional and controlled by the current Tavily configuration.
- Every query passes the security screen in `shared_route`, then the embedding scope gate inside the shared RAG routing (`route_rag_query`).

### Anti-hallucination tuning

The Layer-3 thresholds (grounding, confidence, web-search fallback, semantic
cache) and the grounding-retry controls are env-overridable — see
`.env.example` and the full table in
[docs/ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md#configuration).

In **serverless mode** these same thresholds can also be changed at runtime
without a redeploy: set `DYNAMODB_THRESHOLDS_TABLE` and add one row per knob.
The values are read once at Lambda cold start and override the `settings.py`
defaults; any failure (or local mode) falls back to `settings.py`. See
[Runtime tuning without a redeploy](ANTI_HALLUCINATION.md#runtime-tuning-without-a-redeploy-serverless).

See [docs/ARCHITECTURE.md](ARCHITECTURE.md), [docs/API_SERVER.md](API_SERVER.md), and [docs/HOW_TO.md](HOW_TO.md).
