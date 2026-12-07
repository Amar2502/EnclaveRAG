"""Object storage wrapper supporting Neon S3-compatible buckets with local disk fallback."""

import asyncio
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import settings


class StorageBackend:
    """Async-friendly storage abstraction for raw enterprise documents."""

    def __init__(self) -> None:
        self._use_s3 = bool(
            settings.AWS_ENDPOINT_URL_S3
            and settings.AWS_ACCESS_KEY_ID
            and settings.AWS_SECRET_ACCESS_KEY
            and settings.S3_BUCKET
        )
        self._local_root = Path(settings.STORAGE_DIR).resolve()
        self._s3_client: Any = None

        if self._use_s3:
            import boto3
            from botocore.config import Config

            self._s3_client = boto3.client(
                "s3",
                endpoint_url=settings.AWS_ENDPOINT_URL_S3,
                aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
                aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
                region_name=settings.AWS_REGION or "us-east-1",
                config=Config(signature_version="s3v4"),
            )
        else:
            self._local_root.mkdir(parents=True, exist_ok=True)

    @property
    def is_s3(self) -> bool:
        return self._use_s3

    def _local_path(self, key: str) -> Path:
        target = (self._local_root / key).resolve()
        if not target.is_relative_to(self._local_root):
            raise ValueError("Invalid storage key path traversal attempt.")
        return target

    async def upload_bytes(self, key: str, data: bytes, content_type: str) -> None:
        """Store raw file bytes in Neon S3 or local fallback storage."""
        if self._use_s3:
            await asyncio.to_thread(
                self._s3_client.put_object,
                Bucket=settings.S3_BUCKET,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
            return

        path = self._local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)

    async def read_bytes(self, key: str) -> bytes:
        """Read raw file bytes from Neon S3 or local storage."""
        if self._use_s3:
            response = await asyncio.to_thread(
                self._s3_client.get_object,
                Bucket=settings.S3_BUCKET,
                Key=key,
            )
            return await asyncio.to_thread(response["Body"].read)

        path = self._local_path(key)
        return await asyncio.to_thread(path.read_bytes)

    async def generate_presigned_url(
        self, key: str, *, expires_seconds: int = 60
    ) -> str | None:
        """Generate a short-lived signed read URL when S3 storage is active."""
        if not self._use_s3:
            return None
        return await asyncio.to_thread(
            self._s3_client.generate_presigned_url,
            "get_object",
            Params={"Bucket": settings.S3_BUCKET, "Key": key},
            ExpiresIn=expires_seconds,
        )

    async def delete_object(self, key: str) -> None:
        """Delete raw file bytes from Neon S3 or local storage."""
        if self._use_s3:
            await asyncio.to_thread(
                self._s3_client.delete_object,
                Bucket=settings.S3_BUCKET,
                Key=key,
            )
            return

        path = self._local_path(key)
        if path.exists():
            await asyncio.to_thread(path.unlink)


@lru_cache
def get_storage() -> StorageBackend:
    """Return a cached StorageBackend instance."""
    return StorageBackend()
