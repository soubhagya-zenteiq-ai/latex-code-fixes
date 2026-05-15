"""
# app/infra/clients/storage_client.py

Unified object-storage client with automatic backend selection.

LOGIC:
    - ENVIRONMENT == "production"  →  Google Cloud Storage (GCS)
    - ENVIRONMENT == "development" →  MinIO (S3-compatible, runs locally via Docker)

This means developers never need a GCP account or service-account JSON to run
the service locally — just `docker compose up` and MinIO is ready.

EXAMPLE USAGE:
    storage = StorageClient()
    await storage.connect()

    path = await storage.upload_from_string(
        content="\\documentclass{beamer}...",
        destination_blob_name="user1/course1/concepts/c1/c1.tex",
        content_type="application/x-tex",
    )
    # In dev  → "minio://my-bucket/user1/.../c1.tex"
    # In prod → "gs://my-bucket/user1/.../c1.tex"
"""

from __future__ import annotations

import io
from typing import Optional

from lib.utils.logger import logger

from app.core.config import settings


class StorageClient:
    """
    Facade that wraps either MinIO (dev) or GCS (prod).
    All callers use the same interface regardless of the backend.
    """

    def __init__(self):
        self._backend = None  # set in connect()
        self._mode: str = "uninitialized"
        self._bucket_name: str = ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """
        Selects and initialises the correct storage backend based on ENVIRONMENT.
        """
        if settings.ENVIRONMENT == "production":
            await self._connect_gcs()
        else:
            await self._connect_minio()

    async def _connect_minio(self) -> None:
        """Connect to a local MinIO instance using aioboto3 (async S3 SDK)."""
        try:
            import aioboto3
        except ImportError:
            raise RuntimeError(
                "aioboto3 is required for MinIO (dev) mode. "
                "Run: uv add aioboto3"
            )

        self._session = aioboto3.Session()
        self._bucket_name = settings.MINIO_BUCKET_NAME
        self._endpoint = f"http://{settings.MINIO_ENDPOINT}"
        self._access_key = settings.MINIO_ACCESS_KEY
        self._secret_key = settings.MINIO_SECRET_KEY
        self._mode = "minio"

        # Ensure the bucket exists (MinIO auto-creates on first use if you have rights)
        async with self._get_s3() as s3:
            try:
                await s3.head_bucket(Bucket=self._bucket_name)
            except Exception:
                await s3.create_bucket(Bucket=self._bucket_name)
                logger.info(f"MinIO bucket '{self._bucket_name}' created")

        logger.info(
            f"✅ Storage → MinIO at {self._endpoint} | bucket={self._bucket_name}"
        )

    async def _connect_gcs(self) -> None:
        """Connect to Google Cloud Storage (production path)."""
        # Lazy import so local dev doesn't need google-cloud-storage installed
        from app.infra.clients.gcs_client import GCSClient

        self._backend = GCSClient()
        await self._backend.connect()
        self._bucket_name = settings.GCP_BUCKET_NAME
        self._mode = "gcs"
        logger.info(f"✅ Storage → GCS | bucket={self._bucket_name}")

    async def close(self) -> None:
        """Gracefully closes the storage connection."""
        if self._mode == "gcs" and self._backend:
            await self._backend.close()
        # MinIO (aioboto3) is context-managed per call; nothing to close globally
        logger.info(f"Storage client ({self._mode}) closed")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_s3(self):
        """Returns an async context manager for an aioboto3 S3 client."""
        return self._session.client(
            "s3",
            endpoint_url=self._endpoint,
            aws_access_key_id=self._access_key,
            aws_secret_access_key=self._secret_key,
        )

    def _make_path(self, blob_name: str) -> str:
        """Returns a human-readable storage path for logging/return values."""
        if self._mode == "minio":
            return f"minio://{self._bucket_name}/{blob_name}"
        return f"gs://{self._bucket_name}/{blob_name}"

    # ------------------------------------------------------------------
    # Public API (same interface for both backends)
    # ------------------------------------------------------------------

    async def upload_from_string(
        self,
        content: str | bytes,
        destination_blob_name: str,
        content_type: Optional[str] = None,
    ) -> str:
        """
        Uploads text or bytes directly from memory.

        Returns:
            str: A storage path string (e.g. 'gs://...' or 'minio://...').
        """
        if self._mode == "gcs":
            return await self._backend.upload_from_string(
                content=content,
                destination_blob_name=destination_blob_name,
                content_type=content_type,
            )

        # MinIO path
        if isinstance(content, str):
            content = content.encode("utf-8")

        async with self._get_s3() as s3:
            await s3.put_object(
                Bucket=self._bucket_name,
                Key=destination_blob_name,
                Body=content,
                ContentType=content_type or "application/octet-stream",
            )
        path = self._make_path(destination_blob_name)
        logger.debug(f"Uploaded → {path}")
        return path

    async def upload_from_file(
        self,
        file_obj,
        destination_blob_name: str,
        content_type: Optional[str] = None,
    ) -> str:
        """Uploads content from an open file-like object."""
        if self._mode == "gcs":
            return await self._backend.upload_from_file(
                file_obj=file_obj,
                destination_blob_name=destination_blob_name,
                content_type=content_type,
            )

        async with self._get_s3() as s3:
            await s3.upload_fileobj(
                file_obj,
                self._bucket_name,
                destination_blob_name,
                ExtraArgs={"ContentType": content_type or "application/octet-stream"},
            )
        return self._make_path(destination_blob_name)

    def file_exists(self, blob_name: str) -> bool:
        """Synchronous existence check (best-effort; use only in non-critical paths)."""
        if self._mode == "gcs":
            return self._backend.file_exists(blob_name)
        # For MinIO we skip existence check in this sync helper
        return False

    async def health(self) -> str:
        """Returns 'connected' or 'disconnected'."""
        try:
            if self._mode == "gcs":
                result = self._backend.health_check()
                return "connected" if result.get("healthy") else "disconnected"
            # MinIO: quick head-bucket ping
            async with self._get_s3() as s3:
                await s3.head_bucket(Bucket=self._bucket_name)
            return "connected"
        except Exception as e:
            logger.warning(f"Storage health check failed: {e}")
            return "disconnected"
