# Compute child module input variables (task 15.1).

variable "name_prefix" {
  description = "Prefix applied to resource names (e.g. strands-rag-dev)."
  type        = string
}

variable "stage" {
  description = "Deployment stage used by the exact approval-gated repair environment contract."
  type        = string
}

# ---------------------------------------------------------------------------
# Networking wiring (Req 11.4) — from the networking module outputs.
# ---------------------------------------------------------------------------
variable "private_subnet_ids" {
  description = "Private subnet IDs (from networking) for the Lambda VPC configuration."
  type        = list(string)
}

variable "lambda_security_group_id" {
  description = "Security group ID (from networking) attached to the Lambda functions."
  type        = string
}

# ---------------------------------------------------------------------------
# Data-tier wiring (from the data module outputs).
# ---------------------------------------------------------------------------
variable "session_table_name" {
  description = "DynamoDB session table name (environment variable for the chat handler)."
  type        = string
}

variable "session_table_arn" {
  description = "DynamoDB session table ARN (scoped IAM resource)."
  type        = string
}

variable "analytics_table_name" {
  description = "DynamoDB analytics table name (environment variable)."
  type        = string
}

variable "analytics_table_arn" {
  description = "DynamoDB analytics table ARN (scoped IAM resource)."
  type        = string
}

variable "thresholds_table_name" {
  description = "DynamoDB thresholds table name (environment variable for the chat handler)."
  type        = string
}

variable "thresholds_table_arn" {
  description = "DynamoDB thresholds table ARN (scoped IAM resource, read-only)."
  type        = string
}

variable "chunk_manifest_table_name" {
  description = "DynamoDB chunk manifest table name (environment variable for indexing leases)."
  type        = string
}

variable "chunk_manifest_table_arn" {
  description = "DynamoDB chunk manifest table ARN (scoped IAM resource)."
  type        = string
}

variable "opensearch_collection_name" {
  description = "OpenSearch Serverless collection name used to scope the repair data policy."
  type        = string
}

variable "opensearch_collection_arn" {
  description = "OpenSearch Serverless collection ARN (scoped aoss:APIAccessAll resource)."
  type        = string
}


variable "opensearch_collection_endpoint" {
  description = "OpenSearch Serverless collection endpoint (environment variable)."
  type        = string
}

variable "opensearch_kb_index" {
  description = "OpenSearch knowledge-base index name."
  type        = string
  default     = "rag-kb"
}

variable "opensearch_cache_index" {
  description = "OpenSearch Layer-4 semantic cache index name."
  type        = string
  default     = "rag-cache"
}

variable "redis_primary_endpoint" {
  description = "Redis primary (write) endpoint address (environment variable)."
  type        = string
}

variable "redis_port" {
  description = "Redis port (environment variable)."
  type        = number
  default     = 6379
}

# ---------------------------------------------------------------------------
# Bedrock model configuration (Req 5.x) — mirrors the root variables.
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
  description = "Optional Bedrock model ID override. Empty string means no override."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Lambda sizing (Req 11.x). Memory 2048; chat up to 120s; indexing up to 300s.
# ---------------------------------------------------------------------------
variable "lambda_memory_size" {
  description = "Memory (MB) for both Lambda functions."
  type        = number
  default     = 2048

  validation {
    condition     = var.lambda_memory_size >= 128 && var.lambda_memory_size <= 10240
    error_message = "lambda_memory_size must be between 128 and 10240 MB."
  }
}

variable "chat_timeout" {
  description = "Timeout (seconds) for the chat handler Lambda (up to 120s)."
  type        = number
  default     = 120

  validation {
    condition     = var.chat_timeout >= 1 && var.chat_timeout <= 120
    error_message = "chat_timeout must be between 1 and 120 seconds."
  }
}

variable "indexing_timeout" {
  description = "Timeout (seconds) for the indexing handler Lambda (up to 300s)."
  type        = number
  default     = 300

  validation {
    condition     = var.indexing_timeout >= 1 && var.indexing_timeout <= 900
    error_message = "indexing_timeout must be between 1 and 900 seconds."
  }
}

variable "lambda_artifact_bucket" {
  description = "Private, encrypted, versioned S3 bucket receiving the content-addressed Lambda deployment package."
  type        = string
}

variable "cors_allow_origin" {
  description = "HTTPS frontend origin returned by the chat Lambda for browser CORS responses."
  type        = string

  validation {
    condition     = can(regex("^https://[^/]+$", var.cors_allow_origin))
    error_message = "cors_allow_origin must be an HTTPS origin without a path or trailing slash."
  }
}

variable "lambda_package_path" {
  description = "Path to the finalized Lambda deployment zip. Omit only for no-artifact validation with the module placeholder."
  type        = string
  default     = null
}

variable "lambda_source_code_hash" {
  description = "Base64 SHA-256 of lambda_package_path. Terraform rejects a supplied digest that does not match the package bytes."
  type        = string
  default     = null
}

# ---------------------------------------------------------------------------
# S3 documents bucket wiring (Req 9.1).
#
# The bucket ID and ARN can be unknown until apply, so resource counts use an
# explicit plan-time toggle instead of inferring it from those values.
# ---------------------------------------------------------------------------
variable "enable_s3_trigger" {
  description = "Create the S3 ObjectCreated permission and notification resources."
  type        = bool
  default     = false
}

variable "documents_bucket_id" {
  description = "S3 documents bucket id/name (from the frontend module)."
  type        = string
  default     = null
}

variable "documents_bucket_arn" {
  description = "S3 documents bucket ARN (from the frontend module)."
  type        = string
  default     = null
}

variable "documents_prefix" {
  description = "S3 key prefix that triggers indexing (Req 9.1 — the documents/ prefix)."
  type        = string
  default     = "documents/"
}

variable "enable_otel" {
  description = "Enable the chat Lambda ADOT exec wrapper. Requires a compatible ADOT Lambda layer that provides /opt/otel-instrument; the package dependency alone is insufficient."
  type        = bool
  default     = true
}

variable "enable_aoss_diagnostics" {
  description = "Create a VPC-only read-only AOSS diagnostic Lambda."
  type        = bool
  default     = false
}

variable "enable_aoss_index_repair" {
  description = "Create the approval-gated VPC-only AOSS index repair Lambda."
  type        = bool
  default     = false
}

variable "enable_aoss_cache_prime" {
  description = "Create the approval-gated VPC-only dev AOSS cache-prime Lambda."
  type        = bool
  default     = false
}

variable "aoss_cache_prime_role_name" {
  description = "Pre-created dedicated IAM role name for the AOSS cache-prime Lambda."
  type        = string
  default     = null
}

variable "aoss_cache_prime_role_arn" {
  description = "Pre-created dedicated IAM role ARN for the AOSS cache-prime Lambda."
  type        = string
  default     = null
}

variable "aoss_index_repair_role_name" {
  description = "Pre-created dedicated IAM role name for the AOSS index repair Lambda."
  type        = string
  default     = null
}

variable "aoss_index_repair_role_arn" {
  description = "Pre-created dedicated IAM role ARN for the AOSS index repair Lambda."
  type        = string
  default     = null
}

variable "tags" {
  description = "Tags applied to all compute-tier resources."
  type        = map(string)
  default     = {}
}
variable "bedrock_guardrail_id" {
  description = "Bedrock Guardrail ID applied to inference calls"
  type        = string
}

variable "bedrock_guardrail_version" {
  description = "Pinned Bedrock Guardrail version"
  type        = string
}

variable "bedrock_guardrail_arn" {
  description = "Bedrock Guardrail ARN for least-privilege IAM permissions"
  type        = string
}
