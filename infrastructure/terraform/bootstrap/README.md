# Terraform State Backend Bootstrap

This standalone root creates the one-time remote-state resources used by the
main Terraform stack:

- S3 bucket `strands-rag-tfstate`, with versioning, AES-256 server-side
  encryption, and public access blocked.
- DynamoDB table `strands-rag-tflock`, with a `LockID` string partition key,
  on-demand billing, and point-in-time recovery.

Run this configuration once per AWS account before initializing the main root.
It uses local Terraform state and intentionally has no `backend` block. Keep
that local state so repeated runs remain managed by Terraform. The default
names must match `infrastructure/terraform/backend.tf`.

`apply` creates AWS resources and requires explicit review and approval. Do not
run it until you are ready to create the state bucket and lock table.

```bash
terraform -chdir=infrastructure/terraform/bootstrap init
terraform -chdir=infrastructure/terraform/bootstrap plan
# Review the plan, then approve the AWS resource-creating operation.
terraform -chdir=infrastructure/terraform/bootstrap apply
```

Override `aws_region`, `state_bucket_name`, or `lock_table_name` with `-var`
only when the corresponding main-stack backend configuration is updated too.
The project default is `us-east-1`.

After the bootstrap apply, initialize the main stack with a stage-specific
state key, for example:

```bash
terraform -chdir=infrastructure/terraform init \
  -backend-config="key=serverless-deployment/dev/terraform.tfstate"
```
