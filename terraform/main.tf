terraform {
  backend "s3" {
    region  = "us-east-1"
    key     = "wri__gfw_fire-vector-tiles.tfstate"
    encrypt = true
  }
}

locals {
  name_suffix     = terraform.workspace == "default" ? "" : "-${terraform.workspace}"
  bucket_suffix   = var.environment == "production" ? "" : "-${var.environment}"
  tags            = local.core.tags
  project         = "gfw-tile-cache"
  container_tag   = substr(var.git_sha, 0, 7)
  tile_cache_url  = "https://${var.tile_cache_url}"
  data_lake_bucket_name = var.data_lake_bucket_name == "" ? local.core.data_lake_bucket_name : var.data_lake_bucket_name
}

# Docker file for FastAPI app
module "container_registry" {
  source       = "git::https://github.com/wri/gfw-terraform-modules.git//terraform/modules/container_registry?ref=v0.4.2.13"
  image_name   = lower("${local.project}${local.name_suffix}")
  root_dir     = "../${path.root}"
  tag          = local.container_tag
  force_delete = var.force_delete_ecr_repos
}

module "orchestration" {
  source                       = "git::https://github.com/wri/gfw-terraform-modules.git//terraform/modules/fargate_autoscaling?ref=v0.4.2.13"
  project                      = local.project
  name_suffix                  = local.name_suffix
  tags                         = local.tags
  vpc_id                       = local.core.vpc_id
  private_subnet_ids           = local.core.private_subnet_ids
  public_subnet_ids            = local.core.public_subnet_ids
  container_name               = var.container_name
  container_port               = var.container_port
  desired_count                = var.desired_count
  fargate_cpu                  = var.fargate_cpu
  fargate_memory               = var.fargate_memory
  auto_scaling_cooldown        = var.auto_scaling_cooldown
  auto_scaling_max_capacity    = var.auto_scaling_max_capacity
  auto_scaling_max_cpu_util    = var.auto_scaling_max_cpu_util
  auto_scaling_min_capacity    = var.auto_scaling_min_capacity
  security_group_ids           = [local.core.postgresql_security_group_id]
  task_role_policies           = [
    module.lambda_raster_tiler.lambda_invoke_policy_arn,
    module.storage.s3_write_tiles_arn,
    "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess",
    aws_iam_policy.read_viirs_alerts_table.arn
  ]
  task_execution_role_policies = [
    local.core.postgresql_reader_secret_policy_arn,
    local.core.gfw_data_api_token_read_policy_arn,
    aws_iam_policy.read_new_relic_secret.arn,
    aws_iam_policy.read_planet_integrated_alerts_url_secret.arn,
    aws_iam_policy.read_planet_api_key_secret.arn
  ]
  container_definition         = data.template_file.container_definition.rendered
}

module "content_delivery_network" {
  source              = "./modules/content_delivery_network"
  bucket_domain_name  = module.storage.tiles_bucket_domain_name
  certificate_arn     = local.core.acm_certificate_arn
  environment         = var.environment
  name_suffix         = local.name_suffix
  project             = local.project
  tags                = local.tags
  website_endpoint    = module.storage.tiles_bucket_website_endpoint
  lambda_edge_runtime = var.lambda_edge_runtime
  tile_cache_app_url  = module.orchestration.lb_dns_name
  log_retention       = var.log_retention
  tile_cache_url      = var.tile_cache_url
}

module "storage" {
  source                             = "./modules/storage"
  bucket_suffix                      = "${local.bucket_suffix}${local.name_suffix}"
  name_suffix                        = local.name_suffix
  cloudfront_access_identity_iam_arn = module.content_delivery_network.cloudfront_access_identity_iam_arn
  environment                        = var.environment
  lambda_edge_cloudfront_arn         = module.content_delivery_network.lambda_edge_cloudfront_arn
  tags                               = local.tags
  project                            = local.project
}

module "lambda_raster_tiler" {
  source      = "./modules/lambda_raster_tiler"
  environment = var.environment
  lambda_layers = [
    local.lambda_layers.py310_numpy_1264_arn,
    local.lambda_layers.py310_pillow_950_arn,
    local.lambda_layers.py310_rasterio_143_arn,
    local.lambda_layers.py310_mercantile_121_arn
  ]
  lambda_runtime        = var.lambda_runtime
  log_level             = var.log_level
  project               = local.project
  source_dir            = "${path.root}/../lambdas/raster_tiler"
  tags                  = local.tags
  data_lake_bucket_name = local.data_lake_bucket_name
  tile_cache_url        = local.tile_cache_url
}

resource "aws_iam_policy" "read_new_relic_secret" {
  name = substr("${local.project}-read_new-relic_secret${local.name_suffix}", 0, 64)
  policy = data.aws_iam_policy_document.read_new_relic_lic.json
}

resource "aws_iam_policy" "read_planet_integrated_alerts_url_secret" {
  name = substr("${local.project}-read_planet_integrated_alerts_url${local.name_suffix}", 0, 64)
  policy = data.aws_iam_policy_document.read_planet_integrated_alerts_url.json
}

resource "aws_iam_policy" "read_planet_api_key_secret" {
  name = substr("${local.project}-read_planet_api_key${local.name_suffix}", 0, 64)
  policy = data.aws_iam_policy_document.read_planet_api_key.json
}

resource "aws_iam_policy" "read_viirs_alerts_table" {
  name   = substr("${local.project}-read_viirs_alerts_table${local.name_suffix}", 0, 64)
  policy = data.aws_iam_policy_document.read_viirs_alerts_table.json
}

module "ssm" {
  source      = "git::https://github.com/wri/gfw-terraform-modules.git//terraform/modules/ssm?ref=v0.4.2.13"
  environment = var.environment
  namespace   = "gfw-tile-cache"
  contract = {
    cloudfront_invalidation_policy_arn = module.content_delivery_network.cloudfront_invalidation_policy_arn
    ecs_update_service_policy_arn      = module.orchestration.ecs_update_service_policy_arn
    tile_cache_bucket                  = module.storage.tiles_bucket_name
    tile_cache_bucket_arn              = module.storage.tiles_bucket_arn
    tile_cache_bucket_write_policy_arn = module.storage.s3_write_tiles_arn
    tile_cache_cloudfront_id           = module.content_delivery_network.cloudfront_distribution_id
    tile_cache_url                     = local.tile_cache_url
    tile_cache_cluster                 = module.orchestration.ecs_cluster_name
    tile_cache_service                 = module.orchestration.ecs_service_name
  }
  lists = {}
  strings = {}
  secure_strings = {}
}
