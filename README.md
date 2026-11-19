# AWS Strands Agents RAG

A retrieval-augmented generation (RAG) app that answers questions from the Milvus product
documentation and other vector databases using web references when web search is activated(`document_loaders/milvus_docs/en`). Milvus the database is not part of this system anymore. Instead, the current architecture is AWS Agent-Core agnostic.

It runs in three modes:

- **Local:** FastAPI, Ollama, and a local OpenSearch container. No AWS account needed as local instances are hosted with Docker.
- **Serverless-local:** the AWS Lambda code path against local containers and real Bedrock calls.
- **AWS (cloud):** the deployed app, defined in Terraform.

Live app: https://d2coghxlhdlkyr.cloudfront.net/

## Choose your path

### Run it locally

Needs Ollama and Docker. No AWS account.

```bash
ollama pull llama3.2:1b
ollama pull nomic-embed-text:v1.5
docker compose -f docker/docker-compose.yml up -d opensearch
uv run python api_server.py
```

Start only the `opensearch` service. The compose file's `rag-api` service also publishes port
8000, which conflicts with `api_server.py`. Next steps, including the CLI and React clients, are in
[GETTING_STARTED.md](docs/GETTING_STARTED.md#local-quick-start).

### Run the AWS code path locally

This mode calls real Bedrock, so each chat message costs money. Set `DEPLOYMENT_MODE=serverless`
and fill in the values in `.env`. Then follow [SERVERLESS_LOCAL.md](docs/SERVERLESS_LOCAL.md).

### Use or deploy the AWS app

- Use the live app at the URL above. Sign-in is required, and users are invited.
- Deploy or change the stack: [DEPLOYMENT.md](docs/DEPLOYMENT.md).
- Stage rules and approval tokens: [AWS_STAGES_AND_APPROVALS.md](docs/AWS_STAGES_AND_APPROVALS.md).
- Approval-gated operator procedures: [OPERATIONS.md](docs/OPERATIONS.md).

### Measure a change

```bash
uv run scripts/eval_local.py --tracking-uri sqlite:///mlflow.db
uv run mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5001
```

Use port 5001, because macOS binds port 5000 to AirPlay Receiver. How to run the evaluation is in
[EVAL_LOCAL.md](docs/EVAL_LOCAL.md). Measured results are in [EVAL_RESULTS.md](docs/EVAL_RESULTS.md).

### Find anything else

- [INDEX.md](docs/INDEX.md) lists every active document.
- [ARCHITECTURE.md](docs/ARCHITECTURE.md) covers the runtime flow and the AWS diagram.
- [API_SERVER.md](docs/API_SERVER.md) lists the endpoints.
- [ROADMAP.md](docs/ROADMAP.md) lists open work.

## Architecture

![High-level AWS architecture diagram](docs/assets/aws-architecture/strands-rag-aws-architecture.png)

[Editable Graphviz source](docs/assets/aws-architecture/strands-rag-aws-architecture.dot) · [SVG](docs/assets/aws-architecture/strands-rag-aws-architecture.svg)
