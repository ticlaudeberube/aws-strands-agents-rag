resource "aws_iam_role" "aoss_diagnostic" {
  count              = var.enable_aoss_diagnostics ? 1 : 0
  name               = "${var.name_prefix}-aoss-diagnostic-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
  tags               = merge(var.tags, { Name = "${var.name_prefix}-aoss-diagnostic-role" })
}

data "aws_iam_policy_document" "aoss_diagnostic" {
  count = var.enable_aoss_diagnostics ? 1 : 0

  statement {
    sid       = "ReadAossMetadata"
    effect    = "Allow"
    actions   = ["aoss:APIAccessAll"]
    resources = [var.opensearch_collection_arn]
  }
}

# The AOSS data-access policy in the data module separately grants only
# DescribeIndex and ReadDocument. This IAM policy grants the data-plane API
# entry point plus the diagnostic function's own scoped runtime permissions.
data "aws_iam_policy_document" "aoss_diagnostic_runtime" {
  count = var.enable_aoss_diagnostics ? 1 : 0

  statement {
    sid    = "WriteDiagnosticLogs"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [
      "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.diagnostic_function_name}:*",
    ]
  }

  # X-Ray does not support resource-level permissions for these write APIs.
  statement {
    sid       = "WriteXRaySegments"
    effect    = "Allow"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "aoss_diagnostic" {
  count  = var.enable_aoss_diagnostics ? 1 : 0
  name   = "${var.name_prefix}-aoss-diagnostic"
  role   = aws_iam_role.aoss_diagnostic[0].id
  policy = data.aws_iam_policy_document.aoss_diagnostic[0].json
}

resource "aws_iam_role_policy" "aoss_diagnostic_runtime" {
  count  = var.enable_aoss_diagnostics ? 1 : 0
  name   = "${var.name_prefix}-aoss-diagnostic-runtime"
  role   = aws_iam_role.aoss_diagnostic[0].id
  policy = data.aws_iam_policy_document.aoss_diagnostic_runtime[0].json
}

resource "aws_iam_role_policy_attachment" "aoss_diagnostic_vpc" {
  count      = var.enable_aoss_diagnostics ? 1 : 0
  role       = aws_iam_role.aoss_diagnostic[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_lambda_function" "aoss_diagnostic" {
  count             = var.enable_aoss_diagnostics ? 1 : 0
  function_name     = local.diagnostic_function_name
  role              = aws_iam_role.aoss_diagnostic[0].arn
  handler           = "src.diagnostics.aoss_diagnostic_handler.lambda_handler"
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
  tracing_config { mode = "Active" }
  environment {
    variables = {
      DEPLOYMENT_MODE            = "serverless"
      OPENSEARCH_ENDPOINT        = var.opensearch_collection_endpoint
      OPENSEARCH_KB_INDEX        = var.opensearch_kb_index
      OPENSEARCH_CACHE_INDEX     = var.opensearch_cache_index
      AOSS_DIAGNOSTICS_READ_ONLY = "true"
    }
  }
  tags = merge(var.tags, { Name = local.diagnostic_function_name })
  depends_on = [
    aws_iam_role_policy_attachment.aoss_diagnostic_vpc,
    aws_iam_role_policy.aoss_diagnostic,
    aws_iam_role_policy.aoss_diagnostic_runtime,
  ]
}
