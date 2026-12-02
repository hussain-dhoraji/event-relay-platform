variable "environment" {
  type        = string
  description = "Deployment environment name (localstack, dev, prod)"
}

variable "vpc_cidr" {
  type        = string
  default     = "10.20.0.0/16"
  description = "CIDR block for the platform VPC"
}

variable "enable_multi_az" {
  type        = bool
  default     = false
  description = "Enable Multi-AZ for production workloads"
}
