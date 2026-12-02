#!/bin/bash
# Status check script for strands-rag infrastructure
# Shows all deployed resources across AWS services
# Usage: ./status.sh [stage]

STAGE="${1:-dev}"

echo "=== strands-rag $STAGE Status ==="
echo ""

# Terraform state
echo "--- Terraform State ---"
TFSTATE_BUCKET="strands-rag-tfstate"
if aws s3api head-bucket --bucket "$TFSTATE_BUCKET" 2>/dev/null; then
    STATE_KEY="serverless-deployment/$STAGE/terraform.tfstate"
    if aws s3api head-object --bucket "$TFSTATE_BUCKET" --key "$STATE_KEY" 2>/dev/null; then
        echo "State: exists (key: $STATE_KEY)"
    else
        echo "State: bucket exists, no state for $STAGE"
    fi
else
    echo "State: not found (bucket missing)"
fi
echo ""

# S3 Buckets
echo "--- S3 Buckets ---"
aws s3api list-buckets --query 'Buckets[?contains(Name, `strands-rag`) || contains(Name, `gen-ai-exercise`)].Name' --output text 2>/dev/null || echo "None found"
echo ""

# DynamoDB Tables
echo "--- DynamoDB Tables ---"
aws dynamodb list-tables --query 'TableNames[?contains(@, `strands-rag`)]' --output text 2>/dev/null || echo "None found"
echo ""

# OpenSearch Serverless Collections
echo "--- OpenSearch Serverless Collections ---"
aws opensearchserverless list-collections --query 'collectionSummaries[*].{Name:name,Status:status}' --output table 2>/dev/null || echo "None found"
echo ""

# Lambda Functions
echo "--- Lambda Functions ---"
aws lambda list-functions --query 'Functions[?contains(FunctionName, `strands-rag`)].{Name:FunctionName,Runtime:Runtime,Memory:MemorySize}' --output table 2>/dev/null || echo "None found"
echo ""

# API Gateway
echo "--- API Gateway APIs ---"
aws apigatewayv2 get-apis --query 'Items[?contains(Name, `strands-rag`)].{Name:Name,ApiId:ApiId,EndpointConfiguration:EndpointConfiguration}' --output table 2>/dev/null || echo "None found"
echo ""

# CloudFront
echo "--- CloudFront Distributions ---"
aws cloudfront list-distributions --query 'DistributionList.Items[?contains(Aliases.Items[], `strands-rag`)].{Domain:DomainName,Status:Status}' --output table 2>/dev/null || echo "None found"
echo ""

# VPC
echo "--- VPCs ---"
aws ec2 describe-vpcs --filters "Name=tag:ManagedBy,Values=terraform" --query 'Vpcs[].{ID:VpcId,CIDR:CidrBlock,Name:Tags[?Key==`Name`].Value|[0]}' --output table 2>/dev/null || echo "None found"
echo ""

# ElastiCache
echo "--- ElastiCache Clusters ---"
aws elasticache describe-cache-clusters --query 'CacheClusters[?CacheClusterId contains(`strands-rag`, `rag`)].{ID:CacheClusterId,Engine:Engine,Nodes:NumCacheNodes,Status:CacheClusterStatus}' --output table 2>/dev/null || echo "None found"
echo ""

# Secrets Manager
echo "--- Secrets Manager ---"
aws secretsmanager list-secrets --query 'SecretList[?contains(Name, `strands-rag`) || contains(Name, `rag`)].{Name:Name,ARN:ARN}' --output table 2>/dev/null || echo "None found"
echo ""

# Cognito User Pools
echo "--- Cognito User Pools ---"
aws cognito-idp list-user-pools --query 'UserPools[?Name contains(`strands-rag`, `rag`)].{Name:Name,Id:Id}' --output table 2>/dev/null || echo "None found"
echo ""

echo "=== Status complete ==="
