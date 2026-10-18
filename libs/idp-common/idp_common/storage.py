"""Object storage abstraction (claim-check pattern for attachments).

Backends: ``fs`` (local volume) and ``s3`` (MinIO / any S3). URIs look like
``fs://bucket/key`` or ``s3://bucket/key``. Objects can be encrypted at rest with
AES-256-GCM when ``STORAGE_ENCRYPTION_KEY`` (base64, 32 bytes) is configured (NFR-004).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"IDPENC1"


class ObjectStore:
    def __init__(self, backend: str, fs_root: str = "/data/objects", bucket: str = "uaq-idp", s3: dict | None = None,
                 encryption_key: str | None = None) -> None:
        self.backend = backend
        self.bucket = bucket
        self.fs_root = Path(fs_root)
        self._aes = AESGCM(base64.b64decode(encryption_key)) if encryption_key else None
        self._s3 = None
        if backend == "s3":
            from minio import Minio  # type: ignore

            s3 = s3 or {}
            self._s3 = Minio(s3["endpoint"], access_key=s3["access_key"], secret_key=s3["secret_key"], secure=s3.get("secure", False))
            if not self._s3.bucket_exists(bucket):
                self._s3.make_bucket(bucket)
        else:
            (self.fs_root / bucket).mkdir(parents=True, exist_ok=True)

    def _enc(self, data: bytes) -> bytes:
        if not self._aes:
            return data
        nonce = os.urandom(12)
        return MAGIC + nonce + self._aes.encrypt(nonce, data, None)

    def _dec(self, data: bytes) -> bytes:
        if data.startswith(MAGIC):
            if not self._aes:
                raise RuntimeError("object is encrypted but no STORAGE_ENCRYPTION_KEY configured")
            nonce = data[len(MAGIC) : len(MAGIC) + 12]
            return self._aes.decrypt(nonce, data[len(MAGIC) + 12 :], None)
        return data

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        payload = self._enc(data)
        if self._s3 is not None:
            await asyncio.to_thread(self._s3.put_object, self.bucket, key, io.BytesIO(payload), len(payload), content_type=content_type)
            return f"s3://{self.bucket}/{key}"
        p = self.fs_root / self.bucket / key
        p.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(p.write_bytes, payload)
        return f"fs://{self.bucket}/{key}"

    async def get(self, uri: str) -> bytes:
        scheme, _, rest = uri.partition("://")
        bucket, _, key = rest.partition("/")
        if scheme == "s3":
            if self._s3 is None:
                raise RuntimeError("s3 backend not configured")

            def _read() -> bytes:
                r = self._s3.get_object(bucket, key)
                try:
                    return r.read()
                finally:
                    r.close()
                    r.release_conn()

            return self._dec(await asyncio.to_thread(_read))
        if scheme == "fs":
            return self._dec(await asyncio.to_thread((self.fs_root / bucket / key).read_bytes))
        if scheme == "file":
            return await asyncio.to_thread(Path(rest if rest.startswith("/") else "/" + rest).read_bytes)
        raise ValueError(f"unsupported storage uri: {uri}")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
