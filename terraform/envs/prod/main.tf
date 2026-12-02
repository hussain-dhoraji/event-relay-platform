terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
  }
  # Remote S3 state locking backend (configure bucket/table before prod apply)
  # backend "s3" {
  #   bucket         = "event-relay-terraform-state"
  #   key            = "prod/terraform.tfstate"
  #   region         = "us-east-1"
  #   dynamodb_table = "event-relay-terraform-locks"
  #   encrypt        = true
  # }
}

provider "aws" {
  region = "us-east-1"
}

module "platform" {
  source          = "../../modules/platform"
  environment     = "prod"
  vpc_cidr        = "10.40.0.0/16"
  enable_multi_az = true
}
