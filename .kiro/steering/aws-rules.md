---
inclusion: always
---
# AWS Project Rules

Rules for every AWS resource, IAM policy, and deployment change in this project. The Terraform layout and naming conventions are in `terraform.md`. Deployment steps are in `docs/DEPLOYMENT.md`.

## Region and Environments

- Deploy all regional resources to `us-east-1`. That is the default in `infrastructure/terraform/variables.tf` and the value in every `.tfvars` file. Confirmed for this account.
- Stages are `dev`, `staging`, and `prod` only. Put sizing differences in `environments/*.tfvars`, not in module code.
- Each stage has its own Terraform state. Pass the stage key at `init`: `-backend-config="key=serverless-deployment/<stage>/terraform.tfstate"`. Never apply a stage with another stage's key.

## Encryption and Data Protection

- S3 buckets: SSE on, public access blocked (`block_public_acls`, `restrict_public_buckets`), and versioning on.
- DynamoDB tables: point-in-time recovery on. Do not remove it to save cost.
- ElastiCache: TLS in transit and at-rest encryption on.
- OpenSearch Serverless: create the encryption security policy before the collection.
- Terraform state: S3 with encryption, DynamoDB locking, and the `.terraform.lock.hcl` file committed.

## IAM

- Name explicit actions in every policy. Do not use `*` in actions.
- Scope resource ARNs to the specific table, collection, bucket, or function.
- `Resource: "*"` is allowed only with a comment that explains why the API cannot be scoped. Current example: `elasticache:Connect` in `infrastructure/terraform/modules/compute/main.tf`.
- Service roles and policies come from Terraform. Do not create IAM resources by hand in the console.

## Access and Edge

- The HTTP API stage has a WAF web ACL associated (`modules/api/main.tf`). Keep it attached in every stage.
- API routes use the Cognito JWT authorizer. Do not add a public route without a documented reason and an entry in `docs/API_SERVER.md`.
- Serve the frontend through CloudFront with origin access control. Do not expose the S3 bucket URL.
- Data-store security groups accept ingress only from the Lambda security group (`modules/networking/main.tf`). Do not add a CIDR ingress rule to a data store.
- The Lambda security group allows outbound `0.0.0.0/0` so functions can reach AWS APIs. Do not widen inbound rules on it.

## Observability

- Lambda functions run with X-Ray tracing mode `Active`.
- Every CloudWatch log group sets `retention_in_days` from `log_retention_in_days`. Do not create a log group with no retention.
- Alarms belong in `modules/observability`. Add alarms for new Lambda functions and API routes that handle user traffic.

## AI Safety

- Apply the Bedrock guardrail (`aws_bedrock_guardrail`) to every model call that serves user input.
- Model IDs come from the `.tfvars` files. Do not hardcode a model ID in code or in a module.

## Secrets

- Store credentials in Secrets Manager. Reference them by ARN or name. Do not put secret values in `.tf`, `.tfvars`, or `.env` files committed to git.
- Keep `TFE_TOKEN` and AWS credentials in the environment only. Never write them to `mcp.json` or a steering file.

## Change Control

- Run `terraform fmt`, `terraform validate`, and `terraform plan -var-file=environments/<stage>.tfvars` before any apply.
- Get explicit user approval before any `terraform apply` or `terraform destroy`, and name the stage in the request.
- Do not delete or rename resources with stateful data (S3 buckets, DynamoDB tables, OpenSearch collections) without a backup plan.
