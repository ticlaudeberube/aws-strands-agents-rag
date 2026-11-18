# API child module inputs for the API Gateway REST API, Cognito authorizer,
# static MOCK health endpoint, CORS preflight methods, and WAF stage.

variable "name_prefix" {
  description = "Resource name prefix (e.g. strands-rag-dev)."
  type        = string
}

variable "aws_region" {
  description = "AWS region. Used to build the Cognito JWT issuer URL."
  type        = string
}

# ---------------------------------------------------------------------------
# Chat Lambda wiring (Req 6.1)
# ---------------------------------------------------------------------------

variable "chat_function_name" {
  description = "Name of the chat handler Lambda function (for the invoke permission)."
  type        = string
}

variable "chat_function_arn" {
  description = "ARN of the chat handler Lambda function (source for the invoke permission)."
  type        = string
}

# ---------------------------------------------------------------------------
# CORS (Req 6.5)
# ---------------------------------------------------------------------------

variable "cors_allow_origin" {
  description = "The HTTPS frontend origin allowed by API CORS and registered as the Cognito OAuth callback and sign-out URL."
  type        = string

  validation {
    condition     = can(regex("^https://[^/]+$", var.cors_allow_origin))
    error_message = "cors_allow_origin must be an HTTPS origin without a path or trailing slash."
  }
}

# ---------------------------------------------------------------------------
# Throttling / rate limiting (Req 6.4)
# ---------------------------------------------------------------------------

variable "throttling_rate_limit" {
  description = "API Gateway stage default route steady-state request rate limit (requests per second). Primary enforcement of Req 6.4 (100 rps)."
  type        = number
  default     = 100
}

variable "throttling_burst_limit" {
  description = "API Gateway stage default route burst limit (bucket capacity). Set to the rps limit so short bursts are absorbed without exceeding the steady-state rate."
  type        = number
  default     = 100
}

variable "tags" {
  description = "Tags applied to all resources in this module."
  type        = map(string)
  default     = {}
}
