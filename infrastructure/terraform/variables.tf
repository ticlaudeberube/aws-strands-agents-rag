# Root module input variables.
#
# Environment-specific values (stage, Bedrock model, Redis node type, OpenSearch
# capacity, VPC CIDR) are supplied via per-environment tfvars files so the same
# configuration deploys to dev, staging, and prod with no code changes
# (Requirement 11.2).

variable "stage" {
  description = "Deployment stage/environment name (e.g. dev, staging, prod). Used as a resource name prefix."
  type        = string

  validation {
    condition     = contains(["dev", "staging", "prod"], var.stage)
    error_message = "stage must be one of: dev, staging, prod."
  }
}

variable "aws_region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "us-east-1"
}

variable "opensearch_collection_name" {
  description = "OpenSearch Serverless VECTORSEARCH collection name."
  type        = string
  default     = "rag-vectors"
}

variable "opensearch_cache_index" {
  description = "OpenSearch Serverless semantic cache index name."
  type        = string
  default     = "rag-cache"
}

variable "aoss_collection_id" {
  description = "Supplied OpenSearch Serverless collection ID used in APIAccessAll ARNs."
  type        = string
  default     = "enj6qhqnq4ajdklp3uo3"
}

variable "aoss_account_id" {
  description = "AWS account ID owning the supplied OpenSearch Serverless collection."
  type        = string
  default     = "996428372683"
}

variable "aoss_source_vpce_id" {
  description = "Supplied OpenSearch Serverless VPCE ID used by the temporary network policy."
  type        = string
  default     = "vpce-00d09aa6e8bc055f8"
}

variable "lambda_package_path" {
  description = "Absolute path to the finalized Lambda deployment zip uploaded to the stage's private S3 artifact bucket. Omit only for no-artifact validation."
  type        = string
  default     = null
}

variable "lambda_source_code_hash" {
  description = "Base64 SHA-256 of the finalized Lambda deployment zip. It must match lambda_package_path when supplied."
  type        = string
  default     = null
}

variable "enable_otel" {
  description = "Enable the chat Lambda ADOT exec wrapper. Requires a compatible ADOT Lambda layer that provides /opt/otel-instrument."
  type        = bool
  default     = true
}

# ---------------------------------------------------------------------------
# Bedrock model configuration (Requirement 5.1, 5.2, 5.4)
# ---------------------------------------------------------------------------

variable "bedrock_inference_model_id" {
  description = "Bedrock inference (generation) model ID."
  type        = string
  default     = "amazon.nova-lite-v1:0"
}

variable "bedrock_embedding_model_id" {
  description = "Bedrock embedding model ID (produces 1536-dim vectors)."
  type        = string
  default     = "amazon.titan-embed-text-v1"
}

variable "bedrock_model_override" {
  description = "Optional Bedrock model ID override for production tuning without code changes. Empty string means no override."
  type        = string
  default     = ""
}

variable "chunk_manifest_table_name" {
  description = "Suffix for the DynamoDB logical chunk manifest and lease table."
  type        = string
  default     = "chunk-manifest"
}


variable "redis_node_type" {
  description = "ElastiCache Redis node type (e.g. cache.t4g.small, cache.r6g.large)."
  type        = string
  default     = "cache.t4g.small"
}

variable "opensearch_capacity" {
  description = "OpenSearch Serverless capacity in OCUs for indexing and search."
  type = object({
    indexing_ocu = number
    search_ocu   = number
  })
  default = {
    indexing_ocu = 2
    search_ocu   = 2
  }
}

# ---------------------------------------------------------------------------
# Networking (Requirement 11.1)
# ---------------------------------------------------------------------------

variable "vpc_cidr" {
  description = "IPv4 CIDR block for the VPC."
  type        = string
  default     = "10.0.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a valid IPv4 CIDR block."
  }
}

variable "az_count" {
  description = "Number of availability zones to spread private subnets across."
  type        = number
  default     = 2

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be between 2 and 3."
  }
}

variable "enable_aoss_diagnostics" {
  description = "Create the VPC-only read-only AOSS diagnostic Lambda. Keep false outside dev."
  type        = bool
  default     = false
}

variable "enable_aoss_index_repair" {
  description = "Create the approval-gated VPC-only AOSS index repair Lambda. Dev only and disabled by default."
  type        = bool
  default     = false
}

variable "enable_aoss_cache_prime" {
  description = "Create the approval-gated VPC-only dev cache-prime Lambda. Disabled by default."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Additional tags applied to all resources."
  type        = map(string)
  default     = {}
}
