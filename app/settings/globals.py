import json
from json import JSONDecodeError
from typing import Dict, Optional

from fastapi.logger import logger
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.datastructures import Secret

from ..models.pydantic.database import DatabaseURL

# NOTE: For non-local deployment, need to update dataset/version here until the terraform
# JSON decode issue preventing setting this env variable is resolved.
dist_alerts_forest_filters = {
    "tree_cover_loss": {"dataset": "umd_tree_cover_loss", "version": "v1.12"},
    "tree_cover_height": {"dataset": "umd_tree_cover_height_2020", "version": "v2022"},
    "tree_cover_density": {"dataset": "umd_tree_cover_density_2010", "version": "v1.6"},
}

carbon_flux_filters = {
    "tree_cover_density": {"dataset": "umd_tree_cover_density_2000", "version": "v1.8"},
    "tree_cover_gain_from_height": {"dataset": "umd_tree_cover_gain_from_height", "version": "v202206"},
    "mangrove_stock_2000": {"dataset": "jpl_mangrove_aboveground_biomass_stock_2000", "version": "v201902"},
    # This is assumed to be already masked out of the input dataset, so we don't
    # use this entry.  Just including it for documentation.
    # "pre_2000_plantations": {"dataset": "gfw_pre_2000_plantations", "version": "v20200724"}
}

tree_cover_loss_drivers_filters = {
    "tree_cover_loss": {"dataset": "umd_tree_cover_loss", "version": "v1.12"},
}

tree_cover_loss_filters = {
    "tree_cover_density": {"dataset": "umd_tree_cover_density_2000", "version": "v1.8"},
}

class Globals(BaseSettings):
    env: str = Field("dev", description="Environment name.")
    db_reader_secret: Optional[str] = Field(
        None,
        description="AWS Secret String. As of writing, Fargate doesn't support to fetch secrets by key. Only entire secret object can be obtained",
    )
    bucket: Optional[str] = Field("gfw-tiles-dev", description="Tile Cache bucket name")
    reader_username: Optional[str] = Field(
        None,
        validation_alias="DB_USER_RO",
        description="DB user name. Will be ignored if DB_READER_SECRET is set.",
    )
    reader_password: Optional[Secret] = Field(
        None,
        validation_alias="DB_PASSWORD_RO",
        description="DB password. Will be ignored if DB_READER_SECRET is set.",
    )
    reader_host: Optional[str] = Field(
        None,
        validation_alias="DB_HOST_RO",
        description="DB host name. Will be ignored if DB_READER_SECRET is set.",
    )
    reader_port: Optional[int] = Field(
        None,
        validation_alias="DB_PORT_RO",
        description="DB port number. Will be ignored if DB_READER_SECRET is set.",
    )
    reader_dbname: Optional[str] = Field(
        None,
        validation_alias="DATABASE_RO",
        description="DB database name. Will be ignored if DB_READER_SECRET is set.",
    )
    database_config: Optional[DatabaseURL] = Field(
        None, description="Database URL. Will be set by validator"
    )
    aws_region: str = Field("us-east-1", description="AWS region")
    aws_endpoint_uri: Optional[str] = Field(
        None, description="AWS service endpoint URL"
    )
    lambda_host: Optional[str] = Field(None, description="AWS Lamdba host URL")
    tile_cache_url: Optional[str] = Field(None, description="Tile Cache URL")
    sql_request_timeout: int = Field(
        58000, description="SQL timeout time (server side)"
    )
    raster_tiler_lambda_name: Optional[str] = Field(
        None, description="Name of Raster Tiler Lambda function"
    )
    httpx_timeout: int = Field(
        30, description="Timeout for HTTPX requests used for async lambda calls."
    )
    token: Optional[str] = Field(
        None,
        validation_alias="TOKEN_SECRET",
        description="GFW Data API token for service account.",
    )
    api_key_name: str = Field("x-api-key", description="Header key name for API key.")
    planet_integrated_alerts_url: Optional[str] = Field(
        None,
        description="Base URL of the WMTS service serving Planet imagery masked to integrated alerts. "
        "Set per environment; the endpoint is unavailable without it.",
    )
    viirs_alerts_warehouse: Optional[str] = Field(
        None,
        description="ARN of the S3 Tables bucket (in the zeno AWS account) holding "
        "the VIIRS fire alerts Iceberg table served by the datashader VIIRS tiles. "
        "Set by Terraform; the datashader VIIRS routes are unavailable without it.",
    )
    viirs_alerts_table: str = Field(
        "alerts.viirs_fire_alerts",
        description="The VIIRS fire alerts Iceberg table, as namespace.table.",
    )
    viirs_alerts_days: int = Field(
        365, description="How many days of VIIRS alerts the datashader tiles hold."
    )
    viirs_points_refresh_seconds: int = Field(
        3600,
        description="Seconds between checks of the VIIRS alerts table for new "
        "alerts.",
    )
    viirs_points_cache_dir: str = Field(
        "/tmp/viirs_points",
        description="Local directory for the VIIRS alert arrays shared by all "
        "server processes on a machine.",
    )

    planet_api_key: Optional[Secret] = Field(
        None,
        description="Planet API key entitled to the subscription, used to read its tile "
        "usage reports. Quota monitoring is off without it.",
    )

    dist_alerts_forest_filters: Dict = Field(
        dist_alerts_forest_filters,
        description="Datasets that are used as forest filters for DIST alerts",
    )
    carbon_flux_filters: Dict = Field(
        carbon_flux_filters,
        description="Datasets that are used as filters for carbon gross emissions"
    )
    tree_cover_loss_drivers_filters: Dict = Field(
        tree_cover_loss_drivers_filters,
        description="Datasets that are used as filters for tree cover loss drivers"
    )

    tree_cover_loss_filters: Dict = Field(
        tree_cover_loss_filters,
        description= "Tree cover density thresholding for TCL"
    )

    @field_validator("token", mode="before")
    def get_token(cls, v: Optional[str]) -> Optional[str]:
        if v:
            try:
                return json.loads(v)["token"]
            except (JSONDecodeError, KeyError):
                logger.error(
                    "Could not extract token from token secret. Set token to None."
                )
        return None

    @field_validator("planet_api_key", mode="before")
    def hide_planet_api_key(cls, v: Optional[str]) -> Optional[Secret]:
        """Wrap the key before validation, which would otherwise echo it in the error."""
        if v:
            return Secret(v)
        return v

    @field_validator("reader_password", mode="before")
    def hide_password(cls, v: Optional[str]) -> Optional[Secret]:
        if v:
            return Secret(v)
        else:
            return v

    @field_validator("database_config", mode="before")
    def set_database_config(cls, v, values, **kwarg) -> DatabaseURL:
        input = values.data
        db_reader_secret = values.data.get("db_reader_secret")
        if db_reader_secret:
            secret = json.loads(db_reader_secret)
            v = DatabaseURL(
                drivername="asyncpg",
                username=secret["username"],
                password=secret["password"],
                host=secret["host"],
                port=secret["port"],
                database=secret["dbname"],
            )
        else:
            v = DatabaseURL(
                drivername="asyncpg",
                username=input.get("reader_username"),
                password=input.get("reader_password"),
                host=input.get("reader_host"),
                port=input.get("reader_port"),
                database=input.get("reader_dbname"),
            )
        return v

    @field_validator("lambda_host", mode="before")
    def set_lambda_host(cls, v, values, **kwargs) -> str:
        input = values.data
        aws_endpoint_uri = input.get("aws_endpoint_uri")
        if aws_endpoint_uri:
            v = aws_endpoint_uri
        else:
            aws_region = input.get("aws_region")
            v = f"https://lambda.{aws_region}.amazonaws.com"
        return v

    @field_validator("dist_alerts_forest_filters", mode="before")
    def parse_dist_alerts_forest_filters(cls, v: str | Dict) -> Dict:
        if isinstance(v, dict):
            return v
        try:
            return json.loads(v)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON for dist_alerts_forest_filters: {e}")

    model_config = SettingsConfigDict(case_sensitive=False, validate_assignment=True)


GLOBALS = Globals()
