# Documentation Index

This is the current, active documentation set for the project.

## Start here

- [README.md](../README.md) — project overview and quick links
- [HOW_TO.md](HOW_TO.md) — practical setup and usage guide
- [GETTING_STARTED.md](GETTING_STARTED.md) — installation and environment setup
- [ARCHITECTURE.md](ARCHITECTURE.md) — mode selection, runtime flow, and high-level AWS architecture diagrams
- [DETAILED_DEPLOYMENT_REFERENCE.md](DETAILED_DEPLOYMENT_REFERENCE.md) — observed AWS resources, unconfirmed relationships, and the detailed diagram files
- [VECTORIZATION.md](VECTORIZATION.md) — embedding pipeline in both modes, embedding-space constraints, S3-free import options, and optimization notes
- [API_SERVER.md](API_SERVER.md) — API contract and sample requests
- [CHATBOT_GUI_FEATURES.md](CHATBOT_GUI_FEATURES.md) — chatbot UI behavior and feature reference
- [Diagrams](./diagrams) - various diagrams
- [Screenshots](./screenshots/)

## Quality and evaluation

- [ANTI_HALLUCINATION.md](ANTI_HALLUCINATION.md) — layered anti-hallucination design, thresholds, and observability
- [EVAL_LOCAL.md](EVAL_LOCAL.md) — local MLflow evaluation harness (usage and interpretation)
- [EVAL_RESULTS.md](EVAL_RESULTS.md) — measured evaluation results (appendix to EVAL_LOCAL and the roadmap)
- [GOVERNANCE.md](GOVERNANCE.md) — how local MLflow evidence and production controls govern changes to thresholds and infrastructure

## Deployment

- [DEPLOYMENT.md](DEPLOYMENT.md) — serverless/AWS deployment overview
- [AWS_STAGES_AND_APPROVALS.md](AWS_STAGES_AND_APPROVALS.md) — stages, state keys, apply rules, and approval tokens
- [OPERATIONS.md](OPERATIONS.md) — approval-gated AWS operations: diagnostics, index repair, cache priming, indexing recovery
- [AUTHENTICATION.md](AUTHENTICATION.md) — Cognito sign-in, invite-only user management, and REST API authorization
- [infrastructure/terraform/DEPLOYMENT.md](../infrastructure/terraform/DEPLOYMENT.md) — Terraform deployment runbook (prerequisites, state bootstrap, deploy and teardown)
- [docker/README.md](../docker/README.md) — the local Docker stack (OpenSearch, Redis, DynamoDB Local)
- [SERVERLESS_LOCAL.md](SERVERLESS_LOCAL.md) — run serverless-local (real Bedrock + local OpenSearch/Redis/DynamoDB)

## Interfaces and tooling

- MCP server: the `/api/mcp/*` REST surface (see [API_SERVER.md](API_SERVER.md)) exposes the agent's tools (`src/mcp/mcp_server.py`)
- Document ingestion (corpus seed): `uv run python document_loaders/load_docs_opensearch.py` (see [HOW_TO.md](HOW_TO.md))
- Document ingestion (local OpenSearch): `uv run python scripts/ingest_local_opensearch.py` (see [GETTING_STARTED.md](GETTING_STARTED.md))
- Document ingestion (OpenSearch Serverless, Bedrock Titan): `uv run python scripts/ingest_serverless_opensearch.py` (see [GETTING_STARTED.md](GETTING_STARTED.md) and [VECTORIZATION.md](VECTORIZATION.md))
- Tests: [tests/README.md](../tests/README.md) — test layout, markers, and commands; E2E setup in [chatbots/react-chatbot/e2e/README.md](../chatbots/react-chatbot/e2e/README.md)

## Quick decisions

- Local development: use `DEPLOYMENT_MODE=local`
- AWS deployment: use `DEPLOYMENT_MODE=serverless`
- Need runtime behavior details: read [API_SERVER.md](API_SERVER.md)
- Need architecture context: read [ARCHITECTURE.md](ARCHITECTURE.md)

## Diagrams

- [Anti-Hallucination Workflow Diagram](./diagrams/anti-hallucination-workflow-diagram.svg)
- [Local Mode Sequence Diagram](./diagrams/local-mode-sequence.svg)
- [Serverless Mode Sequence Diagram](./diagrams/serverless-mode-sequence.svg)
- [Cloud Observability Sequence Diagram](./diagrams/cloud-infrastructure-and-observability-sequence-diagram.svg)
