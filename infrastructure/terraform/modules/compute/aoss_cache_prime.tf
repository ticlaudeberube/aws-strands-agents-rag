# Approval-gated, dev-only AOSS cache-prime Lambda.
#
# This function has no API Gateway integration or public invoke permission. It
# is attached only to the existing private Lambda path and accepts the fixed
# packaged Q&A source through its closed handler contract.

data "aws_iam_policy_document" "aoss_cache_prime_runtime" {
  count = var.enable_aoss_cache_prime ? 1 : 0

  statement {
    sid    = "WriteCachePrimeLogs"
    effect = "Allow"
    actions = [
      "logs:PutLogEvents",
      "logs:CreateLogStream",
    ]
    resources = [
      "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.cache_prime_function_name}:*",
    ]
  }

  statement {
    sid       = "OpenSearchServerlessApiAccess"
    effect    = "Allow"
    actions   = ["aoss:APIAccessAll"]
    resources = [var.opensearch_collection_arn]
  }

  statement {
    sid       = "TitanEmbeddingOnly"
    effect    = "Allow"
    actions   = ["bedrock:InvokeModel"]
    resources = ["arn:aws:bedrock:${data.aws_region.current.name}::foundation-model/${var.bedrock_embedding_model_id}"]
  }

  # X-Ray does not support resource-level permissions for these write APIs.
  statement {
    sid       = "WriteXRaySegments"
    effect    = "Allow"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "aoss_cache_prime_runtime" {
  count  = var.enable_aoss_cache_prime ? 1 : 0
  name   = "${var.name_prefix}-aoss-cache-prime-runtime"
  role   = var.aoss_cache_prime_role_name
  policy = data.aws_iam_policy_document.aoss_cache_prime_runtime[0].json
}

resource "aws_iam_role_policy_attachment" "aoss_cache_prime_vpc" {
  count      = var.enable_aoss_cache_prime ? 1 : 0
  role       = var.aoss_cache_prime_role_name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_lambda_function" "aoss_cache_prime" {
  count             = var.enable_aoss_cache_prime ? 1 : 0
  function_name     = local.cache_prime_function_name
  role              = var.aoss_cache_prime_role_arn
  handler           = "src.cache_prime.cache_prime_handler.lambda_handler"
  runtime           = "python3.12"
  architectures     = ["arm64"]
  memory_size       = 2048
  timeout           = 900
  s3_bucket         = var.lambda_artifact_bucket
  s3_key            = aws_s3_object.lambda_package.key
  s3_object_version = aws_s3_object.lambda_package.version_id

  vpc_config {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [var.lambda_security_group_id]
  }

  tracing_config {
    mode = "Active"
  }

  environment {
    variables = {
      DEPLOYMENT_MODE            = "serverless"
      STAGE                      = var.stage
      CACHE_PRIME_STAGE          = var.stage
      CACHE_PRIME_SOURCE         = "responses_with_sources"
      OPENSEARCH_ENDPOINT        = var.opensearch_collection_endpoint
      OPENSEARCH_CACHE_INDEX     = var.opensearch_cache_index
      BEDROCK_EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v1"
      BEDROCK_EMBEDDING_DIM      = "1536"
      BEDROCK_PCA_TARGET_DIM     = "768"
    }
  }

  tags = merge(var.tags, { Name = local.cache_prime_function_name })

  depends_on = [
    aws_iam_role_policy_attachment.aoss_cache_prime_vpc,
    aws_iam_role_policy.aoss_cache_prime_runtime,
  ]
}
