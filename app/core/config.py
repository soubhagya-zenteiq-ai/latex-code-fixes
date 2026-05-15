"""
Progress tracking configuration and constants
"""

import os
from typing import Literal, Optional

from lib.core.config import Settings as BaseSettings
from pydantic import Field


class AppConfig(BaseSettings):
    """Redis key patterns and TTL configurations for progress tracking"""

    API_V1_STR: str = "/api/v1"

    GCP_PROJECT_ID: str = Field(
        default="ziq-skolarx-476008", description="This refers to the GCP Project ID"
    )

    # Optional — only required for local development
    GCP_CONFIGURATION: Optional[str] = Field(
        default=os.getenv("GCP_CONFIGURATION", None),
        description="Path to GCP service account JSON. Only used in local development.",
    )

    GCP_BUCKET_NAME: str = os.getenv("GCP_BUCKET_NAME")
    NVIDIA_API_KEY: str = os.getenv("NVIDIA_API_KEY")

    MINIO_ENDPOINT: str = os.getenv("MINIO_ENDPOINT", "localhost:9000")
    MINIO_ACCESS_KEY: str = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
    MINIO_SECRET_KEY: str = os.getenv("MINIO_SECRET_KEY", "minioadmin")
    MINIO_BUCKET_NAME: str = os.getenv("MINIO_BUCKET_NAME", "latex-dev-bucket")

    # Kafka settings
    KAFKA_BOOTSTRAP_SERVERS: str = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
    KAFKA_CONSUMER_GROUP: str = os.getenv("KAFKA_CONSUMER_GROUP", "latex-generator-workers")
    KAFKA_CONCEPT_TOPIC: str = os.getenv("KAFKA_CONCEPT_TOPIC", "latex.requested")
    KAFKA_PROCESSED_TOPIC: str = os.getenv("KAFKA_PROCESSED_TOPIC", "latex.completed")
    KAFKA_RETRY_TOPIC: str = os.getenv("KAFKA_RETRY_TOPIC", "latex.retry")
    KAFKA_DLQ_TOPIC: str = os.getenv("KAFKA_DLQ_TOPIC", "latex.dlq")

    # Database settings
    MONGODB_URI: str = os.getenv("MONGODB_URI", "mongodb://localhost:27017/")
    MONGO_DB_NAME: str = os.getenv("MONGODB_DATABASE", "latex_platform_db")

    # Redis settings
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    ENVIRONMENT_LOCAL: bool = Field(
        default=os.getenv("ENVIRONMENT_LOCAL", "false").lower() == "true",
        description="Flag to determine if running in local mode",
    )
    ENVIRONMENT: Literal["development", "staging", "production"] = Field(
        default="development",
        description="Application environment",
    )

    @property
    def is_local(self) -> bool:
        return self.ENVIRONMENT == "development"

    @property
    def use_adc(self) -> bool:
        """Use Application Default Credentials (Workload Identity) in non-local envs"""
        return self.ENVIRONMENT in ("staging", "production")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = AppConfig()