# AWS stages and approvals (reference)

This reference lists the deployment stages, the rules for changing them, and every
operation that needs an approval token. For the deploy steps, see
[DEPLOYMENT.md](DEPLOYMENT.md). For the procedures, see [OPERATIONS.md](OPERATIONS.md).

## Stages

Stages are `dev`, `staging`, and `prod`. Each stage has its own variables file and its own
Terraform state object.

| Stage | Variables | State key | Notes |
|---|---|---|---|
| `dev` | `environments/dev.tfvars` | `serverless-deployment/dev/terraform.tfstate` | Opt-in dev tools (AOSS diagnostic, index repair, cache priming) are available here. `enable_otel = false`. |
| `staging` | `environments/staging.tfvars` | `serverless-deployment/staging/terraform.tfstate` | Enabling the index repair or cache priming fails Terraform validation. |
| `prod` | `environments/prod.tfvars` | `serverless-deployment/prod/terraform.tfstate` | Same dev-tool restrictions as staging. Overrides the model to `amazon.nova-pro-v1:0`. |

Stage-specific sizing goes in the variables files, not in module code.

### State key per stage

The S3 backend has no state key. Each stage passes its own key at `init`:

```bash
terraform init -reconfigure -backend-config="key=serverless-deployment/<stage>/terraform.tfstate"
```

The bucket and lock table are shared by all stages. Add `-reconfigure` when you switch stages in
the same checkout. Stage keys were chosen over Terraform workspaces so that the stage appears in
every command. Never apply a stage with another stage's key.

## Rules for changes

- Run `terraform fmt`, `terraform validate`, and `terraform plan` with the stage's variables file
  before any apply.
- Get explicit approval for each `terraform apply` and `terraform destroy`, and name the stage in
  the request.
- Apply only a saved plan that was reviewed after the last Terraform or package change. Never
  apply a plan that changed after review.
- Do not delete or rename a stateful resource (S3 bucket, DynamoDB table, OpenSearch collection)
  without a backup plan.
- Destroy removes stateful resources. Back up the data first.

## Approval-gated operations

Each operation below runs only after its named approval. Read-only checks come first.

| Operation | Stage limits | Approval or attestation | Procedure |
|---|---|---|---|
| AOSS diagnostic | `dev`, opt-in with `enable_aoss_diagnostics` | Stage approval for apply and invocation | [OPERATIONS.md](OPERATIONS.md#0-aoss-diagnostic-opt-in) |
| AOSS index preflight | VPC-connected operator path, read-only | None (read-only) | [OPERATIONS.md](OPERATIONS.md#6c-aoss-index-preflight) |
| AOSS index repair | `dev` only; other stages fail validation | `REBUILD_AOSS_INDEXES:dev` and an approved backup reference | [OPERATIONS.md](OPERATIONS.md#6d-aoss-index-repair-plan-and-approval-gate) |
| Cloud cache priming | `dev` only; `us-east-1` only | `PRIME_CACHE:dev` and attestation `AOSS_PREFLIGHT:dev` | [OPERATIONS.md](OPERATIONS.md#6e-cloud-cache-priming-preflight-and-approval-gate) |
| Indexing recovery | Stage-bound; `us-east-1` only | `REDRIVE_INDEXING:<stage>` and a backup export | [OPERATIONS.md](OPERATIONS.md#6f-indexing-recovery-preflight-and-approval-gate) |
| Legacy analytics reconciliation | `dev`, `staging`, or `prod`; `us-east-1` only | `RECONCILE_LEGACY_INDEXING:<stage>` and `--analytics-backup-attested` | [OPERATIONS.md](OPERATIONS.md#6f1-legacy-analytics-reconciliation) |
| Latency gate | After an approved deployment | Measured p95 and p99 evidence | [OPERATIONS.md](OPERATIONS.md#6f2-cloud-timing-gate-and-validation-evidence) |
| Dev cache record cleanup | `dev` only | `--delete --confirm-delete` | [OPERATIONS.md](OPERATIONS.md#8-dev-cache-record-cleanup) |

## OpenSearch Serverless network access

The data module sets the collection network policy to `AllowFromPublic = true` and adds
`SourceVPCEs` from the `aoss_source_vpce_id` variable. The managed collection endpoint resource in
the networking module is not wired into that policy. The collection is therefore reachable from the
public network, and no private path is enforced. ROADMAP item 43 tracks the fix.

Before any change to this policy, initialize the stage's remote-state key and create a fresh
read-only plan. Review the policy, the collection, the Lambda functions, Redis, and the DynamoDB
resources. Do not apply a plan that expects private access until the Terraform wiring passes the
managed endpoint and sets `AllowFromPublic = false`.

## Configuration notes

- **Terraform version:** `versions.tf` requires `>= 1.5.0`. Use Terraform 1.17.2
  for validation and deployment.
- **AWS provider:** pinned to `~> 5.95`, which satisfies the networking module's
  `>= 5.79` floor.
- **Embedding dimension:** Titan returns 1536 dimensions, and the OpenSearch
  indexes are 768-dimensional. A fixed projection reduces 1536 to 768. Documents
  and queries must use the same projection. See
  [VECTORIZATION.md](VECTORIZATION.md).
- **Throttling:** API Gateway stage throttling is the primary limit at 100
  requests per second (`throttling_rate_limit`). The WAF rate-based rule is a
  second layer. It blocks an IP that sends more than 6000 requests in a 60-second window.
- **Lambda packaging:** the package is uploaded to the separate artifact bucket.
  Rebuild the package and regenerate the saved plan whenever the source, the
  dependencies, or the package hash changes.
- **API type:** the regional REST API serves the no-Lambda `GET /health` MOCK
  response and carries the API-stage WAF association. The explicit CORS
  preflights and the named `default` stage are part of the public contract.

## File map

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
