
## Anti-Hallucination Workflow

![Anti-Hallucination Workflow Diagram](./diagrams/anti-hallucination-workflow-diagram.svg)

## Local Mode Sequence Diagram (Ollama + OpenSearch)

Local Mode runs completely offline with no AWS dependencies, no Bedrock Guardrails (Layer 4c), and no DynamoDB/CloudWatch integrations. Its Scope Gate uses nomic-embed-text with a higher similarity threshold (0.50).

![Local Mode Sequence Diagram](./diagrams/local-mode-sequence.svg)

## Serverless Mode Sequence Diagram (Lambda + Bedrock)

Serverless Mode adds Layer 4c (Bedrock Guardrails) around inputs, cache hits, and generated outputs, uses Titan v1 embeddings (0.35 scope threshold), and emits custom warning metrics to CloudWatch.

![Serverless Mode Sequence Diagram](./diagrams/serverless-mode-sequence.svg)

## Cloud Infrastructure & Observability Sequence Diagram

This view shows the surrounding AWS lifecycle: runtime threshold injection via DynamoDB on Lambda cold starts, aggregate metric publishing to CloudWatch (StrandsRAG/{Stage}), and per-invocation distributed tracing via AWS Distro for OpenTelemetry (ADOT) & X-Ray.

![Cloud Observability Sequence Diagram](./diagrams/cloud-infrastructure-and-observability-sequence-diagram.svg)
