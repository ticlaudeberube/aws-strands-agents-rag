# Root module composition.
#
# This root module wires together the serverless stack from focused child
# modules: networking, data, guardrails, compute, api, frontend, and
# observability.

data "aws_caller_identity" "current" {}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = merge(
      {
        Project     = "strands-rag"
        Environment = var.stage
        ManagedBy   = "terraform"
      },
      var.tags,
    )
  }
}

locals {
  name_prefix = "strands-rag-${var.stage}"

  # Temporary supplied AOSS collection ARN. AOSS APIAccessAll requires the
  # collection ID, not the collection name.
  aoss_collection_arn = "arn:aws:aoss:${var.aws_region}:${var.aoss_account_id}:collection/${var.aoss_collection_id}"

  common_tags = merge(
    {
      Project     = "strands-rag"
      Environment = var.stage
      ManagedBy   = "terraform"
    },
    var.tags,
  )
}

# ---------------------------------------------------------------------------
# Networking (task 13.1) — VPC, private subnets, VPC endpoints, security groups
# ---------------------------------------------------------------------------
module "networking" {
  source = "./modules/networking"

  name_prefix = local.name_prefix
  aws_region  = var.aws_region
  vpc_cidr    = var.vpc_cidr
  az_count    = var.az_count

  tags = local.common_tags
}

# ---------------------------------------------------------------------------
# Data (task 14.1) — DynamoDB tables, OpenSearch Serverless collection, and
# ElastiCache Redis in the networking private subnets.
# ---------------------------------------------------------------------------
module "data" {
  source = "./modules/data"

  name_prefix             = local.name_prefix
  private_subnet_ids      = module.networking.private_subnet_ids
  redis_security_group_id = module.networking.redis_security_group_id
  aoss_vpc_endpoint_id    = var.aoss_source_vpce_id

  redis_node_type           = var.redis_node_type
  chunk_manifest_table_name = var.chunk_manifest_table_name
  collection_name           = var.opensearch_collection_name

  tags = local.common_tags
}

# ---------------------------------------------------------------------------
# Guardrails — managed Bedrock Guardrail for input, output, and grounding checks
# ---------------------------------------------------------------------------
module "guardrails" {
  source = "./modules/guardrails"

  name_prefix = local.name_prefix
  stage       = var.stage

  tags = local.common_tags
}

resource "aws_s3_bucket" "lambda_artifacts" {
  bucket = "${local.name_prefix}-lambda-artifacts"
  tags   = merge(local.common_tags, { Name = "${local.name_prefix}-lambda-artifacts" })
}

resource "aws_s3_bucket_versioning" "lambda_artifacts" {
  bucket = aws_s3_bucket.lambda_artifacts.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "lambda_artifacts" {
  bucket = aws_s3_bucket.lambda_artifacts.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "lambda_artifacts" {
  bucket                  = aws_s3_bucket.lambda_artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "lambda_artifacts" {
  bucket = aws_s3_bucket.lambda_artifacts.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# The repair role is created in the root module so the AOSS data policy can
# depend on the IAM principal before the compute module waits on that policy.
# This avoids an apply-time invalid-principal race without creating a cycle.
data "aws_iam_policy_document" "aoss_index_repair_assume_role" {
  count = var.enable_aoss_index_repair ? 1 : 0

  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "aoss_index_repair" {
  count              = var.enable_aoss_index_repair ? 1 : 0
  name               = "${local.name_prefix}-aoss-index-repair-role"
  assume_role_policy = data.aws_iam_policy_document.aoss_index_repair_assume_role[0].json
  tags               = merge(local.common_tags, { Name = "${local.name_prefix}-aoss-index-repair-role" })
}

# The cache-prime role is separate from both diagnostic and repair roles. It is
# created before the root AOSS data policy to avoid an invalid-principal race.
data "aws_iam_policy_document" "aoss_cache_prime_assume_role" {
  count = var.enable_aoss_cache_prime ? 1 : 0

  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "aoss_cache_prime" {
  count              = var.enable_aoss_cache_prime ? 1 : 0
  name               = "${local.name_prefix}-aoss-cache-prime-role"
  assume_role_policy = data.aws_iam_policy_document.aoss_cache_prime_assume_role[0].json
  tags               = merge(local.common_tags, { Name = "${local.name_prefix}-aoss-cache-prime-role" })
}

# ---------------------------------------------------------------------------
# Compute (task 15.1) — Lambda chat + indexing functions and the least-privilege
# IAM role/policies, VPC-attached to networking private subnets, wired to the
# data-tier outputs. The S3 ObjectCreated trigger (Req 9.1) is enabled once the
# frontend module (task 17) supplies the documents bucket id/arn below.
# ---------------------------------------------------------------------------
module "compute" {
  source = "./modules/compute"

  name_prefix = local.name_prefix

  depends_on = [
    aws_s3_bucket_versioning.lambda_artifacts,
    aws_s3_bucket_server_side_encryption_configuration.lambda_artifacts,
    aws_s3_bucket_public_access_block.lambda_artifacts,
    aws_s3_bucket_ownership_controls.lambda_artifacts,
    aws_opensearchserverless_access_policy.aoss_index_repair,
    aws_opensearchserverless_access_policy.aoss_cache_prime,
  ]

  # Lambda packaging (CI artifact)
  lambda_package_path     = var.lambda_package_path
  lambda_source_code_hash = var.lambda_source_code_hash
  cors_allow_origin       = "https://${module.frontend.cloudfront_domain}"

  # Lambda packaging artifact bucket (private, encrypted, versioned)
  lambda_artifact_bucket      = aws_s3_bucket.lambda_artifacts.id
  enable_otel                 = var.enable_otel
  enable_aoss_diagnostics     = var.enable_aoss_diagnostics
  enable_aoss_index_repair    = var.enable_aoss_index_repair
  enable_aoss_cache_prime     = var.enable_aoss_cache_prime
  aoss_index_repair_role_name = var.enable_aoss_index_repair ? aws_iam_role.aoss_index_repair[0].name : null
  aoss_index_repair_role_arn  = var.enable_aoss_index_repair ? aws_iam_role.aoss_index_repair[0].arn : null
  aoss_cache_prime_role_name  = var.enable_aoss_cache_prime ? aws_iam_role.aoss_cache_prime[0].name : null
  aoss_cache_prime_role_arn   = var.enable_aoss_cache_prime ? aws_iam_role.aoss_cache_prime[0].arn : null
  stage                       = var.stage

  # Networking (Req 11.4)
  private_subnet_ids       = module.networking.private_subnet_ids
  lambda_security_group_id = module.networking.lambda_security_group_id

  # Data tier
  session_table_name             = module.data.session_table_name
  session_table_arn              = module.data.session_table_arn
  analytics_table_name           = module.data.analytics_table_name
  analytics_table_arn            = module.data.analytics_table_arn
  thresholds_table_name          = module.data.thresholds_table_name
  thresholds_table_arn           = module.data.thresholds_table_arn
  chunk_manifest_table_name      = module.data.chunk_manifest_table_name
  chunk_manifest_table_arn       = module.data.chunk_manifest_table_arn
  opensearch_collection_name     = module.data.opensearch_collection_name
  opensearch_collection_arn      = local.aoss_collection_arn
  opensearch_collection_endpoint = module.data.opensearch_collection_endpoint
  opensearch_cache_index         = var.opensearch_cache_index
  redis_primary_endpoint         = module.data.redis_primary_endpoint
  redis_port                     = module.data.redis_port

  # Bedrock model configuration (Req 5.x)
  bedrock_inference_model_id = var.bedrock_inference_model_id
  bedrock_embedding_model_id = var.bedrock_embedding_model_id
  bedrock_model_override     = var.bedrock_model_override
  bedrock_guardrail_id       = module.guardrails.guardrail_id
  bedrock_guardrail_version  = module.guardrails.guardrail_version
  bedrock_guardrail_arn      = module.guardrails.guardrail_arn

  # S3 documents bucket from the frontend module (task 17). This explicit
  # plan-time toggle enables the ObjectCreated trigger while the bucket id/arn
  # remain unknown until apply (Req 9.1). This creates a compute -> frontend
  # dependency, which is safe:
  # the frontend module does not depend on compute, so there is no cycle.
  enable_s3_trigger    = true
  documents_bucket_id  = module.frontend.documents_bucket_id
  documents_bucket_arn = module.frontend.documents_bucket_arn

  tags = local.common_tags
}

# The diagnostic role is created by compute, so keep its AOSS data policy at
# the root where it can depend on both the role and the collection without
# creating a compute/data module cycle.
resource "aws_opensearchserverless_access_policy" "aoss_diagnostic" {
  count       = var.enable_aoss_diagnostics ? 1 : 0
  name        = substr("${local.name_prefix}-aoss-diag", 0, 32)
  type        = "data"
  description = "Read-only AOSS metadata access for the VPC-only diagnostic Lambda."

  policy = jsonencode([
    {
      Rules = [
        {
          ResourceType = "index"
          Resource = [
            "index/${module.data.opensearch_collection_name}/rag-kb",
            "index/${module.data.opensearch_collection_name}/${var.opensearch_cache_index}",
          ]
          Permission = ["aoss:DescribeIndex", "aoss:ReadDocument"]
        }
      ]
      Principal = [module.compute.aoss_diagnostic_role_arn]
    }
  ])
}

# The repair role is created before this policy, and the compute module waits
# for this policy before creating the repair Lambda.
resource "aws_opensearchserverless_access_policy" "aoss_index_repair" {
  count       = var.enable_aoss_index_repair ? 1 : 0
  name        = substr("${local.name_prefix}-aoss-repair", 0, 32)
  type        = "data"
  description = "Scoped inspect/delete/create access for the dev-only AOSS index repair Lambda."

  policy = jsonencode([
    {
      Rules = [
        {
          ResourceType = "index"
          Resource = [
            "index/${module.data.opensearch_collection_name}/rag-kb",
            "index/${module.data.opensearch_collection_name}/${var.opensearch_cache_index}",
          ]
          Permission = [
            "aoss:DescribeIndex",
            "aoss:ReadDocument",
            "aoss:DeleteIndex",
            "aoss:CreateIndex",
          ]
        }
      ]
      Principal = [aws_iam_role.aoss_index_repair[0].arn]
    }
  ])
}

# A repair Lambda is intentionally allowed only in dev. This precondition
# rejects staging/prod plans instead of silently disabling the requested repair.
resource "terraform_data" "aoss_index_repair_stage_guard" {
  count = var.enable_aoss_index_repair ? 1 : 0
  input = var.stage

  lifecycle {
    precondition {
      condition     = var.stage == "dev"
      error_message = "enable_aoss_index_repair=true is permitted only for the dev stage."
    }
  }
}

# The cache-prime policy grants collection metadata access plus only cache-index
# document operations. The collection rule is scoped to the backing collection.
resource "aws_opensearchserverless_access_policy" "aoss_cache_prime" {
  count       = var.enable_aoss_cache_prime ? 1 : 0
  name        = substr("${local.name_prefix}-aoss-cache-prime", 0, 32)
  type        = "data"
  description = "Scoped cache-index access for the dev-only cache-prime Lambda."

  policy = jsonencode([
    {
      Rules = [
        {
          ResourceType = "collection"
          Resource     = ["collection/${module.data.opensearch_collection_name}"]
          Permission = [
            "aoss:CreateCollectionItems",
            "aoss:DeleteCollectionItems",
            "aoss:UpdateCollectionItems",
            "aoss:DescribeCollectionItems",
          ]
        },
        {
          ResourceType = "index"
          Resource     = ["index/${module.data.opensearch_collection_name}/${var.opensearch_cache_index}"]
          Permission = [
            "aoss:CreateIndex",
            "aoss:UpdateIndex",
            "aoss:DeleteIndex",
            "aoss:DescribeIndex",
            "aoss:ReadDocument",
            "aoss:WriteDocument",
          ]
        }
      ]
      Principal = [aws_iam_role.aoss_cache_prime[0].arn]
    }
  ])
}

# Cache priming is deliberately restricted to the dev region and the fixed
# Titan v1 embedding space. These checks fail plans before any apply.
resource "terraform_data" "aoss_cache_prime_guards" {
  count = var.enable_aoss_cache_prime ? 1 : 0
  input = "${var.stage}:${var.aws_region}:${var.bedrock_embedding_model_id}"

  lifecycle {
    precondition {
      condition     = var.stage == "dev"
      error_message = "enable_aoss_cache_prime=true is permitted only for the dev stage."
    }
    precondition {
      condition     = var.aws_region == "us-east-1"
      error_message = "enable_aoss_cache_prime=true is permitted only in us-east-1."
    }
    precondition {
      condition     = var.bedrock_embedding_model_id == "amazon.titan-embed-text-v1"
      error_message = "enable_aoss_cache_prime requires amazon.titan-embed-text-v1."
    }
  }
}

# ---------------------------------------------------------------------------
# API (task 16.1) — API Gateway REST API (POST /chat Lambda proxy,
# GET /health MOCK), Cognito user-pool authorizer, explicit CORS preflight,
# stage throttling (100 rps), and a WAFv2 rate-limit web ACL on the stage.
# ---------------------------------------------------------------------------
module "api" {
  source = "./modules/api"

  name_prefix = local.name_prefix
  aws_region  = var.aws_region

  # Chat Lambda from the compute module (Req 6.1).
  chat_function_name = module.compute.chat_function_name
  chat_function_arn  = module.compute.chat_function_arn

  # CORS origin (Req 6.5) and the Cognito OAuth callback/sign-out URL.
  cors_allow_origin = "https://${module.frontend.cloudfront_domain}"

  tags = local.common_tags
}

# ---------------------------------------------------------------------------
# Frontend (task 17.1) — the shared S3 documents bucket (documents/ + frontend/)
# and a CloudFront distribution serving the frontend/ prefix as the SPA
# (HTTPS-only, 86400s default TTL, no-store index.html, SPA fallback routing).
# This module has no dependencies on compute/api, so wiring its outputs into
# those modules introduces no dependency cycle.
# ---------------------------------------------------------------------------
module "frontend" {
  source = "./modules/frontend"

  name_prefix = local.name_prefix

  tags = local.common_tags
}

# ---------------------------------------------------------------------------
# Observability (task 18.1) — CloudWatch log groups per Lambda, the
# errors/total > 10-in-5-minutes alarm (Req 12.3), and X-Ray active tracing
# (Req 12.4, already enabled on the Lambdas in the compute module). The alarm
# namespace is StrandsRAG/<stage> to match what the Lambda MetricsEmitter emits
# at runtime; `stage` (not name_prefix) is threaded through for that reason.
# ---------------------------------------------------------------------------
module "observability" {
  source = "./modules/observability"

  name_prefix = local.name_prefix
  stage       = var.stage

  # Lambda function names from the compute module (Req 11.1 / 12.3).
  chat_function_name              = module.compute.chat_function_name
  indexing_function_name          = module.compute.indexing_function_name
  aoss_diagnostic_function_name   = module.compute.aoss_diagnostic_function_name
  aoss_index_repair_function_name = module.compute.aoss_index_repair_function_name
  aoss_cache_prime_function_name  = module.compute.aoss_cache_prime_function_name

  tags = local.common_tags
}
