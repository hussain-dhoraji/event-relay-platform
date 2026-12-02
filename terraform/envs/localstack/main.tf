terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
  }
}

# $0 LocalStack provider configuration for CI and local testing
provider "aws" {
  region                      = "us-east-1"
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  s3_use_path_style           = true

  endpoints {
    ec2            = "http://localhost:4566"
    iam            = "http://localhost:4566"
    s3             = "http://localhost:4566"
    secretsmanager = "http://localhost:4566"
    sqs            = "http://localhost:4566"
    sts            = "http://localhost:4566"
  }
}

module "platform" {
  source          = "../../modules/platform"
  environment     = "localstack"
  vpc_cidr        = "10.20.0.0/16"
  enable_multi_az = false
}

output "vpc_id" {
  value = module.platform.vpc_id
}

output "dlq_url" {
  value = module.platform.dlq_url
}
