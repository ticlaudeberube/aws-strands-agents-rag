# API Server

The app exposes an OpenAI-compatible REST API from `api_server.py`.

## Health check

```bash
curl http://localhost:8000/health
```

Expected response includes server status and backend availability metadata.
In local mode, `status` is `"warning"` and `vector_db_available` is `false` if
the configured vector DB cannot be reached. The API remains available for health checks, but
knowledge-base search and persistent cached questions are unavailable. The
React client displays this warning without treating the API as offline.
The client also rechecks API health every 10 seconds so it can recover from
an API server that was unavailable when the page loaded. During an active chat request,
timeout, network, aborted, and non-OK health probes do not replace a known Connected or
Warning state with Offline or disable the chat controls. The client performs a fresh health
probe after the request settles. If a scheduled probe is still in flight, that recheck is
queued until the in-flight probe finishes, so a real outage is still detected and a successful probe
restores the correct Connected or Warning state. The health response's `warning` field
reports a vector DB problem, so the GUI does not show a stale connected status.

The health response's `vector_db` and `vector_db_available` fields are provider-neutral.
`web_search_enabled` is true only when web search is enabled in settings and a
Tavily API key is configured.
The local adapter uses OpenSearch. `/health/vector-db` provides detailed
vector DB health.

## Chat completions

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "rag-agent",
    "messages": [{
      "role": "user",
      "content": [{"type": "text", "text": "What is Milvus?"}]
    }],
    "temperature": 0.1,
    "max_tokens": 2000
  }'
```
`messages[].content` must be a list of typed parts (`{"type": "text", "text": ...}`).
A plain string returns HTTP 422.

The request accepts standard OpenAI-style chat fields plus project-specific options such as `force_web_search`.
When forced web search is requested while web search is disabled in settings,
the API reports that it is disabled rather than presenting the condition as a
Tavily quota or authentication failure.

The `POST /v1/chat/completions` endpoint also accepts a `bypass_cache` query
parameter (default `false`); set it to `true` to skip all caches and query the
LLM directly, e.g. `POST /v1/chat/completions?bypass_cache=true`.

### Follow-up questions

Send the whole conversation in `messages`. Every turn before the final user
message is treated as prior context, so a follow-up such as "What can I do with
it?" after "What is a vector database?" is answered in context.

- The final user message is the current question and is never counted as history.
- For a follow-up, the scope check, embedding, and KB search use the most recent
  `FOLLOWUP_USER_TURNS` user questions (default 3) joined to the current question.
  Generation also sees a transcript of recent turns.
- Follow-ups skip every cache layer, for both lookup and write. Their answers
  depend on the conversation, so they are not shared with other requests.
- Applies to `POST /v1/chat/completions`, `POST /v1/chat/completions/stream`, and
  `force_web_search` requests. Serverless (`POST /chat`) uses DynamoDB session
  history instead of `messages`; see [ARCHITECTURE.md](ARCHITECTURE.md).

## Request fields

The live request model in `api_server.py` includes:

- `messages`
- `model`
- `temperature`
- `top_p`
- `max_tokens`
- `top_k` (when unset, retrieval defaults to 5)
- `stream`
- `force_web_search`

## Response shape

The API returns the standard OpenAI-compatible completion payload with `choices`, `usage`, `sources`, and `timing` metadata.

In local mode, a fresh Ollama-backed generation forwards each Ollama delta as it
arrives through the SSE stream. With `stream: true`, the API emits one
OpenAI-shaped SSE data event per backend chunk in order, then a metadata trailer
and `data: [STREAM_END]`. The route still accumulates the complete answer before
applying grounding, retry, cache, and source metadata finalization, so cache
hits, guardrail/scope responses, and clients without streaming support may
produce one answer frame. The local React client buffers incomplete SSE lines
when browser stream reads split an event.

The serverless-local wrapper uses the same OpenAI-shaped SSE envelope, but its
Bedrock `converse` call is synchronous, so it emits the complete answer as one
answer chunk followed by metadata. Deployed AWS serverless chat is different:
`POST /chat` remains synchronous JSON and the serverless client does not use the
local SSE branch or Ollama callback.

## Endpoint reference

The live routes in `api_server.py` (local mode):

| Method & path | Purpose |
|---|---|
| `GET /` | Service/info descriptor: name, version, endpoint map, feature flags. |
| `GET /health` | Health check with local vector-DB availability (used by the GUI). |
| `GET /health/detailed` | Per-service status (Ollama, vector DB) plus cache sizes. |
| `GET /health/ollama` | Ollama service health. |
| `GET /health/vector-db` | Detailed OpenSearch vector-DB health. |
| `GET /metrics` | RAG graph node metrics (counts, durations, early-exit rates, uptime). |
| `GET /metrics/reset` | Clears accumulated metrics (testing/benchmarking — destructive). |
| `GET /v1/models` | OpenAI-compatible model list. |
| `POST /v1/chat/completions` | Chat completions (JSON or SSE when `stream: true`); `bypass_cache` query param. |
| `POST /v1/chat/completions/stream` | Dedicated SSE streaming endpoint. |
| `GET /api/cache/questions` | Pre-warmed common questions for GUI suggestions. |
| `GET /api/cache/stats` | Cache statistics and performance metrics. |
| `POST /v1/cache/clear` | Clear all RAG agent caches. |
| `GET /v1/cache/responses` | Retrieve cached Q&A pairs (`limit` query param). |
| `GET /v1/cache/responses/{cache_id}` | Fetch a specific cached response by ID. |
| `GET /v1/cache/questions` | Deduplicated lightweight cached-question list. |
| `GET /cache/questions` | Cognito-protected serverless cached-question metadata list; returns no answers or sources. |
| `GET /api/mcp/server/info` | MCP server metadata, tool count, skills. |
| `GET /api/mcp/tools` | List all tools in MCP format. |
| `GET /api/mcp/skills` | List skill categories (progressive tool disclosure). |
| `GET /api/mcp/skills/{skill_name}` | Documentation for one skill. |
| `POST /api/mcp/tools/call` | Invoke a tool via the MCP interface. |

The `/api/mcp/*` suite exposes the project's MCP server
(`src/mcp/mcp_server.py`) over REST — the same tools the agent uses, for
inspection and direct invocation.

## Local vs serverless behavior

The chat contracts differ by execution mode, while cache APIs also differ. In local mode, the React client fetches the answered-question list from `/v1/cache/questions` and refreshes it after a response when caching is enabled. Selecting a local item may fetch its full cached answer from `/v1/cache/responses/{cache_id}`. Fresh local Ollama answers use incremental OpenAI-shaped SSE; cache and safety responses may still be one frame.

The serverless-local wrapper exposes the same `/v1/chat/completions` SSE envelope for GUI compatibility, but synchronous Bedrock generation produces one answer chunk followed by its metadata trailer. Deployed AWS serverless chat uses the authenticated `POST /chat` route instead, which returns synchronous JSON and is consumed by the client's serverless branch.

Serverless mode exposes `GET /cache/questions` through the existing chat Lambda. API Gateway requires the Cognito authorizer before invoking the Lambda, and the route reads the production graph's `backends.vector_store` backend. It returns only bounded, deduplicated question metadata (`id` and `question`). When the cache index returns no records, it returns HTTP 200 with `{"questions": []}`. Backend failures return a sanitized HTTP 500. The browser never connects to OpenSearch directly. Selecting a cloud item submits its question through the authenticated `POST /chat` route, which performs the normal cache lookup and returns the answer through the existing chat response.

The serverless cache-prime Lambda is an operator-only deployment detail outside
this API surface. It is disabled by default, VPC-attached, dev-only, and has no
API Gateway route or public Lambda invoke permission. Approved writes use the
stage-bound AWS control-plane command documented in
[DEPLOYMENT.md](DEPLOYMENT.md#6e-cloud-cache-priming-preflight-and-approval-gate);
the browser and authenticated chat API never submit cache-prime payloads.

The serverless handler (`agentcore_handler.py`) returns a different envelope from the local OpenAI-compatible payload above. Alongside the answer and `sources`, each response includes anti-hallucination quality fields — `confidence_score`, `grounding_score`, and `web_search_unavailable` — plus `tier_used` (`cache` / `kb` / `websearch`), `session_id`, and `latency_ms`. See [docs/ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md) for how `grounding_score` and `confidence_score` are computed and surfaced.

Cloud chat remains a synchronous `POST /chat` contract. API Gateway REST integrations wait at most 29,000 ms; the Lambda timeout does not extend that limit. Session persistence uses bounded DynamoDB connect/read timeouts and total attempts, and the handler skips a write when the Lambda context is within its remaining-time reserve. A failed or skipped write is fail-open: the computed response still returns, while logs and EMF metrics record only numeric stage timing and sanitized stage-error data. Direct CloudWatch metric API publishing is disabled on this request path so metric emission cannot add another synchronous dependency; EMF remains the metric backstop. CloudWatch structured logs and metrics record numeric validation, DynamoDB history/persistence, graph/RAG, Bedrock/Guardrail, Redis, and OpenSearch durations plus sanitized stage errors. They never include question text, answers, retrieved documents, tokens, cookies, credentials, or authorization values. A 202/status-polling queue is an explicit future decision only if normal post-repair p95/p99 measurements are not safely below 29 seconds. It is not part of the current browser contract.

A cloud 4xx indicates request or Cognito/API authorization handling. A sanitized 5xx indicates a backend or dependency failure; inspect the request ID in CloudWatch and X-Ray rather than exposing backend exception text in the browser. The authenticated `GET /cache/questions` route exposes only bounded question metadata, so an empty list or temporary error does not prove that the `rag-cache` index is empty.

See [docs/HOW_TO.md](HOW_TO.md) and [docs/ARCHITECTURE.md](ARCHITECTURE.md) for setup context.
