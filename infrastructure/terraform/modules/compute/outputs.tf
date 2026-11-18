# Compute child module outputs (task 15.1).

output "chat_function_arn" {
  description = "ARN of the chat handler Lambda function."
  value       = aws_lambda_function.chat.arn
}

output "chat_function_name" {
  description = "Name of the chat handler Lambda function."
  value       = aws_lambda_function.chat.function_name
}

output "indexing_function_arn" {
  description = "ARN of the indexing handler Lambda function."
  value       = aws_lambda_function.indexing.arn
}

output "indexing_function_name" {
  description = "Name of the indexing handler Lambda function."
  value       = aws_lambda_function.indexing.function_name
}

output "lambda_role_arn" {
  description = "ARN of the shared Lambda execution IAM role."
  value       = aws_iam_role.lambda_exec.arn
}

output "tavily_secret_arn" {
  description = "ARN of the Tavily API key secret."
  value       = aws_secretsmanager_secret.tavily.arn
}

output "redis_secret_arn" {
  description = "ARN of the Redis credentials secret."
  value       = aws_secretsmanager_secret.redis.arn
}

output "aoss_diagnostic_function_name" {
  description = "VPC-only AOSS diagnostic Lambda name, or null when disabled."
  value       = var.enable_aoss_diagnostics ? aws_lambda_function.aoss_diagnostic[0].function_name : null
}

output "aoss_diagnostic_role_arn" {
  description = "ARN of the VPC-only AOSS diagnostic Lambda role, or null when disabled."
  value       = var.enable_aoss_diagnostics ? aws_iam_role.aoss_diagnostic[0].arn : null
}

output "aoss_index_repair_function_name" {
  description = "Approval-gated dev-only AOSS index repair Lambda name, or null when disabled."
  value       = var.enable_aoss_index_repair ? aws_lambda_function.aoss_index_repair[0].function_name : null
}

output "aoss_index_repair_function_arn" {
  description = "Approval-gated dev-only AOSS index repair Lambda ARN, or null when disabled."
  value       = var.enable_aoss_index_repair ? aws_lambda_function.aoss_index_repair[0].arn : null
}

output "aoss_index_repair_role_arn" {
  description = "ARN of the approval-gated dev-only AOSS index repair Lambda role, or null when disabled."
  value       = var.enable_aoss_index_repair ? var.aoss_index_repair_role_arn : null
}

output "aoss_cache_prime_function_name" {
  description = "Approval-gated dev-only AOSS cache-prime Lambda name, or null when disabled."
  value       = var.enable_aoss_cache_prime ? aws_lambda_function.aoss_cache_prime[0].function_name : null
}

output "aoss_cache_prime_function_arn" {
  description = "Approval-gated dev-only AOSS cache-prime Lambda ARN, or null when disabled."
  value       = var.enable_aoss_cache_prime ? aws_lambda_function.aoss_cache_prime[0].arn : null
}

output "aoss_cache_prime_role_arn" {
  description = "ARN of the dedicated dev-only AOSS cache-prime Lambda role, or null when disabled."
  value       = var.enable_aoss_cache_prime ? var.aoss_cache_prime_role_arn : null
}

output "chat_function_invoke_arn" {
  description = "Invoke ARN of the chat handler Lambda function (used by API Gateway AWS_PROXY integration)."
  value       = aws_lambda_function.chat.invoke_arn
}
