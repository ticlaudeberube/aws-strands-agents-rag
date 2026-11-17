---
inclusion: auto
name: strands-agents
description: Patterns, APIs, and best practices for implementing, refactoring, debugging, or testing Strands Agents and the 3-node RAG workflow in this project. Also covers MCP tool exposure and the Lambda handler entry point.
---
# Strands Agent Development

Strands Agents (`strands-agents>=1.27.0`) runs the topic and security classifiers, which are the two `strands.Agent` instances in `strands_graph_agent.py`. The routing graph (`create_rag_graph`), retrieval, caching, and answer generation are project code. Do not use LangGraph or other graph frameworks. AgentCore is not deployed; do not add AgentCore dependencies or runtime calls.

Always confirm the API surface against `src/agents/strands_graph_agent.py` and `src/agents/local_opensearch_agent.py` before copying examples. Do not guess method signatures.

## Architecture: 3-Node Conditional Routing

```
User Query
  → 1. topic_check (fast model, no tools)     — validates scope, early exit to reject_out_of_scope
  → 2. security_check (fast model, no tools)  — detects malicious queries, early exit to reject_security_risk
  → 3. shared_route (RAG model)               — Cache → KB → Web via rag_routing.route_rag_query
  → format_result                             — Answer with sources
```

Node graph is built by `create_rag_graph(...)` in `src/agents/strands_graph_agent.py`. Nodes are registered by name in `graph_config["nodes"]`; edges use `check_topic_pass` and `check_security_pass` as routing conditions.

Before routing, `shared_route` calls `guardrails.screen_security(question)` (`src/agents/guardrails.py`). A blocked query returns the guard answer without touching retrieval. The scope gate (`ScopeGate`) and `is_security_attack` live in the same module. See `docs/ANTI_HALLUCINATION.md` (Layer 4) for the guardrail design.

Validation results are `ValidationResult` (`is_valid`, `reason`, `category`), defined in `strands_graph_agent.py`.

Entry point for the local API: `LocalOpenSearchAgent.answer_question(...)` in `src/agents/local_opensearch_agent.py`. It is async and returns a dict with `answer` and `sources` keys. `api_server.py` uses this class.

## Layers

1. Strands Agents (core) — `src/agents/strands_graph_agent.py` and `src/agents/local_opensearch_agent.py`. Primary focus.
2. MCP server (interface) — `src/mcp/mcp_server.py`. Wraps the agent to expose tools over MCP; delegates, does not duplicate logic.
3. AWS Lambda entry point — `src/agents/agentcore_handler.py` (the handler module name only; no AgentCore service is deployed by the Terraform). Used for AWS (cloud) and serverless-local. See `docs/DEPLOYMENT.md` and `docs/SERVERLESS_LOCAL.md`. Keep Lambda wiring out of the Strands core.

## Key Patterns

- Use fast models for validation nodes (the default `fast_model_id` is `settings.ollama_model`, `llama3.2:1b` unless overridden); use powerful models only for the RAG step. Early exit on rejection so the expensive model never runs.
- The topic and security agents are created with `tools=[]`. If you add a tool, define it with the Strands `@tool` decorator, type its parameters and return value, and confirm the signature in `src/agents/strands_graph_agent.py` first.
- Validation nodes return a structured `ValidationResult` (`is_valid`, `reason`, `category`) for routing — never raw strings.
- Cache embeddings; never recompute for the same question.
- Keep agents focused and single-responsibility with meaningful names.

## Testing

- `LocalOpenSearchAgent.answer_question` is async and returns a dict — assert on `result["answer"]` and `result["sources"]`.
- Node tests use the `ValidationResult` model, not a `.is_threat` attribute (it does not exist). Existing node tests: `tests/test_strands_graph_nodes.py` and `tests/unit/test_agents/test_strands_graph_agent.py`.
- Playwright E2E for the React chatbot lives in `chatbots/react-chatbot/e2e/`. Use `data-testid` selectors, wait for dynamic content, keep tests independent, test happy and error paths.

## References

- Strands samples: https://github.com/aws-samples/sample-strands-agent-with-agentcore
- AgentCore samples: https://github.com/awslabs/amazon-bedrock-agentcore-samples
- Knowledge-base corpus (Milvus product documentation): `document_loaders/milvus_docs/en/`.
