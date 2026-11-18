variable "aws_region" {
  description = "AWS region for the Terraform state resources."
  type        = string
  default     = "us-east-1"
}

variable "state_bucket_name" {
  description = "Name of the S3 bucket used for Terraform remote state."
  type        = string
  default     = "strands-rag-tfstate"
}

variable "lock_table_name" {
  description = "Name of the DynamoDB table used for Terraform state locking."
  type        = string
  default     = "strands-rag-tflock"
}
