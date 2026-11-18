# Approval-gated, dev-only AOSS index repair Lambda.
#
# The handler is private and has no API Gateway permission. Its data-plane
# permission is split between this module's scoped IAM policy and the root
# module's collection/index data-access policy.

resource "aws_iam_role" "aoss_index_repair" {
  count              = var.enable_aoss_index_repair ? 1 : 0
  name               = "${var.name_prefix}-aoss-index-repair-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
  tags               = merge(var.tags, { Name = "${var.name_prefix}-aoss-index-repair-role" })
}

data "aws_iam_policy_document" "aoss_index_repair_runtime" {
  count = var.enable_aoss_index_repair ? 1 : 0

  statement {
    sid    = "WriteRepairLogs"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [
      "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.repair_function_name}:*",
    ]
  }

  # The AOSS API entry point is scoped to this collection. Index-level data
  # actions are granted separately by the root AOSS access policy.
  statement {
    sid       = "OpenSearchServerlessApiAccess"
    effect    = "Allow"
    actions   = ["aoss:APIAccessAll"]
    resources = [var.opensearch_collection_arn]
  }

  # X-Ray does not support resource-level permissions for these write APIs.
  statement {
    sid       = "WriteXRaySegments"
    effect    = "Allow"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "aoss_index_repair_runtime" {
  count  = var.enable_aoss_index_repair ? 1 : 0
  name   = "${var.name_prefix}-aoss-index-repair-runtime"
  role   = aws_iam_role.aoss_index_repair[0].id
  policy = data.aws_iam_policy_document.aoss_index_repair_runtime[0].json
}

resource "aws_iam_role_policy_attachment" "aoss_index_repair_vpc" {
  count      = var.enable_aoss_index_repair ? 1 : 0
  role       = aws_iam_role.aoss_index_repair[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_lambda_function" "aoss_index_repair" {
  count             = var.enable_aoss_index_repair ? 1 : 0
  function_name     = local.repair_function_name
  role              = aws_iam_role.aoss_index_repair[0].arn
  handler           = "src.diagnostics.aoss_index_repair_handler.lambda_handler"
  runtime           = "python3.12"
  architectures     = ["arm64"]
  memory_size       = 512
  timeout           = 30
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
      DEPLOYMENT_MODE             = "serverless"
      AOSS_REPAIR_STAGE           = var.stage
      OPENSEARCH_ENDPOINT         = var.opensearch_collection_endpoint
      OPENSEARCH_KB_INDEX         = var.opensearch_kb_index
      OPENSEARCH_CACHE_INDEX      = var.opensearch_cache_index
      DYNAMODB_ANALYTICS_TABLE    = var.analytics_table_name
      AOSS_ANALYTICS_TABLE_ARN    = var.analytics_table_arn
      AOSS_REPAIR_COLLECTION_NAME = var.opensearch_collection_name
    }
  }

  tags = merge(var.tags, { Name = local.repair_function_name })

  depends_on = [
    aws_iam_role_policy_attachment.aoss_index_repair_vpc,
    aws_iam_role_policy.aoss_index_repair_runtime,
  ]
}
