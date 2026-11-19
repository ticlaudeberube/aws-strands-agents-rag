# Serverless Deployment Guide (AWS, Terraform)

Status: **the `dev` stack has observed resources in `us-east-1`; staging and prod are not applied.**

This guide is the pick-up point for deploying or changing the AWS (cloud) mode
of the Strands Agents RAG application. The connected AWS account currently
contains the deployed `dev` resources shown in [ARCHITECTURE.md](ARCHITECTURE.md);
inspect the saved plan and state before any approval. The corrected
configuration uses a REST API for the static health response and WAF stage
association, and uploads the Lambda package to a separate S3 artifact bucket.
Apply remains approval-gated.

Read-only VPC-attached AOSS diagnostics are opt-in for dev. Keep
`enable_aoss_diagnostics` false unless a diagnostic deployment is approved. The
function is VPC-attached, has no API Gateway route, and reports sanitized index
metadata only. It does not bootstrap or mutate indexes. Index bootstrap happens
automatically in the serverless indexing Lambda before its first document write;
local mode is unchanged.

The following commands are documented only. They must not be run until the
package is built, the read-only plan is reviewed, and the named `dev` stage has
explicit approval for apply or invocation:

```bash
REPO=$(git rev-parse --show-toplevel)
cd "$REPO"
infrastructure/lambda/build_lambda_package.sh
unzip -l infrastructure/lambda/dist/lambda.zip | grep 'src/diagnostics/aoss_diagnostic_handler.py'

cd "$REPO/infrastructure/terraform"
terraform init -reconfigure \
  -backend-config="key=serverless-deployment/dev/terraform.tfstate"
terraform plan -out=dev-aoss-diagnostics.tfplan \
  -var-file=environments/dev.tfvars \
  -var='enable_aoss_diagnostics=true' \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
terraform show -no-color dev-aoss-diagnostics.tfplan

# After explicit approval for the dev stage and only after rechecking the plan:
terraform apply dev-aoss-diagnostics.tfplan

# After the approved package is deployed and the VPC-only preflight is authorized:
aws lambda invoke --region us-east-1 \
  --function-name strands-rag-dev-aoss-diagnostic \
  --cli-binary-format raw-in-base64-out \
  --payload '{"action":"inspect"}' /tmp/aoss-diagnostic.json
cat /tmp/aoss-diagnostic.json
```

The plan should add only the opt-in diagnostic Lambda, its separate role and
read-only AOSS data-policy principal, and its retained log group. Stop for
review if it replaces the collection, VPC endpoint, existing Lambdas, Redis,
DynamoDB tables, or any other stateful resource. The invocation output uses
`indexes.kb` and `indexes.cache`: `exists_http_status` should be 200 or 404,
`mapping.vector_dimension` should match the configured embedding dimension,
`document_count` is numeric metadata, and `network.dns_reachable`/
`network.tcp_reachable` report reachability from the diagnostic Lambda's VPC.
`http_status` and
`error_type` are sanitized failure metadata only. The output never includes
`_source`, questions, answers, vectors, tokens, cookies, credentials, or
secrets. Run this VPC-only index preflight before any approved cache primer or
redrive. The local Ollama cache-sync script uses a local OpenSearch path and
cannot use this cloud AOSS endpoint. Keep the cache-primer and redrive approval
gates intact.

### 6d. AOSS index repair plan and approval gate

The repair Lambda is a separate, dev-only, VPC-attached resource. Terraform
creates none of it by default. Setting `enable_aoss_index_repair=true` for
`staging` or `prod` fails Terraform validation through a stage precondition. The
repair function has no API Gateway route or permission and is not a replacement
for the read-only diagnostic. It can inspect both fixed indexes, then delete and
recreate only an empty invalid `rag-kb`; the existing idempotent client path may
create a missing `rag-cache` but never deletes that cache index.

Build the finalized package and create a read-only plan first. Run these
commands only as documentation until the plan is reviewed and the named `dev`
stage has explicit approval:

```bash
REPO=$(git rev-parse --show-toplevel)
cd "$REPO"
infrastructure/lambda/build_lambda_package.sh

terraform -chdir=infrastructure/terraform init -backend=false
terraform -chdir=infrastructure/terraform plan \
  -var-file=environments/dev.tfvars \
  -var='enable_aoss_index_repair=true' \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
```

Before any repair invocation, export a point-in-time backup of the stage
analytics table, record its export ARN and the read-only AOSS inspect result in
the change record, and obtain explicit approval for the destructive scope. The
backup is an attestation precondition, not a permission for the Lambda to read
DynamoDB. The repair role has no DynamoDB, Secrets Manager, Bedrock, Redis, or
document-write permissions.

From an authorized VPC-connected operator path, inspect without mutation:

```bash
aws lambda invoke --region us-east-1 \
  --function-name strands-rag-dev-aoss-index-repair \
  --cli-binary-format raw-in-base64-out \
  --payload '{"action":"inspect"}' /tmp/aoss-index-repair-inspect.json
cat /tmp/aoss-index-repair-inspect.json
```

The inspect response is sanitized metadata only. It contains index existence,
mapping summaries, numeric counts, HTTP status, and error type. It never contains
OpenSearch `_source`, questions, answers, vectors, backup credentials, or raw
exception text. Stop if `rag-kb` is non-empty, its mapping is valid, the target
configuration is unexpected, or any stateful resource appears replaced in the
Terraform plan.

Only after the backup, inspect result, change record, and written approval are
complete, submit the exact dev-bound approval token. Replace the placeholder
backup reference with the recorded export ARN; do not put credentials or
secrets in the payload:

```bash
cat >/tmp/aoss-index-repair-approval.json <<'JSON'
{
  "action": "repair",
  "stage": "dev",
  "approve": "REBUILD_AOSS_INDEXES:dev",
  "analytics_backup_reference": "<approved DynamoDB export ARN>",
  "analytics_backup_confirmed": true
}
JSON

aws lambda invoke --region us-east-1 \
  --function-name strands-rag-dev-aoss-index-repair \
  --cli-binary-format raw-in-base64-out \
  --payload file:///tmp/aoss-index-repair-approval.json /tmp/aoss-index-repair-result.json
cat /tmp/aoss-index-repair-result.json
```

This operation has a deliberately destructive scope. It rereads mapping and
count immediately before deleting only an empty invalid `rag-kb`, then delegates
index creation to the existing idempotent client. It does not reindex documents,
prime the cloud cache, or change local data. The local
`document_loaders/sync_responses_cache.py` path uses the local OpenSearch backend
and is not a cloud AOSS path. The cloud `scripts/prime_serverless_cache.py`
utility is a separate operation with its own dry-run and `PRIME_CACHE:dev`
approval gate. Do not use either cache workflow as a substitute for this repair
preflight.

---

## 0. TL;DR — what's done, what's left

Done:
- Application code for both modes (local Ollama/OpenSearch/FastAPI + serverless
  Bedrock/OpenSearch/Lambda), selected by `DEPLOYMENT_MODE`.
- Full Terraform stack under `infrastructure/terraform/` (seven modules:
  networking, data, guardrails, compute, api, frontend, observability).
- The remote-state backend is bootstrapped, with state stored per stage.
- The `dev` environment has observed resources and partial remote state from an
  initial apply attempt. Staging and production are not applied.
- `terraform validate` + `terraform fmt -check` pass for the whole root module.

Before the next approved AWS deployment:
1. Configure AWS credentials and confirm Bedrock model access in `us-east-1`.
2. Build the finalized Lambda deployment artifact and matching SHA-256 hash.
3. Inspect the matching stage state and create a fresh saved plan.
4. Review the corrected REST API, artifact bucket/object, Lambda versions, and
   any stateful-resource changes.
5. Apply only the reviewed saved plan after explicit approval for that stage.
6. Build and publish the React frontend, then load the OpenSearch indexes and KB
   after the stack is ready.

The initial `dev` apply was partial, so do not assume the stack is empty or
reuse an old plan. The detailed state inspection and approval workflow is below.

---

## 1. What "the backend bucket doesn't exist yet" means

Terraform records everything it creates in a **state file**. For team/prod use,
that state is stored remotely in **S3**, with a **DynamoDB table** used as a lock
so two applies can't run at once. This project configures that in
`infrastructure/terraform/backend.tf`:

```hcl
terraform {
  backend "s3" {
    bucket         = "strands-rag-tfstate"          # S3 bucket holding the state file
    # key is set per stage at init (see step 5)
    region         = "us-east-1"
    dynamodb_table = "strands-rag-tflock"           # DynamoDB table for state locking
    encrypt        = true
  }
}
```

Chicken-and-egg: Terraform cannot create its own state bucket, because it needs
the bucket to exist *before* it can initialize against it. So the state bucket
and lock table are a **one-time bootstrap** you create first.

> This is NOT the application's document bucket. The app bucket
> (`strands-rag-<stage>-documents`, in the `frontend` module) is created by
> Terraform during `apply`. The *backend* bucket (`strands-rag-tfstate`) must
> pre-exist and only stores Terraform's own state.

Local validation uses `terraform init -backend=false`, which skips the remote
backend and checks only the configuration. Plan and apply need the real backend,
so run `terraform init` without that flag.

---

## 2. Prerequisites

- **Terraform 1.17.2** is the validation/deployment target when available. The
  configuration keeps a compatible `>= 1.5.0` floor for older environments.
- **AWS CLI** configured with credentials that can create VPC, Lambda, API
  Gateway, Cognito, DynamoDB, OpenSearch Serverless, ElastiCache, S3,
  CloudFront, WAF, IAM, Secrets Manager, and CloudWatch resources.
- **Node.js + npm** (to build the React frontend).
- **Python 3.12** + the project deps (to package the Lambdas).
- **Amazon Bedrock model access** enabled in your target region for
  `amazon.nova-lite-v1:0` (default) and `amazon.titan-embed-text-v1`
  (request access in the Bedrock console — this is per-account/per-region and
  easy to forget).

Pick a region. The backend is written for `us-east-1`; if you change it, update
`backend.tf` and the `aws_region` variable.

---

## 3. Bootstrap the Terraform state backend (one time per account)

Run the standalone bootstrap root BEFORE the first main-stack `terraform init`.
This configuration keeps local state, has no backend block, and defines only
the S3 state bucket and DynamoDB lock table. Run it once per AWS account. Its
`apply` command creates AWS resources, so review the plan and get approval
before running it.

The default names match `infrastructure/terraform/backend.tf` and the default
region is `us-east-1`:

```bash
terraform -chdir=infrastructure/terraform/bootstrap init
terraform -chdir=infrastructure/terraform/bootstrap plan -out=tfplan
# After reviewing tfplan and approving the AWS resource creation:
terraform -chdir=infrastructure/terraform/bootstrap apply tfplan
```

The bootstrap resources have S3 versioning, AES-256 server-side encryption,
public-access blocking, and DynamoDB point-in-time recovery. Keep the
bootstrap directory's local Terraform state so repeated runs remain managed
by Terraform. If you override a name or region, update `backend.tf` to match.

Do not use the application document bucket for Terraform state. The backend
bucket only stores Terraform state, and the lock table only coordinates
Terraform operations. See the bootstrap root's
[`README.md`](../infrastructure/terraform/bootstrap/README.md) for its inputs
and the next main-stack initialization command.

---

## 4. Package the Lambda deployment artifact

The package is uploaded by Terraform to a separate private, AES-256 encrypted,
versioned artifact bucket. The object key includes the hexadecimal SHA-256 digest
(`filesha256`), while the base64 SHA-256 digest in `lambda.zip.sha256` is passed
separately as `lambda_source_code_hash`. Together they make changed packages
produce a new object and update both Lambdas without using the Lambda API's 50 MB
direct-upload path. Build and verify the artifact before planning:

```bash
infrastructure/lambda/build_lambda_package.sh
stat -f '%z bytes' infrastructure/lambda/dist/lambda.zip
openssl dgst -sha256 -binary infrastructure/lambda/dist/lambda.zip | openssl base64
cat infrastructure/lambda/dist/lambda.zip.sha256
```

The script bundles `src/` and the serverless runtime dependencies listed in
`infrastructure/lambda/requirements-lambda.txt`. It pulls `manylinux2014_aarch64`
wheels because the functions run on arm64 (Graviton2). Local-mode-only libraries
(ollama, fastapi, uvicorn) are excluded. Both Lambda functions share the same
package.

### Lambda tracing and the ADOT wrapper

Both Lambda functions keep Terraform `tracing_config { mode = "Active" }` for
X-Ray. The separate `enable_otel` setting controls the chat Lambda's
`AWS_LAMBDA_EXEC_WRAPPER` environment variable. Set it to `true` only when a
compatible ADOT Lambda layer is attached and provides `/opt/otel-instrument`.
Installing `aws-opentelemetry-distro` into the deployment ZIP does not create
that `/opt` layer path by itself.

The dev environment explicitly sets `enable_otel = false` because its deployed
functions have no compatible ADOT layer. This removes the invalid wrapper from
the chat function while retaining X-Ray Active tracing; the indexing function
also has no wrapper. The compute module has no layer ARN variable or `layers`
attachment, so staging and production, whose existing default is `true`, have
no supported layer deployment path in this Terraform stack. Treat those stages
as blocked until the module adds that wiring or an explicitly documented
external attachment process is approved. Do not invent a layer ARN, apply those
stages with the wrapper enabled, or rely on the ZIP dependencies alone.

---

## 5. Deploy the infrastructure

Each stage keeps its own state object. Initialize the matching backend key first,
then inspect the existing remote state. A failed apply can leave successful
resources in state, so do not assume this stack is empty. The API Gateway HTTP
API resources from the failed `dev` attempt are intentionally replaced by the
regional REST API graph; Cognito, WAF, networking, data, guardrail, frontend,
and other completed resources remain managed at their existing Terraform
addresses where possible.

```bash
REPO=$(git rev-parse --show-toplevel)
cd "$REPO/infrastructure/terraform"
terraform init -reconfigure -backend-config="key=serverless-deployment/dev/terraform.tfstate"
terraform state list
terraform state show 'module.api.aws_api_gateway_rest_api.this' # current REST API target, may be absent in partial state
terraform state show 'module.api.aws_apigatewayv2_api.this' # old partial address, may be absent
terraform state show 'module.api.aws_wafv2_web_acl.this'
```

Finalize the ZIP and its hash before creating the saved plan. The path and hash
must remain unchanged from plan review through apply. Use the matching stage
key for `staging` or `prod`.

```bash
terraform plan -out=tfplan -var-file=environments/dev.tfvars \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
terraform show -no-color tfplan
terraform show -json tfplan > /tmp/dev-deployment-fix-tfplan.json
```

Review the fresh `tfplan` for the REST API resources, named `default` stage,
REST WAF association, separate artifact bucket/object, and both Lambdas using
S3 object/version. Do not reuse a plan created before the final Terraform edits
or package build. After review and explicit approval for the `dev` stage only,
apply exactly the reviewed saved plan:

```bash
terraform apply tfplan
```

Apply is never automatic. Do not apply a plan that has changed after review.

### OpenSearch Serverless network policy and endpoint status

For the classic collection hostname ending in `.us-east-1.aoss.amazonaws.com`,
the networking module creates an
`aws_opensearchserverless_vpc_endpoint` resource for the collection endpoint. A
generic `aws_vpc_endpoint` for `com.amazonaws.us-east-1.aoss` does not provide
the collection-endpoint private DNS path.

The current Terraform data module does **not** use that managed endpoint in the
collection network policy. It currently sets `AllowFromPublic = true` and also
adds `SourceVPCEs` from the supplied `aoss_source_vpce_id` variable. The dev
value is `vpce-00d09aa6e8bc055f8`; the managed endpoint is a separate resource
and is not wired into this policy. Therefore the deployed configuration must be
treated as temporarily public, not as a private AOSS path. The saved-plan
expectations below must not claim that Terraform updates the policy to
`vpce-0dbb8fdf42119daf1` or removes the supplied endpoint.

If a deployed stage has indexing connection timeouts, initialize Terraform with
that stage's remote-state key and create a fresh read-only plan. Review the
actual network policy, collection, Lambda functions, Redis, and DynamoDB
resources before any approval. Do not apply a plan expecting private access
until the Terraform wiring is changed to pass the managed endpoint and set
`AllowFromPublic = false`; that infrastructure change is outside this
documentation update. Any temporary public access remains an explicit security
risk and requires stage approval. Keep the cache-prime and indexing approval
gates intact.

Useful outputs after apply:
- `api_endpoint` — API Gateway base URL (POST /chat, GET /health)
- `cloudfront_domain` — the SPA URL
- `user_pool_id`, `user_pool_client_id` — Cognito, for the React build
- `cognito_domain` — Cognito managed-login domain for the React build
- `documents_bucket_id` — S3 bucket for KB documents + frontend assets
- `opensearch_collection_endpoint` — for app config / index creation

### Before a production deployment

Run the `aws-well-architected-review` skill once against this stack before the
first `prod` apply. It checks the Terraform and application code against the
AWS Well-Architected Framework and reports prioritized findings. Do not run it
on every change; a single pre-production pass is enough unless the architecture
changes materially.

---

## 6. Post-deploy application steps

### 6a. Secrets
Populate the Secrets Manager secrets created by the `compute` module (values are
intentionally NOT stored in Terraform state):
- Tavily API key secret
- Redis credentials secret (if used)

```bash
aws secretsmanager put-secret-value \
  --secret-id <tavily-secret-name-from-output-or-console> \
  --secret-string 'YOUR_TAVILY_KEY'
```

### 6b. OpenSearch indexes
The two indexes (`rag-kb`, `rag-cache`, 768-dim cosine HNSW m=30/ef_construction=200)
are created by the application at runtime via `OpenSearchClient.ensure_indexes()`,
not by Terraform (OpenSearch Serverless doesn't support index mappings in TF).
They are created on first use / first indexing run.

### 6c. AOSS index preflight

Use the opt-in diagnostic Lambda from a VPC-connected path before priming the
cache or re-driving indexing. Its only accepted event is `{"action":"inspect"}`;
there is no bootstrap action and no API Gateway or public route. The serverless
indexing Lambda owns index creation and calls `ensure_indexes()` once per warm
client before its first document operation. Concurrent creators are rechecked;
existing indexes are accepted without delete or mapping replacement.

A successful preflight confirms endpoint DNS/TCP reachability, index existence,
the vector field/type/dimension mapping summary, and a numeric count. It does
not prove document content, answer correctness, or source correctness. A 403,
400, or other HTTP failure is reported only as a status and exception type. Do
not paste or log any raw OpenSearch response.

The local `document_loaders/sync_responses_cache.py` Ollama cache-sync script
uses a local plain-HTTP OpenSearch path and cannot use this cloud AOSS endpoint.
It remains incompatible with this cloud preflight and must not be used for cloud
cache priming.

Serverless clients load cached question metadata from the Cognito-protected
`GET /cache/questions` route. The Lambda reads the vector store from the
production graph's `backends.vector_store` entry. The route returns only up to
100 deduplicated question records (`id` and `question`), not answers, sources,
tokens, cookies, or session data. If the cache index exists but returns no
records, the authenticated route returns HTTP 200 with `{"questions": []}`.
Backend failures remain sanitized HTTP 500 responses. Local mode continues to
use `GET /v1/cache/questions`.

### 6e. Cloud cache priming preflight and approval gate

Cloud cache priming is separate from the local-only
`document_loaders/sync_responses_cache.py`. That loader uses Ollama/nomic
embeddings and plain HTTP OpenSearch and must not write to the cloud cache. The
cloud path uses Bedrock Titan (`amazon.titan-embed-text-v1`, 1536 dimensions),
the deterministic 1536-to-768 projection, and Classic AOSS ID-less writes.
These embedding spaces are incompatible even though both indexes are 768
dimensional.

Build the package before planning the optional Lambda. The package must include
the handler and its fixed source file:

```bash
infrastructure/lambda/build_lambda_package.sh
unzip -l infrastructure/lambda/dist/lambda.zip | grep -E 'src/cache_prime/cache_prime_handler.py|data/responses_with_sources.json'
```

The cache-prime Lambda is disabled by default. It is a separate VPC-attached
dev-only function with a dedicated role, retained log group, Active X-Ray, the
existing private subnets/security group, and no API Gateway route or
`aws_lambda_permission`. It has AOSS collection-metadata access to `rag-vectors`
and data access only to the `rag-cache` index, Titan v1 `InvokeModel`, and no
delete, DynamoDB, Secrets Manager, Redis, or user-traffic permissions.

The function uses the shared stage Lambda security group. The group has no inbound
rules. It retains the existing all-outbound rule because the chat and indexing
Lambdas share it and need Redis as well as HTTPS endpoints; cache-prime traffic
still uses HTTPS to the managed AOSS endpoint. Enabling staging, prod, or a
region other than `us-east-1` fails a Terraform precondition:

```bash
terraform -chdir=infrastructure/terraform plan \
  -var-file=environments/dev.tfvars \
  -var='enable_aoss_cache_prime=true' \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
```

Before an approved write, run the existing read-only diagnostic and record its
sanitized endpoint, mapping, and count result. Record the change approval and
preflight attestation string `AOSS_PREFLIGHT:dev`. The Lambda's closed payload
accepts only the packaged selector `responses_with_sources`, a limit from 1 to
100, the exact approval token `PRIME_CACHE:dev`, and the stage `dev`:

```json
{
  "action": "prime",
  "stage": "dev",
  "source": "responses_with_sources",
  "limit": 100,
  "approval": "PRIME_CACHE:dev",
  "preflight_attestation": "AOSS_PREFLIGHT:dev"
}
```

Inspect and dry-run payloads are non-mutating. They use the same stage, source,
and limit but omit approval fields:

```json
{"action":"inspect","stage":"dev","source":"responses_with_sources","limit":100}
{"action":"dry_run","stage":"dev","source":"responses_with_sources","limit":100}
```

The local utility remains a no-network validator by default. Its approved write
mode delegates to the AWS control plane and never constructs a cloud AOSS
client on the laptop. It rejects source, endpoint, index, table, and function
overrides in delegation mode. The command is:

```bash
uv run python scripts/prime_serverless_cache.py \
  --write --invoke-lambda --stage dev --limit 100 \
  --preflight-attestation AOSS_PREFLIGHT:dev \
  --approve PRIME_CACHE:dev
```

The command invokes only
`strands-rag-dev-aoss-cache-prime` in `us-east-1`. The function validates the configured collection endpoint and cache mapping
before writing, bounds and deduplicates source rows, checks logical cache keys
before embedding, never deletes or recreates an index, omits explicit document
IDs, and returns counts/status and sanitized error types only. It does not return or log questions, answers,
sources, vectors, tokens, cookies, credentials, or raw exception text. Do not
run the command, invoke a production Lambda, prime a cache, reindex documents,
or apply/destroy Terraform as part of read-only validation.

### 6f. Indexing recovery preflight and approval gate


Classic OpenSearch Serverless `VECTORSEARCH` collections reject caller-supplied
 document IDs. Cloud KB writes therefore use generated IDs plus a stable logical
chunk key in the document metadata. Local OpenSearch retains explicit-ID upserts.
Analytics rows with zero or partial chunks are marked incomplete and remain
retryable. Any operational re-drive must export the analytics table, perform
read-only AOSS mapping/count checks, and receive explicit approval before
reprocessing. No production re-drive is implicit in deployment.

Run recovery from an authorized VPC-connected environment. The recovery utility
is dry-run first and never deletes OpenSearch, manifest, S3, or analytics data.
Use the matching stage and a bounded selection:

```bash
uv run python scripts/redrive_indexing.py \\
  --stage dev --region us-east-1 --limit 20
```

Before any write, export a point-in-time backup of the stage analytics table and
save the export ARN and read-only AOSS results with the change record. The AOSS
preflight must confirm the Classic collection endpoint, the `rag-kb` mapping has
the expected vector dimension and exact `chunk_key` field, and counts are
recorded without requesting document `_source`:

```bash
aws dynamodb export-table-to-point-in-time \\
  --region us-east-1 \\
  --table-arn arn:aws:dynamodb:us-east-1:<account>:table/strands-rag-dev-analytics \\
  --s3-bucket <approved-backup-bucket> \\
  --s3-prefix recovery/dev/analytics
awscurl --service aoss --region us-east-1 \\
  "https://<classic-collection-id>.us-east-1.aoss.amazonaws.com/rag-kb/_mapping"
awscurl --service aoss --region us-east-1 \\
  "https://<classic-collection-id>.us-east-1.aoss.amazonaws.com/rag-kb/_count"
```

After the backup, preflight, and written approval for the named stage, run only
a bounded approved selection. The approval token binds the approval to the
stage-derived table and indexing Lambda:

```bash
uv run python scripts/redrive_indexing.py \\
  --stage dev --region us-east-1 --limit 20 \\
  --write --approve REDRIVE_INDEXING:dev
```

Write mode rejects `--table-name` and `--function-name` overrides. Those
overrides are available only for read-only dry runs, so the stage-bound approval
cannot scan one stage and invoke another stage's indexing Lambda.

The command asynchronously sends the selected original S3 records to the
stage's indexing Lambda. It does not delete or replace existing documents; the
chunk manifest and logical-key lookup prevent duplicate writes after an
ambiguous AOSS response. Do not run this command until the stage, backup,
preflight results, and selection have been approved.

### 6f.1 Legacy analytics reconciliation

Legacy rows are analytics records missing one or more of the current `status`,
`chunk_count`, and `chunk_total` fields. Reconciliation is a separate,
bounded, stage-bound path. It is dry-run by default, accepts only `dev`,
`staging`, or `prod`, and is restricted to `us-east-1`. The URI path must
exactly match the analytics `doc_key`, so the selected row and event identity
remain bound for the handler's idempotency lookup. It skips rows with missing
identity fields or empty, malformed, or otherwise unresolved `s3_uri`
references. It never guesses an object from `doc_key`, reads S3 content, or
prints document contents, keys, URIs, or etags.

Run this exact dry run from an authorized VPC-connected operator environment:

```bash
uv run python scripts/redrive_indexing.py --reconcile-legacy --stage dev --region us-east-1 --limit 20
```

Before any write, complete these documented-only preflight steps:

1. Export a point-in-time backup of the stage analytics table and record the
   export ARN or other backup reference with the change record.
2. Run the read-only AOSS `rag-kb/_mapping` and `rag-kb/_count` checks above
   without requesting document `_source`; record the results.
3. Review the aggregate dry-run selection and confirm the authorized VPC
   operator, stage, region, and target Lambda with the change approver.
4. Only after the backup reference and preflight evidence are recorded, pass
   `--analytics-backup-attested` as the operator's explicit backup attestation.

The exact approval-gated write command is:

```bash
uv run python scripts/redrive_indexing.py --reconcile-legacy --stage dev --region us-east-1 --limit 20 --analytics-backup-attested --write --approve RECONCILE_LEGACY_INDEXING:dev
```

Use equivalent substitutions only for `staging` or `prod`. Write mode derives
both the analytics table and indexing Lambda from the stage and rejects table,
function, and non-`us-east-1` region overrides. It requires the exact
`RECONCILE_LEGACY_INDEXING:<stage>` approval. It sends the original S3-shaped
record with an explicit reconciliation marker to the stage indexing Lambda. The
handler accepts legacy rows only for that marker, while its chunk manifest lease,
generated IDs, and logical `chunk_key` lookup provide duplicate prevention. It
never deletes analytics rows, manifest entries, or OpenSearch documents. These
commands are not a claim of production success; do not run any AWS command or
write command until separately approved.

The REST API Gateway integration has a 29-second maximum synchronous wait. The
chat Lambda's timeout is not a way to extend that limit. Session persistence is
bounded by explicit DynamoDB connect/read timeouts and total attempts, and the
handler skips a write near the Lambda deadline while returning the computed
answer. Persistence failures and skips emit only sanitized numeric stage timing
and error telemetry. Direct CloudWatch metric API publishing is kept off this
request path; EMF logs provide the metric backstop. Cloud logs record request
latency, cache-hit outcome, tier, and X-Ray stage boundaries without question
text, answers, retrieved text, tokens, or secrets. If measured RAG latency cannot
stay below 29 seconds, an asynchronous 202/polling contract is a separate design
decision and must not be introduced silently.

### 6f.2 Cloud timing gate and validation evidence

The timing repair is validated locally first; these commands do not invoke AWS
or claim production success:

```bash
uv run pytest tests/unit/test_agents/test_agentcore_observability.py tests/unit/test_agents/test_agentcore_history.py tests/unit/test_agents/test_agentcore_persistence.py tests/unit/test_tools/test_dynamodb_client.py tests/unit/test_tools/test_cloudwatch_answer_metrics.py
uv run pytest tests/unit
cd chatbots/react-chatbot && npm test -- --watchAll=false --runInBand && npm run build
uv run ruff check src scripts tests && uv run ruff format --check src scripts tests && uv run mypy src scripts
terraform -chdir=infrastructure/terraform fmt -check -recursive
terraform -chdir=infrastructure/terraform init -backend=false
terraform -chdir=infrastructure/terraform validate
```

After an approved deployment, use the request ID from the browser response to
inspect sanitized CloudWatch records and X-Ray traces. Compare normal traffic
p95/p99 for the end-to-end latency and the numeric stage fields against
29,000 ms. A single request, a local run, or an unverified log query is not
production performance evidence. Keep `POST /chat` synchronous until the
measured p95/p99 decision is recorded; if it remains over the limit, design and
approve a separate 202/status-polling migration.


Upload documents to the documents bucket under the `documents/` prefix — this
triggers the indexing Lambda (S3 ObjectCreated) which chunks, embeds via Bedrock,
and indexes into `rag-kb`:

```bash
aws s3 cp ./some-doc.pdf s3://<documents_bucket_id>/documents/
```

For an S3-free, one-time import from local text files, run
`scripts/ingest_serverless_opensearch.py` instead. It calls Bedrock Titan, applies
the production projection, and writes directly to OpenSearch Serverless; it does
not replace the Terraform-created bucket or the standard automatic-ingestion
path. See [VECTORIZATION.md](VECTORIZATION.md#21a-serverless-direct-script-scriptsingest_serverless_opensearchpy)
for its prerequisites and bypassed components.

### 6f. Build + deploy the React frontend
Build with the serverless env vars (so there are no localhost references and
Cognito auth is enabled), then sync to the `frontend/` prefix and invalidate
CloudFront:

```bash
cd chatbots/react-chatbot

REACT_APP_API_URL="https://<api_endpoint>" \
REACT_APP_USER_POOL_ID="<user_pool_id>" \
REACT_APP_USER_POOL_CLIENT_ID="<user_pool_client_id>" \
REACT_APP_COGNITO_DOMAIN="<cognito_domain>" \
REACT_APP_AWS_REGION="us-east-1" \
REACT_APP_AUTH_ENABLED="true" \
npm run build

aws s3 sync build/ s3://<documents_bucket_id>/frontend/ --delete
DIST_ID=$(aws cloudfront list-distributions --query "DistributionList.Items[?DomainName=='<cloudfront_domain>'].Id" --output text)
aws cloudfront create-invalidation --distribution-id "$DIST_ID" --paths '/*'
```

### 6g. Sign in
After the rebuilt frontend is published and CloudFront is invalidated, an
auth-enabled browser build redirects directly to Cognito managed login when it
has no valid session. It uses the authorization-code flow with PKCE and returns
to the exact CloudFront origin registered by Terraform; no separate Sign in
button is rendered. Sign-in uses invite-only users. Admins create or recover
users with the commands in [AUTHENTICATION.md](AUTHENTICATION.md), which also
separates user-credential errors from callback configuration errors.

---

## 7. Known deviations / gotchas (carried from the build)

1. **Terraform version floor**: `versions.tf` keeps `required_version >= 1.5.0`
   for compatibility. Use Terraform 1.17.2 for validation and deployment when
   available.
2. **AWS provider pin**: pinned `~> 5.95` to satisfy the networking module's
   `>= 5.79` floor. It remains on the 5.x line.
3. **Bedrock embedding dimension**: Titan returns 1536-dim; the OpenSearch index
   is 768-dim. A fixed projection reduces 1536→768. See [VECTORIZATION.md](VECTORIZATION.md)
   for the full pipeline and embedding-space constraints.
4. **WAF rate limit**: API Gateway stage throttling is the primary 100-rps
   enforcement; the WAF rate-based rule is defense-in-depth over a 60-second
   window (~6000 requests per IP/minute).
5. **Lambda packaging**: the finalized package is uploaded to a separate private,
   encrypted, versioned S3 artifact bucket. The content-addressed object key and
   matching hash update both functions without direct Lambda ZIP upload. Rebuild
   and regenerate the saved plan whenever source, dependencies, or the package
   hash changes.
6. **API Gateway type**: the regional REST API preserves the no-Lambda MOCK
   health response and API-stage WAF association. Explicit CORS preflights and
   the named `default` stage are part of the public contract.
7. **Partial failed deployments**: inspect remote state and the fresh saved plan
   before approval. The failed HTTP API graph may be replaced, while completed
   shared resources remain managed at their existing addresses.

---

## 8. Teardown

```bash
cd infrastructure/terraform
terraform destroy -var-file=environments/dev.tfvars
```

Empty the S3 documents bucket first if `destroy` complains about a non-empty
bucket. The bootstrap state bucket/lock table (step 3) are NOT managed by this
stack; delete them manually if you want them gone.

---

## 9. File map

```
infrastructure/terraform/
├── backend.tf          # S3 remote state + DynamoDB lock (bootstrap required)
├── versions.tf         # terraform + aws provider pins
├── variables.tf        # root inputs (stage, region, models, node types, ...)
├── main.tf             # composes the seven modules
├── outputs.tf          # api_endpoint, cloudfront_domain, user_pool_*, ...
├── environments/       # dev.tfvars, staging.tfvars, prod.tfvars
└── modules/
    ├── networking/     # VPC, subnets, VPC endpoints, security groups
    ├── data/           # DynamoDB tables, OpenSearch Serverless, ElastiCache Redis
    ├── compute/        # chat + indexing Lambdas, least-privilege IAM, secrets
    ├── api/            # REST API, Cognito, explicit CORS, WAF
    ├── frontend/       # S3 (documents + SPA), CloudFront
    └── observability/  # CloudWatch log groups, errors/total, guardrail-block, and scope-error alarms, X-Ray notes
```
