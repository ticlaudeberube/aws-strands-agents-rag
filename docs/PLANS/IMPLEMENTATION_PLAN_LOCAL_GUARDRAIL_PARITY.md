# Implementation Plan: Local Guardrail Parity

**Status:** Proposed; not approved.

## Problem Statement

Local mode has no PII screen on input or output, and no equivalent of the Bedrock content filters. It runs the same regex prompt-attack check as serverless, and the grounding check on output. Serverless adds Bedrock Guardrails.

This creates parity issues between local and serverless development, testing, and deployment.

## Requirements

- PII redaction in local mode
- Prompt-attack detection (matching serverless)
- Grounding check (already exists)
- Output content filtering (matching Bedrock content filters)

## Implementation Tasks

### Task 1: Create GUARDRAIL_PROVIDER setting

- Add `GUARDRAIL_PROVIDER` to `src/config/settings.py`
- Values: `auto`, `bedrock`, `local`
- Default: `auto` (use Bedrock when available, fallback to local)

### Task 2: Implement local guardrail provider

- Create `src/agents/local_guardrails.py`
- Implement `screen_input()` method:
  - Regex PII redaction for entity types in `bedrock_guardrails.py`
  - Prompt-attack detection (same patterns as serverless)
- Implement `apply_output_guardrail()` method:
  - Content filtering (hate, misconduct) - regex-based approximation
  - Grounding check (already exists in serverless)

### Task 3: Update routing to use provider

- Update `route_rag_query` to call guardrail methods via provider
- Keep routing unchanged (same methods, different backend)
- Local mode: `LocalGuardrailProvider`
- Serverless mode: `BedrockGuardrailProvider`

### Task 4: Unit tests

- Test PII redaction on known patterns
- Test prompt-attack blocking
- Test output content filtering
- Verify refusal behavior matches serverless

### Task 5: Documentation

- Update `docs/ANTI_HALLUCINATION.md` with local mode guardrails
- Document differences from Bedrock (content filters have no exact local equivalent)
- Update `docs/GETTING_STARTED.md` with `GUARDRAIL_PROVIDER` config

## Acceptance

With `GUARDRAIL_PROVIDER=local`, PII in a query or answer is redacted, and the refusal behavior matches serverless on a shared set of prompts. Unit tests cover both providers.

## Notes

- Bedrock content filters have no exact local equivalent. Topic scope is already the same in both modes (embedding scope gate).
- Consider optional prompt-injection scanner (LLM Guard, ONNX) behind a flag, off by default, after benchmarking on target desktop.
