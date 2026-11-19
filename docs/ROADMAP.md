# Security and retrieval roadmap

This roadmap tracks follow-up work for PII handling, Bedrock Guardrails, and
document chunking. It is an implementation checklist, not a claim that the
system is compliant or that AWS behavior has been validated.

Items 1, 5, 12, 18, 22, 23, 24, 25, 28, and 36 were closed or reframed. Their numbers are not reused.
The other numbers stay the same because other docs cite them. This file lists open work only.

Deployment detail and background are in [AWS_DEPLOYMENT_GAPS.md](AWS_DEPLOYMENT_GAPS.md).

## 2. Enforce Guardrail use for model inference

**Status:** Not implemented; verify the correct enforcement boundary first.

- Review whether chat-model inference can be denied unless the required
  numbered Guardrail is attached.
- Chat inference does not send `guardrailConfig` (the application calls
  `ApplyGuardrail` explicitly), so an IAM condition on
  `bedrock:GuardrailIdentifier` would deny chat calls unless `guardrailConfig` is
  restored. Decide the enforcement boundary first.
- Keep embedding-model invocations separate: they never carry a guardrail, so
  enforcement must not unintentionally break embeddings.
- Prefer a narrowly scoped, testable control for the chat model; evaluate
  account- or organization-level enforcement only with a clear inventory of
  affected workloads and exceptions.
- Test authorized guarded calls, unguarded chat calls, and embedding calls
  before rollout.

**Acceptance:** A policy test proves chat inference cannot bypass the required
Guardrail while configured embedding calls and other explicitly exempt
workloads continue to work.

## 3. Protect sensitive content in logs

**Status:** Open. The logging change is in the code. Production verification is not done.

- The topic and security checks, the web search, and the Q&A cache warning log a length and a SHA-256 prefix (`src/tools/log_utils.py`) instead of question text. `tests/unit/test_tools/test_log_utils.py` fails if a logger call at INFO or higher interpolates question or query text.
- Confirm that a production run writes no question or answer text to CloudWatch. Record the result with the deployment.
- Review encryption (including customer-managed KMS keys where required), least-privilege access, retention, and deletion or export policies for logs that may hold sensitive content. Keep Guardrail traces disabled outside controlled debugging, and never log full Guardrail or API responses by default.

**Acceptance:** A production run shows no question or answer text in CloudWatch
logs. Owners confirm encryption, access controls, and retention.

## 4. Validate Guardrails in AWS

**Status:** Open. Validate against the deployed stack.

- Run `terraform plan` for a non-production stage and review the changes: the
  denied topic is removed, so the guardrail updates in place and the version
  resource is replaced (`replace_triggered_by`), which updates the Lambda
  `BEDROCK_GUARDRAIL_VERSION`.
- Deploy a numbered Guardrail version to a non-production environment.
- Confirm Bedrock accepts the OUTPUT `ApplyGuardrail` call that sends only the
  answer (no `query` or `grounding_source` blocks) when no source text exists,
  and that PII and content policies still apply.
- Tune `grounding_threshold` (default `0.7`) from observed results; paraphrased
  answers often fail high thresholds.
- Exercise representative safe queries, out-of-scope queries, prompt attacks, PII
  inputs and outputs, grounded/ungrounded answers, and retrieved documents
  containing indirect prompt-injection attempts.
- Confirm Lambda IAM permissions, configured Guardrail ID/version, refusal
  behavior, logs, latency, and cost.
- Record false positives and false negatives before changing policy strengths
  or thresholds.

**Acceptance:** A repeatable test record identifies the Guardrail version,
region, tested cases, observed actions, and any known gaps. Do not treat unit
tests or Terraform validation as evidence of live service behavior.

## 6. Define document-ingestion PII handling

**Status:** Not implemented; policy decision required before coding.

- Decide which PII types should be rejected, anonymized, or retained for the
  actual document corpus and use case.
- Apply the chosen policy before chunking and embedding, not only to generated
  answers. Avoid persisting raw sensitive values in vectors, cache entries,
  metadata, or application logs unless explicitly required and protected.
- Define cleanup/re-indexing steps for documents, vectors, and semantic-cache
  entries if a PII policy changes or sensitive content is discovered after
  ingestion.
- Define access, retention, deletion, and any separately protected mapping
  needed if pseudonymization must be reversible.
- Test that redaction does not remove identifiers or technical values needed
  for retrieval.

**Acceptance:** Ingestion tests prove the chosen PII policy, including both
expected redaction and preservation of non-sensitive technical content.

## 7. Align chunk sizing with embedding tokenization

**Status:** Not implemented.

- Confirm the tokenizer and maximum input size for each configured embedding
  model.
- Replace or supplement whitespace-based counting in
  [chunking.py](../src/indexing/chunking.py) with model-compatible token counts,
  or a conservative validated bound if tokenizer support is unavailable.
- Preserve overlap/semantic boundaries as appropriate and verify all chunks
  fit the embedding model's input limit.
- Re-index existing documents if the chunking strategy changes.

**Acceptance:** Tests count chunks using the configured model's tokenizer (or
validated conservative limit), cover long and unusual text, and demonstrate
that chunks remain within the model's limit.

## 8. Complete Cognito sign-in for the browser client

**Status:** Implemented in Terraform and the React client. Live sign-in validation is open.

Remaining work against the deployed stack:

- [ ] Review and apply the Terraform plan; confirm the Cognito domain, public
  app-client OAuth settings, and deployed frontend callback/sign-out URL.
- [ ] Build and deploy the React frontend, then verify hosted sign-in/sign-up
  completes the OAuth callback and the UI reflects signed-in state.
- [ ] Verify `POST /chat` succeeds with a valid ID token and API Gateway
  rejects missing, invalid, and expired JWTs before invoking Lambda.
- [ ] Verify token refresh/re-authentication and sign-out behavior against the
  deployed user pool and app client.

**Acceptance:** An unauthenticated browser can sign in through Cognito and
complete the hosted-login OAuth callback; the client sends a valid ID token
to `POST /chat`; missing or invalid tokens are rejected by API Gateway; expired
sessions refresh or return the user to sign-in; sign-out clears the session;
local development remains unauthenticated and has no Cognito sign-in controls.

## 9. Context engineering

**Status:** Implemented for the local API, the CLI, and the shared serverless route. Live serverless and React UI checks are open. The live serverless check waits on item 8.

- A follow-up such as "What can I do with it?" after "What is a vector database?" is answered in context, not refused as off topic.
- Retrieval embeds the most recent `FOLLOWUP_USER_TURNS` user questions joined to the current one. The code default is 3, and `.env` and `.env.serverless-local` set 10. Every cache layer is skipped for follow-ups.
- Generation sees a transcript of recent turns in both modes.
- The local API forwards prior `messages` turns, the CLI keeps its own turns, and serverless reads DynamoDB session history. All three feed the shared route (`src/agents/rag_routing.py`), with helpers in `src/agents/history.py`.
- Eval: `eval/followup_pairs.jsonl` and `scripts/eval_followup.py`. Baseline in [EVAL_RESULTS.md](EVAL_RESULTS.md#follow-up-retrieval-baseline).
- Known miss: `sw-01` ("What is HNSW?" after "What is Milvus?") fails in both modes. The join does not cause it, and the baseline raw query also misses.
- Re-run the React UI follow-up check. The streaming fix for `stream: true` is in `api_server.py`, with regression tests.
- Run the live serverless check on the deployed stack (item 32).

**Acceptance:** Local, CLI, React UI, and deployed runs answer the follow-up cases in `eval/followup_pairs.jsonl`. `sw-01` is either fixed or recorded as a known miss in [EVAL_LOCAL.md](EVAL_LOCAL.md).

## 10. Strengthen the local eval loop
**Status:** Not implemented. The LLM judge is not used. It was slow, used a weak
judge model, and was not needed for the current decisions.

The local MLflow harness ([EVAL_LOCAL.md](EVAL_LOCAL.md)) works, but nothing runs
the eval automatically.

- **CI regression gate.** Run the deterministic eval and fail the build when
  `pass_rate/out_of_scope` falls below a set floor.
  - Prerequisite: CI ([ci.yml](../.github/workflows/ci.yml)) runs no OpenSearch
    or Ollama, and the eval needs both. Pick one: add OpenSearch and Ollama as CI
    services (slower, needs a seeded index and a pulled model), run the gate in a
    separate scheduled or manual workflow, or gate only on the scope check, which
    doesn't need generation (see `scripts/eval_scope.py`).
  - Set the floor from a measured baseline run, not a guess, and record the
    baseline in [EVAL_LOCAL.md](EVAL_LOCAL.md).

**Acceptance:** A CI or scheduled job fails when the out-of-scope pass rate drops
below the documented floor, and passes on the current baseline.

## 11. Alert on Guardrail blocks

**Status:** Alarm in Terraform (`modules/observability`); not yet verified in AWS. Dashboard widget not added.

- The alarm `aws_cloudwatch_metric_alarm.guardrail_blocked` alarms on `answer/guardrail_blocked` (Sum over 5 minutes, threshold `guardrail_block_alarm_threshold`, default 5).
- Set the threshold from the block rate seen during item 4 validation.
- Add a dashboard widget that shows the block rate next to `answer/low_grounding`.
- Confirm after deployment that the alarm fires on a forced block.
- Later: break out blocks by policy type if the rate is high enough to need tuning. That requires logging the intervening policy from the `ApplyGuardrail` response.

**Acceptance:** A sustained rise in `answer/guardrail_blocked` raises an alarm,
and the dashboard shows the block rate next to `answer/low_grounding`.

## 13. Local guardrail parity

**Status:** Proposed; not approved.

Local mode has no PII screen on input or output, and no equivalent of the Bedrock
content filters. It runs the same regex prompt-attack check as serverless, and the
grounding check on output. Serverless adds Bedrock Guardrails.

- Add a `GUARDRAIL_PROVIDER` setting (`auto`, `bedrock`, or `local`).
- Implement a local provider on the Ollama client that exposes the same
  `screen_input` and `apply_output_guardrail` methods that `route_rag_query`
  already calls, so routing does not change.
- Start with regex PII redaction for the entity types in
  `src/agents/bedrock_guardrails.py`. Add an optional prompt-injection scanner
  (LLM Guard, ONNX) behind a flag, off by default, after benchmarking it on the
  target desktop.
- Document the differences: Bedrock content filters have no exact local
  equivalent. Topic scope is already the same in both modes (embedding scope gate).

**Acceptance:** With `GUARDRAIL_PROVIDER=local`, PII in a query or answer is
redacted, and the refusal behavior matches serverless on a shared set of
prompts. Unit tests cover both providers.

## 14. Screen jailbreak phrases on word boundaries

**Status:** Not implemented.

Only the command phrases use word boundaries now (`COMMAND_PHRASES` in
`src/agents/guardrails.py`). The jailbreak phrases still match as substrings, so
`hack` matches `hackathon` and `disregard` can match ordinary text.

- Change the jailbreak matching to word boundaries, as was done for command
  phrases.
- Check the change against the security test cases in
  `tests/unit/test_agents/test_strands_graph_agent.py` and against a set of
  benign questions that contain these words.

**Acceptance:** Known attack phrases are still blocked, and benign questions that
contain `hack` or `disregard` as part of another word are not blocked.

## 15. Improve the local answer model
**Status:** Default is `llama3.2:1b`, read from `OLLAMA_MODEL`. The latest clean
benchmark favors `llama3.2:3b` on pass rate, at about 1.8 times the latency.

Measured runs: [EVAL_RESULTS.md](EVAL_RESULTS.md#answer-quality-runs). The gap is about one question.

Still open:
- Decide the default: `llama3.2:3b` for pass rate, or `llama3.2:1b` for latency.
  Run each model again to measure the noise.
- The model-based query condenser was not adopted. On the 26-case eval it did not beat
  the join baseline. See [EVAL_RESULTS.md](EVAL_RESULTS.md#multi-hop-condenser-evaluation). - Keep the model choice in settings, so local and serverless can differ.

**Acceptance:** A chosen default, backed by repeated clean runs, with its latency
per answer recorded in [EVAL_LOCAL.md](EVAL_LOCAL.md).

## 16. Screen retrieved chunks for indirect prompt injection

**Status:** Not implemented; not approved.

Retrieved OpenSearch chunks reach the model without screening. A document in the
corpus could carry instructions that the model follows.

- Screen retrieved text in the routing step, before generation, with the
  pattern check and, if item 13 lands, the optional scanner.
- Add test cases that place injection text in an indexed document.

**Acceptance:** A chunk containing an injected instruction is dropped or
flagged before generation, and tests cover it.

## 17. Retire the keyword scope path

**Status:** Not implemented.

`src/agents/topic_scope.py` is used by the offline baseline in `scripts/eval_scope.py`,
by `guardrails.keyword_in_scope` (called only from the `topic_check` graph node, which
the runtime does not execute), and for `OUT_OF_SCOPE_ANSWER` in `rag_routing.py`.

- Decide whether to delete the node and its tests, or keep the keyword module as
  baseline-only with a clear label.

**Acceptance:** One of the two options is applied, and the graph config and tests
match it.

## 19. Measure scope-gate latency and cold start

**Status:** Not measured for serverless.

- Measure the extra Titan call for each follow-up.
- Measure the eight anchor embeddings that run once per Lambda container.

**Acceptance:** Recorded p50 and p95 latency for follow-ups, and the added cold
start time, are written to [EVAL_LOCAL.md](EVAL_LOCAL.md) or the deployment docs.

## 20. Alert on scope-gate failures

**Status:** Alarm in Terraform (`modules/observability`); not yet verified in AWS.

- The scope gate emits `scope/embedding_error` when its embedding call fails (`src/agents/guardrails.py`, passed through `_in_scope` in `src/agents/rag_routing.py`). The alarm fires when the Sum is at least `scope_error_alarm_threshold` (default 1) in 5 minutes.
- Confirm after deployment that a forced embedding failure raises the alarm.

**Acceptance:** A forced embedding failure raises the alarm.

## 21. Evaluate a fitted PCA projection (candidate)

**Status:** Candidate, not adopted. The fit and evaluation scripts were removed. The raw Titan vectors remain in `data/pca/` (gitignored), so the evaluation can be rebuilt without calling Bedrock again for the chunks.

Measurements are in [EVAL_RESULTS.md](EVAL_RESULTS.md#item-21-fitted-pca-projection).

**Why it is not in use:** The scope gate is the production control for out-of-scope queries, and it did not improve. Adopting the fit changes every stored vector and forces a full re-index. Each document change would also need a refit and another re-index. Revisit when the scope gate shows a clear gain, or when the corpus is large enough for a stable fit.

**Adopting it requires:**
- Re-indexing every document in `rag-kb` and `rag-cache`, because every stored vector changes.
- Loading the same matrix file in local and serverless through `BEDROCK_PCA_MATRIX_URI`, and bundling it in the Lambda package.
- Refitting and re-indexing whenever the corpus changes.
- Re-running the scope-gate evaluation (`eval/scope_labels.jsonl` and `eval/scope_heldout.jsonl`). Update the serverless threshold in `Settings.resolved_scope_threshold` if the best value moves.

**Open actions:**
- Rewrite the evaluation harness, because the fit and evaluation scripts were deleted.
- Delete the leftover local test indexes with `curl -X DELETE localhost:9200/rag-kb-ctl-rand,rag-kb-ctl-pca` if they exist.

**Acceptance:** Scope gate accuracy and retrieval recall on the labeled sets are
at least as good as the random projection, measured with the same harness on the
same chunks, before any production index is rebuilt. The Titan rows in
[EVAL_LOCAL.md](EVAL_LOCAL.md) match the matrix in use.

## 26. Option: make retrieval a Strands tool

**Status:** Option, not started. Needs an eval baseline first.

- Today the topic and security agents use Strands with no tools. Retrieval,
  caching, and generation are project code.
- Wrap retrieval as a `@tool` function on a Strands agent. Strands
  OpenTelemetry would then trace each tool call in the Lambda.
- Measure before and after with `scripts/eval_local.py`. Keep the change only if
  the pass rate, grounding, and latency hold.

## 27. Option: evaluate the Strands graph class

**Status:** Option, not started.

- `create_rag_graph` builds the routing graph in project code. The Strands SDK
  also has a graph class.
- Read the SDK documentation and confirm that it supports the early-exit
  conditional routing used by the topic and security checks. Do not switch
  without that confirmation.
- Compare trace output and test coverage against the current graph.

## 29. Complete post-apply setup for the deployed stack

**Status:** Open.

- Store the Tavily API key in `strands-rag-dev/tavily-api-key`. Terraform creates the secret empty. Do not populate `strands-rag-dev/redis-credentials`. The Redis cluster has AUTH disabled, and the Lambda does not read that secret.
- Confirm that the OpenSearch Serverless data-access policy maps the Lambda execution role. Otherwise retrieval and indexing return 403.
- Upload source documents to the `documents/` prefix. The indexing Lambda builds `rag-kb`. Prime `rag-cache` separately through the gated procedure in [OPERATIONS.md](OPERATIONS.md#6e-cloud-cache-priming-preflight-and-approval-gate).

**Acceptance:** A test question returns a grounded answer with sources from the deployed stack.

## 30. Raise the Terraform version floor

**Status:** Open. The declared floor is `>= 1.5.0`; the validation target is Terraform 1.17.2.

- Set `required_version = ">= 1.6.0"` in `infrastructure/terraform/versions.tf` once CI and prod run Terraform 1.6 or later.
- Update the `versions.tf` comment that explains the relaxed floor.

**Acceptance:** `terraform validate` passes in CI with Terraform 1.6 or later.

## 31. Add tests for new serverless code

**Status:** Open. Missing tests for the DynamoDB client, the Bedrock Converse request and response, and the frontend serverless adapter.

- DynamoDB client: local wiring against DynamoDB Local.
- Bedrock client: Converse request shape and response parsing.
- Frontend: `chatbots/react-chatbot/src/config/serverlessChat.js` maps the Lambda envelope correctly.

**Acceptance:** Each area has unit tests that run in `uv run pytest tests/unit` and `npm test`.

## 32. Run the frontend adapter against a deployed API

**Status:** Open.

- Run the React app against the deployed API Gateway and Lambda, and check sign-in, a chat turn, and a follow-up question.

**Acceptance:** The adapter works end to end on the deployed stack. This check also covers roadmap item 8.

## 33. Option: stream tokens through `converse_stream`

**Status:** Option, not started. The serverless path returns one chunk per answer.

## 34. Fix or document `bypass_cache` on the serverless path

**Status:** Open. `bypass_cache` has no effect on the Lambda path, and force-web passes through.

- Either make `bypass_cache` work on the serverless path, or document the current behavior in `docs/API_SERVER.md`.

**Acceptance:** The behavior matches the documentation, and a test covers it.

## 35. Option: add a local session store

**Status:** Option, not started. Local multi-turn works through the `messages` field. No session store exists.

## 37. Remaining follow-up scope leaks

**Status:** Open, reduced. The follow-up floor and the refused-turn filter are in place.
Measured leaks and remaining cases: [EVAL_RESULTS.md](EVAL_RESULTS.md#item-37-follow-up-scope-leaks).
- Refused turns are not stored or reused as history (serverless persist, local
  history filter), so an off-topic turn cannot be joined to a later follow-up.
- The sets have one prior turn per follow-up. Production joins up to `FOLLOWUP_USER_TURNS`
  turns, so check the floor with multi-turn histories.

**Acceptance:** No out-of-scope follow-up in the tuning or held-out sets passes the gate,
and the in-scope follow-ups that the floor blocks are reviewed.

## 38. Answer what the knowledge base does not cover (Pinecone regression)

**Status:** Open. "Can you tell me more about pinecone vector database" returns a Milvus
answer. The KB has no Pinecone sources, so retrieval returns Milvus passages with
relevance 0.76, which is above the web fallback threshold (0.15). No check flags the
gap. Item 36 added a check for names the model supplies, but this answer names nothing
new, so that check does not fire.

- Tried and not shipped: treating any question term missing from the sources as a gap.
  It routed generic phrasing ("obscure thing") to the web and added false notes, so
  three existing grounding tests failed.
- Options: (a) detect entity-like terms (product or person names) and treat only those
  as gaps; (b) always add a note when a distinctive term is missing, without web routing;
  (c) keep the current behaviour and document it.

**Acceptance:** A question that names an entity absent from the KB gets web search when
web search is enabled, or a note that the KB has no sources on it. Generic phrasing does
not trigger either.

## 39. Follow-up continuations blocked by the standalone floor

**Status:** Open. Known regression. "Continue telling me more about it" after an in-scope
answer is refused when the raw question scores below the floor (0.40 local). Joined with the
earlier turn it scores about 0.41 to 0.45, below the 0.50 threshold.

- Measurements: [EVAL_RESULTS.md](EVAL_RESULTS.md#item-39-continuations-blocked-by-the-standalone-floor). The known misses are listed in `tests/eval/test_scope_floor.py` as strict xfails.
- Tried and rejected: word lists of continuation words (hand-picked, fail on new phrasing) and
  the cosine between the new question and the prior turn. The cosine does not separate them (figures in EVAL_RESULTS).
- Options: (a) accept a follow-up whose joined score passes and whose topic matches the
  accepted topic lexicon (item 40); (b) rely on the joined check and post-generation
  grounding for continuations, and test how many off-topic answers that lets through; (c) a
  small classifier on follow-ups, with its cost measured.

**Acceptance:** The known-gap list in `tests/eval/test_scope_floor.py` is empty, and no
off-topic continuation in the eval sets is accepted.

## 40. Accepted topic lexicon from the knowledge base

**Status:** Open. Proposed by the user. Replaces hand-picked word lists with terms taken from
the data.

- Build a lexicon from the indexed KB (distinctive terms in `rag-kb`) plus a curated list of
  product and vendor names (for example Pinecone, Weaviate, Qdrant, Chroma), kept in a file
  that is reviewed like code.
- Use it as positive evidence in the scope gate and in the coverage check (item 38): a term in
  the lexicon is on topic even when the KB has no sources on it, so the answer must say so.
- Keep it out of the answer path: it decides scope and coverage only.

**Acceptance:** "Can you tell me more about Pinecone" is accepted and answered with a clear
note that the KB has no Pinecone sources (or web search, if item 38 chooses it). The lexicon is
generated by a script and reviewed in the diff, not edited by hand in the code.

## 41. Clear cloud cache metadata across auth sessions

**Status:** Not implemented; follow-up from the cloud RAG review.

- Clear the authenticated cloud cache-question list and related error state on sign-out.
- Close or hide the cache drawer when the session ends.
- Cancel or invalidate an in-flight cache request so a response from the previous session cannot repopulate the list.
- Add a browser regression test that signs out and verifies the previous user's cache metadata is not rendered.

**Acceptance:** Cache-question metadata fetched for one authenticated session is not visible after sign-out or to a later session in the same browser instance.

## 42. Bind indexing recovery to the deployment region

**Status:** Not implemented; follow-up from the cloud RAG review.

- Restrict write-mode indexing recovery to the required `us-east-1` deployment region, or include the region in the approval identity and validate it against the selected resources.
- Keep dry-run recovery available for inspection without changing AWS resources.
- Test that a valid stage approval cannot authorize a write against another region.

**Acceptance:** A recovery write for `dev`, `staging`, or `prod` can target only the approved stage resources in `us-east-1`; non-`us-east-1` targets are rejected before any write.

## 43. Review temporary AOSS network access

**Status:** Open. The collection policy sets `AllowFromPublic = true` (`infrastructure/terraform/modules/data/main.tf`). Its `SourceVPCEs` entry comes from `aoss_source_vpce_id`, which may not match the Terraform-managed endpoint.

- Confirm which VPCE should serve the deployed Lambda traffic, and reconcile it with the Terraform-managed endpoint.
- Replace `AllowFromPublic = true` with the final least-privilege network policy after the endpoint is confirmed.
- Verify the final network policy, collection ID ARN, and cache-prime data and IAM permissions in a read-only plan before deployment.

**Acceptance:** The AOSS network policy permits only the intended private path, the VPCE discrepancy is resolved, and the final collection-ID-scoped `aoss:APIAccessAll` and cache-prime permissions are verified.

## 44. Deploy the web client from main

**Status:** Open. The client from `main` is published (bundle `main.431a2137.js`). The signed-in check is not done.

- Build the React client with the serverless environment variables and publish it to the `frontend/` prefix, then invalidate CloudFront ([DEPLOYMENT.md](DEPLOYMENT.md), section 6.4).
- Verify sign-in and one chat turn on the live site. Needs a signed-in browser session.

**Acceptance:** The live site serves the build from `main`, and a signed-in user gets an answer.

## 45. Set the output grounding threshold

**Status:** Open. The relevance threshold is 0.3 and the grounding threshold is 0.25 on guardrail version 6. At 0.25, three of six measured answers pass grounding. The final value is not chosen yet.

- Measured with `ApplyGuardrail` on version 5, using unfiltered local answers for six in-scope eval questions. Grounding scores were 0.01 to 0.40, and relevance was 1.0.
- Options: lower the grounding threshold, remove the contextual grounding filter and rely on the lexical grounding check in the app, or change the answer style so answers stay closer to the retrieved text.

**Acceptance:** A chosen grounding setting, tested on the eval questions with the live guardrail, lets grounded answers through and still blocks off-topic ones.

## Background for open items

- Bedrock Guardrails protect configured runtime paths; they do not automatically
  sanitize stored documents, embeddings, caches, or logs.
- PII anonymization changes the returned content, not necessarily the original
  content in model invocation logs. Review CloudWatch logging, encryption,
  retention, and least-privilege access before handling regulated data.
- The current Bedrock policy covers selected PII entity types only. Add custom
  entity patterns only when requirements and representative tests justify them.
- Track implementation and live AWS validation separately: a passing local
  suite does not establish deployed behavior.
