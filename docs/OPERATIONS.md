# AWS Operations Runbook (approval-gated)

These procedures change or read the deployed AWS stack. Each one needs a stage
approval, a read-only check first, and a change record. The commands below are
documented, not run. Deployment steps (build, plan, apply, and post-deploy
setup) are in [DEPLOYMENT.md](DEPLOYMENT.md). Open work is tracked in
[ROADMAP.md](ROADMAP.md).

Keep the approval gates intact. Do not run a write command as a substitute for a
preflight, and do not invoke a production function from a laptop.

## 0. AOSS diagnostic (opt-in)

The read-only AOSS diagnostic is opt-in. Keep `enable_aoss_diagnostics` false
unless a diagnostic deployment is approved. The function is VPC-attached, has no
API Gateway route, and reports sanitized index metadata only. It does not
bootstrap or mutate indexes. Index bootstrap happens automatically in the
serverless indexing Lambda before its first document write.

The following commands are documented only. They must not be run until the
package is built, the read-only plan is reviewed, and the `dev` stage has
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
DynamoDB tables, or any other stateful resource.

The invocation output uses `indexes.kb` and `indexes.cache`:

- `exists_http_status` should be 200 or 404.
- `mapping.vector_dimension` should match the configured embedding dimension.
- `document_count` is numeric metadata.
- `network.dns_reachable` and `network.tcp_reachable` report reachability from the
  diagnostic Lambda's VPC.
- `http_status` and `error_type` are sanitized failure metadata only.

The output never includes `_source`, questions, answers, vectors, tokens,
cookies, credentials, or secrets. Run this VPC-only index preflight before any
approved cache primer or redrive. The local `document_loaders/sync_responses_cache.py`
script uses a local OpenSearch path and cannot use this cloud AOSS endpoint.

## 6c. AOSS index preflight

Use the diagnostic Lambda from a VPC-connected path before priming the cache or
re-driving indexing. Its only accepted event is `{"action":"inspect"}`. It has
no bootstrap action and no API Gateway or public route. The serverless indexing
Lambda owns index creation and calls `ensure_indexes()` once per warm client
before its first document operation. Concurrent creators are rechecked, and
existing indexes are accepted without delete or mapping replacement.

A successful preflight confirms endpoint DNS and TCP reachability, index
existence, the vector field, type, and dimension mapping, and a numeric count.
It does not prove document content, answer correctness, or source correctness.
A 403, 400, or other HTTP failure is reported only as a status and exception
type. Do not paste or log any raw OpenSearch response.

## 6d. AOSS index repair plan and approval gate

The repair Lambda is a separate, dev-only, VPC-attached resource. Terraform
creates none of it by default. Setting `enable_aoss_index_repair=true` for
`staging` or `prod` fails Terraform validation through a stage precondition. The
repair function has no API Gateway route or permission and is not a replacement
for the read-only diagnostic. It can inspect both fixed indexes, then delete and
recreate only an empty invalid `rag-kb`. The existing idempotent client path may
create a missing `rag-cache`, but it never deletes that cache index.

Build the finalized package and create a read-only plan first. Run these
commands only as documentation until the plan is reviewed and the `dev` stage has
explicit approval:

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
analytics table. Record its export ARN and the read-only AOSS inspect result in
the change record. Obtain explicit approval for the destructive scope. The backup
is an attestation precondition, not a permission for the Lambda to read DynamoDB.
The repair role has no DynamoDB, Secrets Manager, Bedrock, Redis, or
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
backup reference with the recorded export ARN. Do not put credentials or secrets
in the payload:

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

This operation has a deliberately destructive scope. It rereads the mapping and
count immediately before it deletes only an empty invalid `rag-kb`. It then
delegates index creation to the existing idempotent client. It does not reindex
documents, prime the cloud cache, or change local data.

The local `document_loaders/sync_responses_cache.py` path uses the local
OpenSearch backend and is not a cloud AOSS path. The cloud
`scripts/prime_serverless_cache.py` utility is a separate operation with its own
dry-run and `PRIME_CACHE:dev` approval gate. Do not use either cache workflow as
a substitute for this repair preflight.

## 6e. Cloud cache priming preflight and approval gate

Cloud cache priming is separate from the local-only
`document_loaders/sync_responses_cache.py`. That loader uses Ollama/nomic
embeddings and plain HTTP OpenSearch, and it must not write to the cloud cache.
The cloud path uses Bedrock Titan (`amazon.titan-embed-text-v1`, 1536 dimensions),
the deterministic 1536-to-768 projection, and Classic AOSS ID-less writes. These
embedding spaces are incompatible even though both indexes are 768-dimensional.

Build the package before planning the optional Lambda. The package must include
the handler and its fixed source file:

```bash
infrastructure/lambda/build_lambda_package.sh
unzip -l infrastructure/lambda/dist/lambda.zip | grep -E 'src/cache_prime/cache_prime_handler.py|data/responses_with_sources.json'
```

The cache-prime Lambda is disabled by default. It is a separate VPC-attached,
dev-only function with a dedicated role, a retained log group, Active X-Ray, the
existing private subnets and security group, and no API Gateway route or
`aws_lambda_permission`. It has AOSS collection-metadata access to `rag-vectors`,
data access only to the `rag-cache` index, and Titan v1 `InvokeModel`. It has no
delete, DynamoDB, Secrets Manager, Redis, or user-traffic permissions.

The function uses the shared stage Lambda security group. That group has no
inbound rules. It keeps the existing all-outbound rule because the chat and
indexing Lambdas share it and need Redis as well as HTTPS endpoints. Cache-prime
traffic still uses HTTPS to the managed AOSS endpoint. Enabling staging, prod, or
a region other than `us-east-1` fails a Terraform precondition:

```bash
terraform -chdir=infrastructure/terraform plan \
  -var-file=environments/dev.tfvars \
  -var='enable_aoss_cache_prime=true' \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
```

Before an approved write, run the read-only diagnostic and record its sanitized
endpoint, mapping, and count result. Record the change approval and the preflight
attestation string `AOSS_PREFLIGHT:dev`. The Lambda's closed payload accepts only
the packaged selector `responses_with_sources`, a limit from 1 to 100, the exact
approval token `PRIME_CACHE:dev`, and the stage `dev`:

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
and limit, and they omit the approval fields:

```json
{"action":"inspect","stage":"dev","source":"responses_with_sources","limit":100}
{"action":"dry_run","stage":"dev","source":"responses_with_sources","limit":100}
```

The local utility is a no-network validator by default. Its approved write mode
delegates to the AWS control plane and never constructs a cloud AOSS client on
the laptop. It rejects source, endpoint, index, table, and function overrides in
delegation mode:

```bash
uv run python scripts/prime_serverless_cache.py \
  --write --invoke-lambda --stage dev --limit 100 \
  --preflight-attestation AOSS_PREFLIGHT:dev \
  --approve PRIME_CACHE:dev
```

The command invokes only `strands-rag-dev-aoss-cache-prime` in `us-east-1`. The
function validates the configured collection endpoint and cache mapping before it
writes. It bounds and deduplicates source rows, checks logical cache keys before
embedding, and never deletes or recreates an index. It omits explicit document
IDs and returns counts, status, and sanitized error types only. It does not
return or log questions, answers, sources, vectors, tokens, cookies, credentials,
or raw exception text.

## 6f. Indexing recovery preflight and approval gate

Classic OpenSearch Serverless `VECTORSEARCH` collections reject caller-supplied
document IDs. Cloud KB writes therefore use generated IDs plus a stable logical
chunk key in the document metadata. Local OpenSearch keeps explicit-ID upserts.
Analytics rows with zero or partial chunks are marked incomplete and stay
retryable. Any operational re-drive must export the analytics table, run read-only
AOSS mapping and count checks, and receive explicit approval before it reprocesses
anything. No production re-drive is implicit in deployment.

Run recovery from an authorized VPC-connected environment. The recovery utility
is dry-run first and never deletes OpenSearch, manifest, S3, or analytics data.
Use the matching stage and a bounded selection:

```bash
uv run python scripts/redrive_indexing.py \
  --stage dev --region us-east-1 --limit 20
```

Before any write, export a point-in-time backup of the stage analytics table, and
save the export ARN and the read-only AOSS results with the change record. The
AOSS preflight must confirm the Classic collection endpoint. The `rag-kb` mapping
must show the expected vector dimension and the exact `chunk_key` field. Record
counts without requesting document `_source`:

```bash
aws dynamodb export-table-to-point-in-time \
  --region us-east-1 \
  --table-arn arn:aws:dynamodb:us-east-1:<account>:table/strands-rag-dev-analytics \
  --s3-bucket <approved-backup-bucket> \
  --s3-prefix recovery/dev/analytics
awscurl --service aoss --region us-east-1 \
  "https://<classic-collection-id>.us-east-1.aoss.amazonaws.com/rag-kb/_mapping"
awscurl --service aoss --region us-east-1 \
  "https://<classic-collection-id>.us-east-1.aoss.amazonaws.com/rag-kb/_count"
```

After the backup, the preflight, and written approval for the named stage, run
only a bounded, approved selection. The approval token binds the approval to the
stage-derived table and indexing Lambda:

```bash
uv run python scripts/redrive_indexing.py \
  --stage dev --region us-east-1 --limit 20 \
  --write --approve REDRIVE_INDEXING:dev
```

Write mode rejects `--table-name` and `--function-name` overrides. Those
overrides are available only for read-only dry runs, so a stage-bound approval
cannot scan one stage and invoke another stage's indexing Lambda.

The command asynchronously sends the selected original S3 records to the stage's
indexing Lambda. It does not delete or replace existing documents. The chunk
manifest and logical-key lookup prevent duplicate writes after an ambiguous AOSS
response. Do not run this command until the stage, backup, preflight results, and
selection have been approved.

## 6f.1 Legacy analytics reconciliation

Legacy rows are analytics records that are missing one or more of the current
`status`, `chunk_count`, and `chunk_total` fields. Reconciliation is a separate,
bounded, stage-bound path. It is dry-run by default, accepts only `dev`,
`staging`, or `prod`, and is restricted to `us-east-1`. The URI path must exactly
match the analytics `doc_key`, so the selected row and event identity stay bound
for the handler's idempotency lookup.

The path skips rows with missing identity fields or with empty, malformed, or
otherwise unresolved `s3_uri` references. It never guesses an object from
`doc_key`, reads S3 content, or prints document contents, keys, URIs, or etags.

Run this exact dry run from an authorized VPC-connected operator environment:

```bash
uv run python scripts/redrive_indexing.py --reconcile-legacy --stage dev --region us-east-1 --limit 20
```

Before any write, complete these preflight steps:

1. Export a point-in-time backup of the stage analytics table. Record the export
   ARN or other backup reference with the change record.
2. Run the read-only AOSS `rag-kb/_mapping` and `rag-kb/_count` checks from
   section 6f without requesting document `_source`. Record the results.
3. Review the aggregate dry-run selection. Confirm the authorized VPC operator,
   stage, region, and target Lambda with the change approver.
4. Only after the backup reference and preflight evidence are recorded, pass
   `--analytics-backup-attested` as the operator's explicit backup attestation.

The approval-gated write command is:

```bash
uv run python scripts/redrive_indexing.py --reconcile-legacy --stage dev --region us-east-1 --limit 20 --analytics-backup-attested --write --approve RECONCILE_LEGACY_INDEXING:dev
```

Use equivalent substitutions only for `staging` or `prod`. Write mode derives both
the analytics table and the indexing Lambda from the stage. It rejects table,
function, and non-`us-east-1` region overrides. It requires the exact
`RECONCILE_LEGACY_INDEXING:<stage>` approval. It sends the original S3-shaped
record with an explicit reconciliation marker to the stage indexing Lambda. The
handler accepts legacy rows only for that marker. The chunk manifest lease,
generated IDs, and logical `chunk_key` lookup prevent duplicates. The command
never deletes analytics rows, manifest entries, or OpenSearch documents.

## 6f.2 Cloud timing gate and validation evidence

Validate the timing changes locally before any approved cloud run. These commands
do not invoke AWS:

```bash
uv run pytest tests/unit/test_agents/test_agentcore_observability.py tests/unit/test_agents/test_agentcore_history.py tests/unit/test_agents/test_agentcore_persistence.py tests/unit/test_tools/test_dynamodb_client.py tests/unit/test_tools/test_cloudwatch_answer_metrics.py
uv run pytest tests/unit
cd chatbots/react-chatbot && npm test -- --watchAll=false --runInBand && npm run build
uv run ruff check src scripts tests && uv run ruff format --check src scripts tests && uv run mypy src scripts
terraform -chdir=infrastructure/terraform fmt -check -recursive
terraform -chdir=infrastructure/terraform init -backend=false
terraform -chdir=infrastructure/terraform validate
```

The REST API Gateway integration waits at most 29 seconds synchronously. The chat
Lambda's timeout does not extend that limit. Session persistence uses explicit
DynamoDB connect and read timeouts and a bounded number of attempts. The handler
skips a write near the Lambda deadline and still returns the computed answer.
Persistence failures and skips emit only sanitized numeric stage timing and
error telemetry. Direct CloudWatch metric API publishing stays off this request
path, and EMF logs provide the metric backstop. Cloud logs record request
latency, cache-hit outcome, tier, and X-Ray stage boundaries, without question
text, answers, retrieved text, tokens, or secrets.

After an approved deployment, use the request ID from the browser response to
inspect sanitized CloudWatch records and X-Ray traces. Compare normal-traffic p95
and p99 end-to-end latency, and the numeric stage fields, against 29,000 ms. A
single request, a local run, or an unverified log query is not production
performance evidence.

Keep `POST /chat` synchronous until the measured p95 and p99 decision is recorded.
If latency stays above the limit, design and approve a separate 202 status-polling
migration.

## 8. Dev cache record cleanup

The repository has no cache-record move or edit operation, so the script treats a move as removal
of the two records named in the operator request. The valid `What is Milvus?` record is not a
target. Cloud cache mutation is manual, dev-only, and not run by the application.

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
