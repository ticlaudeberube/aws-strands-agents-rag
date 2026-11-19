# Serverless Deployment (Terraform)

The deployment guide for this stack is [docs/DEPLOYMENT.md](../../docs/DEPLOYMENT.md).
It covers the state bootstrap, the Lambda package, the per-stage `init`, the
post-deploy steps, and teardown. Approval-gated operator procedures are in
[docs/OPERATIONS.md](../../docs/OPERATIONS.md), and open work is in
[docs/ROADMAP.md](../../docs/ROADMAP.md).

This folder holds the code: `environments/` (per-stage values), `modules/` (seven
child modules), and the root `*.tf` files. The `build-lambda` CI job builds the
Lambda package with `infrastructure/lambda/build_lambda_package.sh`.

To check the configuration without AWS credentials:

```bash
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
```
