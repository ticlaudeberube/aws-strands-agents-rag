# Serverless Deployment Guide (AWS, Terraform)

Status: **deployed to `us-east-1` using Terraform automation.** Live at https://d2coghxlhdlkyr.cloudfront.net/.

This guide covers the AWS (cloud) mode of the Strands Agents RAG application:
state setup, the Lambda package, the Terraform plan and apply, and post-deploy
setup. Every apply needs explicit approval for the named stage. Inspect the
remote state and create a fresh saved plan before any apply, and do not reuse an
old plan.

Related documents:

- [AWS_STAGES_AND_APPROVALS.md](AWS_STAGES_AND_APPROVALS.md): stages, state keys,
  apply rules, and the approval token for each gated operation.
- [OPERATIONS.md](OPERATIONS.md): the gated operator procedures.
- [ROADMAP.md](ROADMAP.md): open work, including the remaining post-deploy setup.

The deployed resources are described in [ARCHITECTURE.md](ARCHITECTURE.md).
Background and evidence for the earlier gaps are in
[AWS_DEPLOYMENT_GAPS.md](AWS_DEPLOYMENT_GAPS.md).

---

## 1. Remote state

Terraform keeps state in the S3 bucket `strands-rag-tfstate` and locks it with the DynamoDB table
`strands-rag-tflock`. Both are set in `infrastructure/terraform/backend.tf`. Terraform cannot
create its own state bucket, so section 3 creates them first. Local validation uses
`terraform init -backend=false`. Plan and apply need the real backend.

---

## 2. Prerequisites

- **Terraform 1.17.2** is the validation and deployment target. The configuration
  keeps a `>= 1.5.0` floor for older environments.
- **AWS CLI** with credentials that can create VPC, Lambda, API Gateway, Cognito,
  DynamoDB, OpenSearch Serverless, ElastiCache, S3, CloudFront, WAF, IAM, Secrets
  Manager, and CloudWatch resources.
- **Node.js and npm** to build the React frontend.
- **Python 3.12** and the project dependencies to package the Lambdas.
- **Amazon Bedrock model access** in the target region for
  `amazon.nova-lite-v1:0` (default) and `amazon.titan-embed-text-v1`. Access is
  per account and per region, and it is easy to miss. Request it in the Bedrock
  console first.

The backend is written for `us-east-1`. To change the region, update `backend.tf`
and the `aws_region` variable.

---

## 3. Bootstrap the Terraform state backend

Run the standalone bootstrap root once per AWS account, before the first
`terraform init` of the main stack. It keeps local state, has no backend block,
and defines only the S3 state bucket and the DynamoDB lock table. Its `apply`
creates AWS resources, so review the plan and get approval first.

The default names match `infrastructure/terraform/backend.tf`:

```bash
terraform -chdir=infrastructure/terraform/bootstrap init
terraform -chdir=infrastructure/terraform/bootstrap plan -out=tfplan
# After reviewing tfplan and approving the AWS resource creation:
terraform -chdir=infrastructure/terraform/bootstrap apply tfplan
```

The bootstrap resources have S3 versioning, AES-256 server-side encryption,
public-access blocking, and DynamoDB point-in-time recovery. Keep the bootstrap
directory's local state so repeated runs stay managed by Terraform. If you change
a name or region, update `backend.tf` to match. See the bootstrap
[README](../infrastructure/terraform/bootstrap/README.md) for its inputs.

---

## 4. Package the Lambda deployment artifact

Terraform uploads the package to a separate private, AES-256 encrypted, versioned
artifact bucket. The object key includes the hexadecimal SHA-256 digest
(`filesha256`). The base64 SHA-256 digest in `lambda.zip.sha256` is passed
separately as `lambda_source_code_hash`. Together they give a changed package a
new object and update both Lambdas, without the 50 MB direct-upload path.

Build and verify the artifact before planning:

```bash
infrastructure/lambda/build_lambda_package.sh
stat -f '%z bytes' infrastructure/lambda/dist/lambda.zip
openssl dgst -sha256 -binary infrastructure/lambda/dist/lambda.zip | openssl base64
cat infrastructure/lambda/dist/lambda.zip.sha256
```

The script bundles `src/` and the serverless runtime dependencies listed in
`infrastructure/lambda/requirements-lambda.txt`. It pulls `manylinux2014_aarch64`
wheels because the functions run on arm64 (Graviton2). Local-mode libraries
(ollama, fastapi, uvicorn) are excluded. Both Lambda functions share the package.

### Lambda tracing

Both Lambdas run with X-Ray tracing mode `Active`. The `enable_otel` setting
controls the chat Lambda's `AWS_LAMBDA_EXEC_WRAPPER`. Set it to `true` only when a
compatible ADOT Lambda layer is attached and provides `/opt/otel-instrument`.
Putting `aws-opentelemetry-distro` in the ZIP does not create that path.

The `dev` stage sets `enable_otel = false`, because its functions have no
compatible ADOT layer. The compute module has no layer ARN variable and no
`layers` attachment. Staging and prod default to `true`, and this stack has no
supported layer deployment path for them. Treat those stages as blocked until the
module adds that wiring, or an external attachment process is approved. Do not
invent a layer ARN, and do not apply those stages with the wrapper enabled.

---

## 5. Deploy the infrastructure

Each stage keeps its own state object. Initialize the matching backend key, then
inspect the existing remote state before planning. A failed apply can leave
resources in state, so do not assume a stage is empty.

```bash
REPO=$(git rev-parse --show-toplevel)
cd "$REPO/infrastructure/terraform"
terraform init -reconfigure -backend-config="key=serverless-deployment/dev/terraform.tfstate"
terraform state list
terraform state show 'module.api.aws_api_gateway_rest_api.this'
terraform state show 'module.api.aws_wafv2_web_acl.this'
```

Finalize the ZIP and its hash before you create the saved plan. The path and hash
must stay the same from plan review through apply. Use the matching stage key for
`staging` or `prod`:

```bash
terraform plan -out=tfplan -var-file=environments/dev.tfvars \
  -var "lambda_package_path=$REPO/infrastructure/lambda/dist/lambda.zip" \
  -var "lambda_source_code_hash=$(cat "$REPO/infrastructure/lambda/dist/lambda.zip.sha256")"
terraform show -no-color tfplan
terraform show -json tfplan > /tmp/tfplan.json
```

Review the plan for the REST API resources, the named `default` stage, the REST
WAF association, the separate artifact bucket and object, and both Lambdas using
the S3 object and version. Do not reuse a plan created before the final Terraform
edits or the package build. After review and explicit approval for the stage,
apply exactly the reviewed saved plan:

```bash
terraform apply tfplan
```

Never apply automatically. Do not apply a plan that changed after review.

### OpenSearch Serverless network access

The collection is currently reachable from the public network. Read
[AWS_STAGES_AND_APPROVALS.md](AWS_STAGES_AND_APPROVALS.md#opensearch-serverless-network-access)
before you change the collection policy.

### Useful outputs

- `api_endpoint`: API Gateway base URL (`POST /chat`, `GET /health`)
- `cloudfront_domain`: the SPA URL
- `user_pool_id`, `user_pool_client_id`: Cognito, for the React build
- `cognito_domain`: Cognito managed-login domain, for the React build
- `documents_bucket_id`: S3 bucket for KB documents and frontend assets
- `opensearch_collection_endpoint`: for app configuration and index creation

### Before the first production deployment

Run the `aws-well-architected-review` skill once against this stack before the
first `prod` apply. It checks the Terraform and application code against the AWS
Well-Architected Framework. One pre-production pass is enough unless the
architecture changes materially.

---

## 6. Post-deploy setup

### 6.1 Secrets

Terraform creates the Secrets Manager secrets empty, and secret values stay out
of Terraform state. The Tavily key is read from `<name_prefix>/tavily-api-key`.
For `dev`, the name is `strands-rag-dev/tavily-api-key`. Store the raw Tavily key
or a supported JSON value:

```bash
aws secretsmanager put-secret-value \
  --secret-id strands-rag-dev/tavily-api-key \
  --secret-string 'YOUR_TAVILY_KEY'
```

Do not populate `strands-rag-dev/redis-credentials`. The deployed Redis cluster
has Redis AUTH disabled, and the Lambda Redis client does not read that secret.

### 6.2 OpenSearch indexes

The application creates the two indexes at runtime through
`OpenSearchClient.ensure_indexes()`. Terraform does not create them, because
OpenSearch Serverless does not support index mappings in Terraform. Both indexes
use 768-dimensional cosine vectors with HNSW (`m=30`, `ef_construction=200`).
The indexing Lambda creates the indexes on first use.

The OpenSearch Serverless data-access policy must map the Lambda execution role.
Without that mapping, retrieval and indexing return 403.

### 6.3 Load documents

Upload documents under the `documents/` prefix. The upload triggers the indexing
Lambda (S3 `ObjectCreated`), which chunks the text, embeds it with Bedrock, and
indexes it into `rag-kb`:

```bash
aws s3 cp ./some-doc.pdf s3://<documents_bucket_id>/documents/
```

The indexing path fills only `rag-kb`. The `rag-cache` index is primed through a
separate, approval-gated operation in [OPERATIONS.md](OPERATIONS.md#6e-cloud-cache-priming-preflight-and-approval-gate).

For a one-time, S3-free import from local text files, use
`scripts/ingest_serverless_opensearch.py`. It calls Bedrock Titan, applies the
production projection, and writes directly to OpenSearch Serverless. It does not
replace the Terraform-created bucket or the standard automatic-ingestion path. See
[VECTORIZATION.md](VECTORIZATION.md#21a-serverless-direct-script-scriptsingest_serverless_opensearchpy)
for its prerequisites.

### 6.4 Build and publish the React frontend

Build with the serverless environment variables, so the bundle has no localhost
references and Cognito auth is enabled. Then sync to the `frontend/` prefix and
invalidate CloudFront:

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

### 6.5 Sign in

After the rebuilt frontend is published and CloudFront is invalidated, an
auth-enabled browser build redirects to Cognito managed login when it has no valid
session. It uses the authorization-code flow with PKCE and returns to the CloudFront
origin that Terraform registers. Users are invite-only. Create or recover users
with the commands in [AUTHENTICATION.md](AUTHENTICATION.md).

---

## 7. Teardown

Teardown requires explicit approval for the stage, and it destroys stateful
resources (S3, DynamoDB, OpenSearch Serverless). Back up the data first. Empty the
S3 documents bucket if `destroy` reports that it is not empty:

```bash
cd infrastructure/terraform
terraform destroy -var-file=environments/dev.tfvars
```

The bootstrap state bucket and lock table (section 3) are not managed by this
stack. Delete them manually if you want them removed.

---
