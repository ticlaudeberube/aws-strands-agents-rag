# Serverless Deployment Guide (AWS, Terraform)

Status: **infrastructure code complete, validated, and planned for `dev`; NOT yet applied.**

This guide is the pick-up point for deploying the AWS (cloud) mode of the
Strands Agents RAG application. The Terraform passes `terraform validate` and
`terraform fmt`. The remote-state backend (S3 bucket `strands-rag-tfstate` and
DynamoDB lock table `strands-rag-tflock`, us-east-1) exists. `terraform plan`
for `dev` adds the full stack and changes or destroys nothing. Nothing has been
applied, so no stack resources exist yet. Next steps: apply, then add users as
described in [AUTHENTICATION.md](AUTHENTICATION.md#adding-users).

Read this top-to-bottom before your first deploy. The ordering matters.

---

## 0. TL;DR — what's done, what's left

Done:
- Application code for both modes (local Ollama/OpenSearch/FastAPI + serverless
  Bedrock/OpenSearch/Lambda), selected by `DEPLOYMENT_MODE`.
- Full Terraform stack under `infrastructure/terraform/` (seven modules:
  networking, data, guardrails, compute, api, frontend, observability).
- `terraform validate` + `terraform fmt -check` pass for the whole root module.

Left to do before the app runs in AWS (all covered below):
1. Configure AWS credentials.
2. **Bootstrap the Terraform state backend** (S3 bucket + DynamoDB lock table).
   *This is the "backend bucket doesn't exist yet" item.*
3. Build + package the Lambda deployment artifact(s).
4. `terraform init` (real backend) → `plan` → `apply` per environment.
5. Build the React app with serverless env vars and sync it to S3 + invalidate
   CloudFront.
6. Create the OpenSearch indexes (done by the app at runtime) and load the KB.
7. Enable Bedrock model access in the AWS account/region.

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

- **Terraform** >= 1.5 (CI/prod should use >= 1.6; see the note in
  `infrastructure/terraform/versions.tf`). Local env here is 1.5.7.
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

Create the state bucket and lock table BEFORE the first `terraform init`.
Easiest path is the AWS CLI:

```bash
AWS_REGION=us-east-1
STATE_BUCKET=strands-rag-tfstate
LOCK_TABLE=strands-rag-tflock

# 1. State bucket (versioned + encrypted)
aws s3api create-bucket \
  --bucket "$STATE_BUCKET" \
  --region "$AWS_REGION"
  # NOTE: for regions other than us-east-1 add:
  #   --create-bucket-configuration LocationConstraint="$AWS_REGION"

aws s3api put-bucket-versioning \
  --bucket "$STATE_BUCKET" \
  --versioning-configuration Status=Enabled

aws s3api put-bucket-encryption \
  --bucket "$STATE_BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'

aws s3api put-public-access-block \
  --bucket "$STATE_BUCKET" \
  --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

# 2. DynamoDB lock table (must have a String partition key named LockID)
aws dynamodb create-table \
  --table-name "$LOCK_TABLE" \
  --attribute-definitions AttributeName=LockID,AttributeType=S \
  --key-schema AttributeName=LockID,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --region "$AWS_REGION"
```

If you prefer this as code, create a tiny separate `infrastructure/terraform/bootstrap/`
config (local state, no backend block) that defines just these two resources,
and `apply` it once. Keep it separate from the main stack so the main stack can
safely use the backend it creates.

The names above MUST match `backend.tf`. If you change them, change both.

---

## 4. Package the Lambda deployment artifact

The `compute` module validates against a placeholder zip. A real deploy needs the
package from the build script:

```bash
infrastructure/lambda/build_lambda_package.sh
# Writes infrastructure/lambda/dist/lambda.zip and lambda.zip.sha256
```

The script bundles `src/` and the serverless runtime dependencies listed in
`infrastructure/lambda/requirements-lambda.txt`. It pulls `manylinux2014_aarch64`
wheels because the functions run on arm64 (Graviton2). Local-mode-only libraries
(ollama, fastapi, uvicorn) are excluded. The package includes
`strands-agents[otel]` and `aws-opentelemetry-distro` for tracing.

Both Lambda functions (chat `agentcore_handler.lambda_handler` and indexing
`indexing_handler.lambda_handler`) ship from the same package. The `build-lambda`
job in `.github/workflows/ci.yml` runs the same script and uploads the
`lambda-package` artifact.

---

## 5. Deploy the infrastructure

Each stage keeps its own state object. Pass the stage's key at `init`:

```bash
REPO=$(git rev-parse --show-toplevel)
cd "$REPO/infrastructure/terraform"
PKG_ARGS=(
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip"
  -var "lambda_source_code_hash=$(cat $REPO/infrastructure/lambda/dist/lambda.zip.sha256)"
)
# First real init. Connects to the S3 backend created in step 3.
terraform init -backend-config="key=serverless-deployment/dev/terraform.tfstate"
# Review the plan for your environment.
terraform plan -var-file=environments/dev.tfvars "${PKG_ARGS[@]}"
# Apply.
terraform apply -var-file=environments/dev.tfvars "${PKG_ARGS[@]}"
```

For `staging` or `prod`, use the matching `environments/*.tfvars` file and the
matching key (`serverless-deployment/staging/...` or `serverless-deployment/prod/...`).
When you switch stages in the same checkout, add `-reconfigure` to `init`.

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

### 6c. Load the knowledge base
Upload documents to the documents bucket under the `documents/` prefix — this
triggers the indexing Lambda (S3 ObjectCreated) which chunks, embeds via Bedrock,
and indexes into `rag-kb`:

```bash
aws s3 cp ./some-doc.pdf s3://<documents_bucket_id>/documents/
```

### 6d. Build + deploy the React frontend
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

### 6e. Sign in
Sign-in uses Cognito managed login with invite-only sign-up. Admins create users
with `aws cognito-idp admin-create-user`. The full flow, user management and
troubleshooting are in [AUTHENTICATION.md](AUTHENTICATION.md).

---

## 7. Known deviations / gotchas (carried from the build)

1. **Terraform version floor**: `versions.tf` sets `required_version >= 1.5.0`
   (design asked for >= 1.6.0) because the build environment had 1.5.7. Bump to
   `>= 1.6.0` for CI/prod.
2. **AWS provider pin**: pinned `~> 5.95` (design mentioned `~> 5.60`) to satisfy
   the registry VPC module's `>= 5.79` floor. Still the 5.x line.
3. **Bedrock embedding dimension**: Titan returns 1536-dim; the OpenSearch index
   is 768-dim. A fixed projection (built-in, or a matrix from
   `BEDROCK_PCA_MATRIX_URI`) reduces 1536→768. The built-in projection is a
   random orthogonal matrix, not PCA. See [VECTORIZATION.md](VECTORIZATION.md)
   for the full pipeline and the embedding-space constraints. If you change
   embedding models, revisit this.
4. **WAF rate limit**: Req 6.4 says "100 rps". API Gateway stage throttling is
   the primary 100-rps enforcement; the WAF rate-based rule is defense-in-depth
   over a 60s window (~6000 req/IP/min). Tune to taste.
5. **Lambda packaging**: placeholder zip is used for validation. A real artifact
   (step 4) is required before apply actually runs working functions.
6. **No `terraform apply` has ever run** — the very first apply will create ~all
   resources and may take a while (CloudFront + OpenSearch Serverless + Redis are
   the slow ones).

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
    ├── api/            # HTTP API Gateway, Cognito, WAF
    ├── frontend/       # S3 (docs + SPA), CloudFront
    └── observability/  # CloudWatch log groups, errors/total, guardrail-block, and scope-error alarms, X-Ray notes
```
