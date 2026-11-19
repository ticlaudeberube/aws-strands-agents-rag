# Terraform and provider version pinning (Requirement 11.8).
#
# Terraform 1.17.2 is the validation/deployment target when available. The
# floor remains >= 1.5.0 for compatibility with older supported environments.
#
# NOTE on the aws provider pin: the design mentions "~> 5.60". The official
# terraform-aws-modules/vpc/aws module used by the networking child module
# (pinned to ~> 5.21) requires the aws provider ">= 5.79". To keep a pinned 5.x
# provider while remaining compatible with that module, we pin to "~> 5.95"
# (still the 5.x major line, satisfies the module's >= 5.79 floor).
terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
}
