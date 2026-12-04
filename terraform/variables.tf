variable "environment" {
  type        = string
  description = "An environment namespace for the infrastructure."
}

variable "region" {
  default     = "us-east-1"
  type        = string
  description = "Default AWS Region."
}

variable "log_level" {
  type    = string
  default = "Log level for tile service app."
}

variable "container_name" {
  default     = "gfw-tile-cache"
  type        = string
  description = "Description of tile service app container image."
}

variable "container_port" {
  default     = 80
  type        = number
  description = "Port tile cache app will listen on."
}

variable "desired_count" {
  type        = number
  description = "Initial number of service instances to launch."
}

variable "log_retention" {
  default     = 30
  type        = number
  description = "Time in days to keep logs."
}

variable "git_sha" {
  type        = string
  description = "Git SHA to use to tag image."
}

variable "tile_cache_url" {
  type        = string
  description = "URL of tile cache."
}

variable "auto_scaling_min_capacity" {
  type        = number
  description = "Minimum number of tasks to keep when scaling down."
}

variable "auto_scaling_max_capacity" {
  type        = number
  description = "Minimum number of tasks to deploy when scaling up."
}

variable "fargate_cpu" {
  default     = 1024
  type        = number
  description = "vCPU for service."
}
variable "fargate_memory" {
  default     = 2048
  type        = number
  description = "Memory for service in MB."
}
variable "auto_scaling_cooldown" {
  default     = 300
  type        = number
  description = "Time in seconds to pass before scaling up or down again."
}
variable "auto_scaling_max_cpu_util" {
  default     = 50
  type        = number
  description = "CPU usage percentage which will trigger autoscaling event."
}

variable "lambda_edge_runtime" {
  description = "Runtime name and version (example: python3.10) for Lambda Edge"
  type        = string
  default     = "python3.10"
}

variable "lambda_runtime" {
  description = "Runtime name and version (example: python3.10)"
  type        = string
  default     = "python3.10"
}

variable "newrelic_license_key_secret" {
  type        = string
  description = "New Relic license key secret name"
  default = "newrelic/license_key"
}

variable "planet_integrated_alerts_url_secret" {
  type        = string
  description = "Name of the secret holding the base URL of the WMTS service serving Planet imagery masked to integrated alerts"
  default = "planet/integrated_alerts_url"
}

variable "planet_api_key_secret" {
  type        = string
  description = "Name of the secret holding a Planet API key able to read tile usage reports for the subscription"
  default = "planet/api_key"
}

variable "data_lake_bucket_name" {
  description = "Data Lake S3 bucket name"
  default = ""
}

variable "force_delete_ecr_repos" {
  type = bool
  description = "Whether or not to delete non-empty ECR repos"
  default = false
}

variable "viirs_alerts_table_bucket_arn" {
  type        = string
  default     = "arn:aws:s3tables:us-east-1:084375562450:bucket/lcl-tables"
  description = "S3 Tables bucket in the zeno account holding the VIIRS fire alerts table read by the datashader VIIRS tiles."
}
