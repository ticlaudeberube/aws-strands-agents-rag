---
inclusion: fileMatch
fileMatchPattern: "infrastructure/terraform/**/*"
---
# Terraform Conventions

Infrastructure as Code for the AWS (cloud) deployment lives in `infrastructure/terraform/`. Terraform is the only IaC tool for this project. Do not add CDK, CloudFormation, or SAM resources for the same stack.

## Layout

- Root module: `main.tf`, `variables.tf`, `outputs.tf`, `versions.tf`, `backend.tf`.
- Child modules in `modules/`: `networking`, `data`, `guardrails`, `compute`, `api`, `frontend`, `observability`. The root `main.tf` wires all of them.
- Per-stage values in `environments/{dev,staging,prod}.tfvars`. `stage` must be one of `dev`, `staging`, `prod` (validated in `variables.tf`).
- `events/` holds sample event payloads for local invocation.
- `DEPLOYMENT.md` is the deployment runbook. Keep it current with changes that affect deploy steps. Canonical deployment doc: `docs/DEPLOYMENT.md`.

## Versions and State

- Terraform `>= 1.5.0` and AWS provider `~> 5.95` (pinned in `versions.tf`). Commit `.terraform.lock.hcl`.
- Remote state: S3 bucket `strands-rag-tfstate` with DynamoDB lock table `strands-rag-tflock`, encryption on (`backend.tf`). The bucket and lock table are a bootstrap step outside this configuration. The state key is per stage and is passed at `init` (see `docs/DEPLOYMENT.md` step 5).
- For local validation without AWS credentials, use `terraform init -backend=false`, then `terraform validate` and `terraform fmt -check`.

## Naming and Tags

- Resource name prefix: `strands-rag-${stage}` (`local.name_prefix` in `main.tf`).
- Default tags come from the provider `default_tags` block and `local.common_tags`: `Project = "strands-rag"`, `Environment = stage`, `ManagedBy = "terraform"`. Add extra tags through the `tags` variable. Do not hardcode tags on individual resources when the default tags cover them.

## Security

- Least-privilege IAM for every role and policy. Scope resource ARNs. Avoid `"Resource": "*"` unless the API requires it.
- Encrypt at rest (S3, DynamoDB, OpenSearch, and any other storage). Remote state is already encrypted.
- No credentials in `.tf` or `.tfvars` files. Pass secrets through environment variables or a secrets store.
- The Terraform MCP server reads `TFE_TOKEN` from the environment. Never write the token into `mcp.json`.

## Change Workflow

- Run `terraform fmt`, `terraform validate`, and `terraform plan -var-file=environments/<stage>.tfvars` before any apply.
- Do not run `terraform apply` or `terraform destroy` without explicit user approval for the stage.
