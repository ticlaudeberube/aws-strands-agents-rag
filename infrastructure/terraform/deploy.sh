#!/bin/bash
# Automated deployment script for strands-rag infrastructure
# Usage: ./deploy.sh <stage> (dev, staging, or prod)

set -e

STAGE="${1:-dev}"
TERRAFORM_DIR="$(cd "$(dirname "$0")" && pwd)"

# Validate stage
if [[ ! "$STAGE" =~ ^(dev|staging|prod)$ ]]; then
    echo "Error: Stage must be dev, staging, or prod"
    exit 1
fi

echo "=== Deploying strands-rag to $STAGE ==="

# Step 1: Bootstrap state backend (only if needed)
echo "=== Step 1: Bootstrap state backend ==="
cd "$TERRAFORM_DIR/bootstrap"
terraform init -backend=false 2>/dev/null || true
terraform plan -out=tfplan
echo "Ready to create state bucket and DynamoDB table. Approve to continue."
read -p "Apply bootstrap? (yes/no): " CONFIRM
if [[ "$CONFIRM" != "yes" ]]; then
    echo "Aborted."
    exit 1
fi
terraform apply tfplan

# Step 2: Package Lambda
echo "=== Step 2: Package Lambda ==="
cd "$TERRAFORM_DIR/../lambda"
./build_lambda_package.sh

# Step 3: Initialize Terraform with remote state
echo "=== Step 3: Initialize Terraform ==="
cd "$TERRAFORM_DIR"
terraform init -backend-config="key=serverless-deployment/$STAGE/terraform.tfstate"

# Step 4: Plan
echo "=== Step 4: Plan ==="
terraform plan -var-file="environments/$STAGE.tfvars" -out="$STAGE.tfplan"

# Step 5: Apply
echo "=== Step 5: Apply ==="
echo "Ready to deploy. Approve to continue."
read -p "Apply $STAGE? (yes/no): " CONFIRM
if [[ "$CONFIRM" != "yes" ]]; then
    echo "Aborted."
    exit 1
fi
terraform apply "$STAGE.tfplan"

echo "=== Deployment complete ==="
