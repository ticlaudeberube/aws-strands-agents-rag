# AWS Strands Agents RAG

A RAG system with a local mode, a serverless-local mode that runs the AWS code path against local containers and real Bedrock calls without deploying to AWS, and an AWS (cloud) deployment defined in Terraform. The `dev` environment has observed AWS resources in `us-east-1`; its initial apply was partial and the corrected configuration remains approval-gated. Staging and production are not applied.

- Local: FastAPI + Ollama + a local OpenSearch container
- Knowledge base: the Milvus product documentation (`document_loaders/milvus_docs/en`). Milvus the database is not part of this system.
- AWS (cloud): API Gateway + Lambda + Bedrock + OpenSearch Serverless + ElastiCache + DynamoDB

## Architecture

![High-level AWS architecture diagram](docs/assets/aws-architecture/strands-rag-aws-architecture.png)

[Editable Graphviz source](docs/assets/aws-architecture/strands-rag-aws-architecture.dot) · [SVG](docs/assets/aws-architecture/strands-rag-aws-architecture.svg) · [Architecture details](docs/ARCHITECTURE.md)

## Start here

- [docs/HOW_TO.md](docs/HOW_TO.md) — practical setup and usage guide
- [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) — setup steps for each mode
- [docs/SERVERLESS_LOCAL.md](docs/SERVERLESS_LOCAL.md) — run serverless-local (real Bedrock + local OpenSearch/Redis/DynamoDB), CLI and GUI
- [docs/AWS_DEPLOYMENT_GAPS.md](docs/AWS_DEPLOYMENT_GAPS.md) — what stands between local serverless and a real AWS deploy
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — runtime architecture and routing
- [docs/API_SERVER.md](docs/API_SERVER.md) — API contract and endpoints
- [docs/ANTI_HALLUCINATION.md](docs/ANTI_HALLUCINATION.md) — anti-hallucination design, thresholds, and observability
- [docs/ROADMAP.md](docs/ROADMAP.md) — follow-up work for Guardrails, PII handling, chunking, the eval loop, scope and context handling, and Strands options
- [docs/EVAL_LOCAL.md](docs/EVAL_LOCAL.md) — local MLflow evaluation harness
- [docs/CHATBOT_GUI_FEATURES.md](docs/CHATBOT_GUI_FEATURES.md) — frontend feature reference
- [docs/INDEX.md](docs/INDEX.md) — active doc index

## Quick start

### Local mode

```bash
ollama pull llama3.2:1b
ollama pull nomic-embed-text:v1.5
docker compose -f docker/docker-compose.yml up -d opensearch
uv run python api_server.py
```

Start only the OpenSearch service. The compose file's `rag-api` service also
publishes port 8000, which conflicts with `api_server.py`. See
[Use a local chatbot client](docs/GETTING_STARTED.md#use-a-local-chatbot-client)
for the supported CLI and React clients, prerequisites, and backend connections.
See [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) for the full setup.

### AWS (cloud) or serverless-local

```bash
export DEPLOYMENT_MODE=serverless
# fill in AWS / Bedrock / OpenSearch values in .env
```

To exercise serverless mode **locally** (real Bedrock + local OpenSearch/Redis,
no AWS deploy), see [docs/SERVERLESS_LOCAL.md](docs/SERVERLESS_LOCAL.md).

The AWS infrastructure is defined as Terraform under
[`infrastructure/terraform/`](infrastructure/terraform/). The remote-state backend
is bootstrapped, and the `dev` environment has partial state from an initial
apply attempt. Review the current state and a fresh corrected plan before any
approved apply; staging and production are not applied. The prerequisites,
backend bootstrap, and deploy/teardown workflow are documented in
[infrastructure/terraform/DEPLOYMENT.md](infrastructure/terraform/DEPLOYMENT.md).

## Core runtime flow

```text
User query
  -> topic check and security check (graph nodes)
  -> route_rag_query: follow-up search text, then embedding scope gate
  -> cache -> KB -> web (shared_route)
     -> retrieval backend
     -> answer + sources
```

## Supported modes

| Mode | Use case | Active stack |
|------|----------|--------------|
| Local | development and debugging | FastAPI, Ollama, local OpenSearch |
| Serverless-local | test the AWS code path without deploying | Lambda handler code, local OpenSearch/Redis/DynamoDB, real Bedrock |
| AWS (cloud) | production deployment | API Gateway, Lambda, Bedrock, OpenSearch Serverless, ElastiCache, DynamoDB |

The source of truth for mode selection is `DEPLOYMENT_MODE` in `.env` and `src/config/settings.py`.

See [docs/HOW_TO.md](docs/HOW_TO.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the verified setup and architecture.

## Evaluation (MLflow)

A local, offline eval harness runs a fixed question set through the Local Mode
pipeline and logs quality metrics (pass/refusal/caveat rates, grounding and
confidence scores) to MLflow, so you can tell whether a prompt or threshold
change helped. It is a dev-loop/CI tool only — MLflow lives in the `eval`
optional-dependency extra (pinned `mlflow>=3.0,<4`) and is never imported from
the runtime/serverless path.

```bash
uv pip install -e '.[dev]'                                # dev tools and the eval extra (MLflow)
uv run scripts/eval_local.py --tracking-uri sqlite:///mlflow.db   # run the eval (needs Ollama + OpenSearch)
uv run mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5001   # browse runs at http://127.0.0.1:5001
```

Use `--port 5001` because macOS binds port 5000 to the AirPlay Receiver, and
point the eval and the UI at the **same** tracking store or the UI shows no
runs. Full usage, flags, and troubleshooting are in
[docs/EVAL_LOCAL.md](docs/EVAL_LOCAL.md).

## Deploying to AWS

The serverless infrastructure (Terraform) and its deployment runbook live in
[infrastructure/terraform/DEPLOYMENT.md](infrastructure/terraform/DEPLOYMENT.md).
Start there before attempting a cloud deploy — it covers AWS prerequisites, the
required remote-state backend bootstrap, Lambda packaging, and the
`init → plan → apply` workflow.
