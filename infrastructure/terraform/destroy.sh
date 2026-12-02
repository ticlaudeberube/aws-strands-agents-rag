#!/bin/bash
# Automated destroy script for strands-rag infrastructure
# Properly destroys resources in reverse dependency order to avoid orphaned VPC entities
# Usage: ./destroy.sh <stage>

set -e

STAGE="${1:-dev}"
TERRAFORM_DIR="$(cd "$(dirname "$0")" && pwd)"
TFSTATE_BUCKET="strands-rag-tfstate"

# Validate stage
if [[ ! "$STAGE" =~ ^(dev|staging|prod)$ ]]; then
    echo "Error: Stage must be dev, staging, or prod"
    exit 1
fi

echo "=== Destroying strands-rag $STAGE ==="

# Step 1: Destroy main infrastructure
echo "=== Step 1: Terraform destroy ==="
cd "$TERRAFORM_DIR"

# Check if remote state exists
if aws s3api head-bucket --bucket "$TFSTATE_BUCKET" 2>/dev/null; then
    terraform init -backend-config="key=serverless-deployment/$STAGE/terraform.tfstate" \
                   -backend-config="bucket=$TFSTATE_BUCKET" \
                   -backend-config="region=us-east-1" \
                   -backend-config="dynamodb_table=strands-rag-tflock" 2>/dev/null || true

    echo "Ready to destroy $STAGE. Approve to continue."
    read -p "Destroy $STAGE resources? (yes/no): " CONFIRM
    if [[ "$CONFIRM" != "yes" ]]; then
        echo "Aborted."
        exit 1
    fi

    terraform destroy -var-file="environments/$STAGE.tfvars" -auto-approve || true
else
    echo "State bucket not found, skipping Terraform destroy"
fi

# Step 2: Clean up S3 buckets (if any remaining)
echo "=== Step 2: Clean up S3 buckets ==="
for bucket in "strands-rag-$STAGE-documents" "strands-rag-$STAGE-lambda-artifacts" "$TFSTATE_BUCKET"; do
    if aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
        echo "Deleting bucket: $bucket"
        aws s3 rm "s3://$bucket" --recursive 2>/dev/null || true
        # Handle object versions
        aws s3api delete-objects --bucket "$bucket" --delete "$(aws s3api list-object-versions --bucket "$bucket" --query '{Objects: Versions[].{Key:Key,VersionId:VersionId}}' --output json 2>/dev/null)" 2>/dev/null || true
        aws s3api delete-bucket --bucket "$bucket" 2>/dev/null || true
        echo "Deleted bucket: $bucket"
    fi
done

# Step 3: Clean up DynamoDB tables
echo "=== Step 3: Clean up DynamoDB tables ==="
for table in "strands-rag-$STAGE-sessions" "strands-rag-$STAGE-chunk-manifest" "strands-rag-$STAGE-analytics" "strands-rag-$STAGE-threads" "strands-rag-tflock"; do
    if aws dynamodb describe-table --table-name "$table" 2>/dev/null; then
        echo "Deleting table: $table"
        aws dynamodb delete-table --table-name "$table" 2>/dev/null || true
        echo "Deleted table: $table"
    fi
done

# Step 4: Clean up OpenSearch Serverless collections
echo "=== Step 4: Clean up OpenSearch Serverless ==="
for collection in $(aws opensearchserverless list-collections --query 'collectionSummaries[].name' --output text 2>/dev/null); do
    if [[ "$collection" == *"$STAGE"* ]] || [[ "$collection" == "rag-vectors" ]]; then
        echo "Deleting collection: $collection"
        aws opensearchserverless delete-collection --collection-name "$collection" 2>/dev/null || true
        echo "Deleted collection: $collection"
    fi
done

# Step 5: Clean up VPC and networking (manually created orphans)
echo "=== Step 5: Clean up VPC resources ==="

# Find and delete VPCs with our prefix
for vpc_id in $(aws ec2 describe-vpcs --filters "Name=tag:ManagedBy,Values=terraform" --query 'Vpcs[].VpcId' --output text 2>/dev/null); do
    echo "Found VPC: $vpc_id"

    # Delete security groups (except default)
    for sg in $(aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$vpc_id" "Name=group-name,Values=!default" --query 'SecurityGroups[].GroupId' --output text 2>/dev/null); do
        echo "  Deleting security group: $sg"
        aws ec2 delete-security-group --group-id "$sg" 2>/dev/null || true
    done

    # Delete subnets
    for subnet in $(aws ec2 describe-subnets --filters "Name=vpc-id,Values=$vpc_id" --query 'Subnets[].SubnetId' --output text 2>/dev/null); do
        echo "  Deleting subnet: $subnet"
        aws ec2 delete-subnet --subnet-id "$subnet" 2>/dev/null || true
    done

    # Delete internet gateway (if attached)
    for igw in $(aws ec2 describe-internet-gateways --filters "Name=attachment.vpc-id,Values=$vpc_id" --query 'InternetGateways[].InternetGatewayId' --output text 2>/dev/null); do
        aws ec2 detach-internet-gateway --internet-gateway-id "$igw" --vpc-id "$vpc_id" 2>/dev/null || true
        aws ec2 delete-internet-gateway --internet-gateway-id "$igw" 2>/dev/null || true
    done

    # Delete VPC
    echo "  Deleting VPC: $vpc_id"
    aws ec2 delete-vpc --vpc-id "$vpc_id" 2>/dev/null || true
done

# Also check for any remaining VPCs with strands-rag tag
for vpc_id in $(aws ec2 describe-vpcs --query 'Vpcs[?contains(Tags[?Key==`Name`].Value[0], `strands-rag`)].VpcId' --output text 2>/dev/null); do
    echo "Found strands-rag VPC: $vpc_id"

    # Delete security groups
    for sg in $(aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$vpc_id" --query 'SecurityGroups[?GroupName!=`default`].GroupId' --output text 2>/dev/null); do
        aws ec2 delete-security-group --group-id "$sg" 2>/dev/null || true
    done

    # Delete subnets
    for subnet in $(aws ec2 describe-subnets --filters "Name=vpc-id,Values=$vpc_id" --query 'Subnets[].SubnetId' --output text 2>/dev/null); do
        aws ec2 delete-subnet --subnet-id "$subnet" 2>/dev/null || true
    done

    # Delete VPC
    aws ec2 delete-vpc --vpc-id "$vpc_id" 2>/dev/null || true
done

# Step 6: Clear Terraform lock if exists
echo "=== Step 6: Clear Terraform lock ==="
if aws dynamodb describe-table --table-name "strands-rag-tflock" 2>/dev/null; then
    # Try to delete lock items
    LOCK_ITEM=$(aws dynamodb scan --table-name "strands-rag-tflock" --query 'Items[].LockID.S' --output text 2>/dev/null)
    if [[ -n "$LOCK_ITEM" ]]; then
        for lock in $LOCK_ITEM; do
            aws dynamodb delete-item --table-name "strands-rag-tflock" --key "{\"LockID\": {\"S\": \"$lock\"}}" 2>/dev/null || true
        done
    fi
fi

# Step 7: Clean local Terraform state
echo "=== Step 7: Clean local state ==="
rm -rf "$TERRAFORM_DIR/.terraform" 2>/dev/null || true
rm -f "$TERRAFORM_DIR"/*.tfplan 2>/dev/null || true

echo "=== Destroy complete ==="
echo "All resources for $STAGE have been cleaned up."
