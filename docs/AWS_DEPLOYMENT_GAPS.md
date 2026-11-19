# AWS deployment gaps

What stands between "serverless-local works" (see
[SERVERLESS_LOCAL.md](./SERVERLESS_LOCAL.md)) and a working **AWS** deployment.
This complements the deploy runbook in
[docs/DEPLOYMENT.md](DEPLOYMENT.md).

> Status legend: ✅ resolved · ⚠ open, tracked in [ROADMAP.md](ROADMAP.md).
> Items marked **(confirm)** have NOT been verified against a live AWS account.

---

Open work is tracked in [ROADMAP.md](ROADMAP.md). This document keeps background and evidence only.

---

## Deployment blockers and their status

### 1. ✅ Bedrock inference model

All tfvars files and the root and compute module defaults use `amazon.nova-lite-v1:0`.
It is active, on demand, and needs no access form. Prod overrides the model to
`amazon.nova-pro-v1:0`.

To use Claude instead, submit the Anthropic First-Time-Use form for the account, then set
`bedrock_model_override` to an active profile ID, such as
`us.anthropic.claude-haiku-4-5-20251001-v1:0`. The chosen model must be enabled for the
deploying account and Region.

### 2. ✅ Lambda package built from `src/`

`infrastructure/lambda/build_lambda_package.sh` builds a reproducible arm64 ZIP from `src/`
with the serverless runtime dependencies. The build-lambda CI job uploads `lambda.zip` and
`lambda.zip.sha256`. Terraform uploads the package to the artifact bucket under a
content-addressed key, and both Lambdas reference that object version. Rebuild the ZIP and
regenerate the saved plan whenever the source, dependencies, package bytes, or hash change
([DEPLOYMENT.md](DEPLOYMENT.md), section 4).

### 3. ✅ Terraform remote-state backend bootstrapped
`backend.tf` points at S3 bucket `strands-rag-tfstate` and DynamoDB lock table
`strands-rag-tflock`. Both were created by hand in us-east-1 on 2026-11-15
(Terraform cannot create its own state store). See [DEPLOYMENT.md](DEPLOYMENT.md) step 3.

### 4. ✅ Terraform stack deployed with a regional REST API

The stack is deployed with Terraform automation. The API is a regional REST API,
because an HTTP API cannot use the `MOCK` health integration and WAF rejected its
stage ARN. The REST API keeps the public `GET /health` MOCK response,
Cognito-protected `POST /chat`, explicit CORS preflights, the named `default`
stage, throttling, and the API-stage WAF association. Terraform uploads the arm64
Lambda package to a separate encrypted, versioned S3 artifact bucket, because the
55.6 MB ZIP exceeds the direct Lambda upload limit.

---

## Region and account

### 5. ✅ Project Region

The project Region is US East (N. Virginia), `us-east-1`. It matches `aws_region` in every
tfvars file.

### 6. ✅ Service and model availability in us-east-1

`amazon.nova-lite-v1:0` is `ACTIVE` in Bedrock in `us-east-1`. The OpenSearch Serverless and
ElastiCache APIs are available in that Region. Re-verify if the Region changes.

---

## Configuration / secrets gaps

### 7. ⚠️ Secrets Manager values
The compute module creates **empty** Tavily and Redis secrets. Store the Tavily key after apply
([DEPLOYMENT.md](DEPLOYMENT.md), section 6.1). The Redis secret is unused, because the Redis
cluster has AUTH disabled. In the cloud, `_resolve_tavily_api_key` reads
`SECRETS_TAVILY_API_KEY` from Secrets Manager. Locally, a plain `TAVILY_API_KEY` env var is used.

### 8. Constraint: PCA projection must match at index and query time
`BedrockClient` reduces Titan's 1536-dim embeddings to 768-dim. With
`bedrock_pca_matrix_uri` unset it uses a deterministic built-in projection
(stable across processes). KB documents and queries MUST be embedded with the
**same** projection — if you set/change `bedrock_pca_matrix_uri`, re-index the
knowledge base.

---

## Operational gaps

### 9. ✅ OpenSearch Serverless data-access policy

The Terraform data policy includes the deploying principal and the computed
`strands-rag-${stage}-lambda-exec` role ARN, alongside the compute module's `aoss:APIAccessAll`
permission. After a stage apply, verify that the deployed policy includes the role before
retrieval or indexing. Network access is tracked separately in ROADMAP item 43.

### 9b. ✅ Frontend adapter for the serverless response

The React app calls `POST /chat` in serverless mode through
`chatbots/react-chatbot/src/config/serverlessChat.js`. `App.js` branches on
`isServerlessMode()`, sends the serverless request body, and parses the single JSON response.
It maps `tier_used` to `cached`, `web_search`, or `rag`. A stable per-session id keeps
multi-turn history. Local-mode SSE streaming is unchanged.

The adapter has been checked against a simulated Lambda envelope, not a deployed API. Unit
tests are ROADMAP item 31, and a live run is item 32.

### 10. ⚠️ Index + document population
`rag-kb` / `rag-cache` indexes and real documents don't exist until the indexing
pipeline runs. Post-deploy, upload documents to the S3 `documents/` prefix to
trigger the indexing Lambda (S3 `ObjectCreated`). Until then, KB retrieval is
empty.

### 11. ✅ Terraform `count` depends on a plan-time value

`enable_s3_trigger` is the literal `true` in `infrastructure/terraform/main.tf`, so the compute
module's S3-trigger `count` is known at plan time. It does not depend on
`module.frontend.documents_bucket_id`.

### 12. ⚠️ Terraform version target
The declared compatibility floor remains `>= 1.5.0`; use Terraform 1.17.2 for
validation and deployment when available. Run formatting, initialization,
validation, and a fresh stage-specific saved plan after the package and all
configuration edits are finalized. Do not reuse a plan generated before those
changes.

---

## Verified working

- ✅ Serverless **code path** runs end-to-end locally (shared route → Bedrock via
  Converse → OpenSearch k-NN → Redis cache).
- ✅ Titan embeddings invoke successfully (`us-east-1`).
- ✅ Terraform `validate` passes for all seven modules.
- ✅ `BedrockClient` Converse migration verified against real Bedrock (Nova).
- ✅ The **real Lambda handler** (`agentcore_handler.lambda_handler`) runs
  end-to-end locally with injected local backends (OpenSearch/Redis/DynamoDB +
  real Bedrock) via `scripts/run_lambda_handler_local.py`: HTTP 200 responses,
  **DynamoDB session history load + persist across turns**, and the HTTP 400
  validation path all pass. This exercises production handler behavior the GUI
  shim does not (session persistence, the serverless response envelope).

> Note: DynamoDB session persistence is validated **locally** (DynamoDB Local
> container). The deployed tables come from the Terraform stack.

---
