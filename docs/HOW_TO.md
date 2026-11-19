# How to use this project

This project is a RAG application with a local developer workflow, a serverless-local workflow that runs the AWS code path against local containers, and an AWS (cloud) deployment workflow.

## 1. Choose your mode

The mode is selected by `DEPLOYMENT_MODE` in `.env` and enforced by `src/config/settings.py`.

```env
DEPLOYMENT_MODE=local
# or
DEPLOYMENT_MODE=serverless
```

### Local mode

Use this when you want to run the app on a laptop or dev machine.

- `FastAPI` app via `api_server.py`
- `Ollama` for LLM and embeddings
- A local OpenSearch container for document search, matching the serverless
  engine for dev/prod parity; see
  [docs/GETTING_STARTED.md](GETTING_STARTED.md) for the start → ingest → run steps.
- Docker Compose for the consolidated `agentcore-rag` local stack (the name is the compose project name, not an AgentCore service)

### AWS (cloud) mode

Use this when you want the AWS production path.

- `Lambda` execution (`agentcore_handler.lambda_handler`)
- `Bedrock` for inference and embeddings
- `OpenSearch Serverless` for vector search
- `Redis` / `DynamoDB` for cache and session support

## 2. Local setup

1. Create your local config:

```bash
cp .env.example .env
```

2. Set local mode:

```env
DEPLOYMENT_MODE=local
```

3. Start the required local service. Starting the compose file's `rag-api`
   service also publishes port 8000, which conflicts with `api_server.py`:

```bash
docker compose -f docker/docker-compose.yml up -d opensearch
```

4. Start the API:

```bash
uv run python api_server.py
```

5. Check the app health endpoint:

```bash
curl http://localhost:8000/health
```

For the supported local CLI and React chatbot commands, prerequisites, and
backend connections, see
[Use a local chatbot client](GETTING_STARTED.md#use-a-local-chatbot-client).

## 3. Serverless setup

1. Copy the environment template:

```bash
cp .env.example .env
```

2. Set serverless mode:

```env
DEPLOYMENT_MODE=serverless
```

3. Add the required AWS values in `.env`, including at minimum:

```env
AWS_REGION=us-east-1
BEDROCK_INFERENCE_MODEL_ID=amazon.nova-lite-v1:0
BEDROCK_EMBEDDING_MODEL_ID=amazon.titan-embed-text-v1
OPENSEARCH_ENDPOINT=https://...
REDIS_ENDPOINT=...
# In AWS, TAVILY_API_KEY comes from Secrets Manager (SECRETS_TAVILY_API_KEY).
# Set it here only for local runs.
TAVILY_API_KEY=...
```

4. Use the Terraform deployment flow in [DEPLOYMENT.md](DEPLOYMENT.md) for AWS (cloud) operation.

### Remove the two malformed dev cache records

The repository has no cache-record move or edit operation. The maintenance script
therefore treats “move” as removal of the two records identified in the operator
request. The valid `What is Milvus?` record is not a target. Cloud cache mutation
is manual and dev-only; it is not deployed or run by the application.

The fixed targets are:

- `1%3A0%3AJt2l76EBANb-N6bUNfR2` — `What is Milvue`
- `1%3A0%3Asbsa8KEBZzDwynh0-llt` — `Is there anuthing I shoudl know about Milvus vector database`

The default command is an offline plan and performs no AWS or OpenSearch request:

```bash
uv run python scripts/remove_serverless_cache_records.py
```

To inspect the configured dev cloud records without changing them, use the
existing serverless settings and AWS credential chain. The check verifies each
ID and question and reports a mismatch without deleting anything:

```bash
STAGE=dev DEPLOYMENT_MODE=serverless \
  uv run python scripts/remove_serverless_cache_records.py --check --stage dev
```

Deletion requires both an explicit dev target and confirmation. The script
re-reads and exact-matches both records before sending any delete request, and
blocks all deletion if either record is missing or mismatched:

```bash
STAGE=dev DEPLOYMENT_MODE=serverless \
  uv run python scripts/remove_serverless_cache_records.py \
  --delete --confirm-delete --stage dev
```

The script uses `OPENSEARCH_ENDPOINT`, `OPENSEARCH_CACHE_INDEX=rag-cache`,
`AWS_REGION=us-east-1`, and the repository's normal boto3/OpenSearch SigV4
credential path. It accepts no endpoint or index override.

## 4. Common commands

```bash
# local API
uv run python api_server.py

# local CLI chatbot (connects directly to Ollama and OpenSearch)
uv run python chatbots/interactive_chat.py

# local React chatbot (run with the API server already running)
bash chatbots/build.sh dev

# local health check
curl http://localhost:8000/health
```

### Ask a follow-up question

The local API uses the `messages` array as context. Send prior turns, then the
new question as the last user message:

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "messages": [
      {"role": "user", "content": [{"type": "text", "text": "What is a vector database?"}]},
      {"role": "assistant", "content": [{"type": "text", "text": "A database that stores and searches embeddings."}]},
      {"role": "user", "content": [{"type": "text", "text": "What can I do with it?"}]}
    ]
  }'
```

The CLI (`chatbots/interactive_chat.py`) keeps this history for the session, so
you can ask "What can I do with it?" after any answer. The React UI sends its
full message list in local mode. In serverless mode, the session is stored in
DynamoDB and identified by `session_id`. See
[API_SERVER.md](API_SERVER.md#follow-up-questions) for the rules.

## 5. Actual runtime flow

The app uses the same core Strands pattern in both modes:

```text
User query
  -> security screen, then scope gate (embedding anchors)
  -> RAGWorker (shared_route: cache -> KB -> web)
     -> retrieval backend
     -> answer generation
     -> source output
```

This is the live architecture implemented in the current codebase.

## 6. What to trust

The verified source of truth is:

- `.env.example`
- `src/config/settings.py`
- `api_server.py`
- `src/agents/strands_graph_agent.py`

Use these files as the authoritative reference. Do not rely on older historical docs that describe a previous single-mode or deprecated implementation.

## 7. Useful validation checks

- Confirm `DEPLOYMENT_MODE` matches your intended environment.
- Confirm the app boots with `uv run python api_server.py`.
- Confirm `curl http://localhost:8000/health` returns the server status.
- Confirm local mode has Ollama and its configured vector DB available.
- Confirm serverless mode has AWS and OpenSearch settings configured.

This keeps the documentation grounded in real runtime behavior instead of legacy design notes.
