"""Object storage: local filesystem (development) or any S3 API such as the SeaweedFS S3 gateway (production).

Uploads are always staged on local disk first (resumable chunks), then moved into storage on completion.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol

from .config import get_settings

_SAFE_KEY = re.compile(r"^[A-Za-z0-9._\-/]+$")


def check_key(key: str) -> str:
    if not key or key.startswith("/") or ".." in key.split("/") or not _SAFE_KEY.match(key):
        raise ValueError(f"unsafe storage key: {key!r}")
    return key


class Storage(Protocol):
    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str: ...
    def put_file(self, key: str, path: Path, content_type: str | None = None, move: bool = False) -> str: ...
    def get_bytes(self, key: str) -> bytes: ...
    def open(self, key: str) -> BinaryIO: ...
    def local_path(self, key: str) -> Path: ...
    def exists(self, key: str) -> bool: ...
    def size(self, key: str) -> int: ...
    def delete(self, key: str) -> None: ...
    def delete_prefix(self, prefix: str) -> int: ...
    def presigned_url(self, key: str, ttl_s: int) -> str | None: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, key: str) -> Path:
        p = (self.root / check_key(key)).resolve()
        if self.root.resolve() not in p.parents and p != self.root.resolve():
            raise ValueError("key escapes storage root")
        return p

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
        p = self._p(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)
        return key

    def put_file(self, key: str, path: Path, content_type: str | None = None, move: bool = False) -> str:
        p = self._p(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        if move:
            shutil.move(str(path), p)
        else:
            shutil.copyfile(path, p)
        return key

    def get_bytes(self, key: str) -> bytes:
        return self._p(key).read_bytes()

    def open(self, key: str) -> BinaryIO:
        return self._p(key).open("rb")

    def local_path(self, key: str) -> Path:
        p = self._p(key)
        if not p.exists():
            raise FileNotFoundError(key)
        return p

    def exists(self, key: str) -> bool:
        return self._p(key).exists()

    def size(self, key: str) -> int:
        return self._p(key).stat().st_size

    def delete(self, key: str) -> None:
        p = self._p(key)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()

    def delete_prefix(self, prefix: str) -> int:
        p = self._p(prefix.rstrip("/"))
        if not p.exists():
            return 0
        n = sum(1 for _ in p.rglob("*") if _.is_file()) if p.is_dir() else 1
        self.delete(prefix.rstrip("/"))
        return n

    def presigned_url(self, key: str, ttl_s: int) -> str | None:
        return None


class S3Storage:
    def __init__(self) -> None:
        import boto3
        from botocore.config import Config

        s = get_settings()
        self.bucket = s.s3_bucket
        self.client = boto3.client(
            "s3", endpoint_url=s.s3_endpoint_url, aws_access_key_id=s.s3_access_key,
            aws_secret_access_key=s.s3_secret_key, region_name=s.s3_region,
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5}),
        )
        self.cache = s.data_dir / "s3cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except Exception:  # pragma: no cover - depends on the deployment
            self.client.create_bucket(Bucket=self.bucket)

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> str:
        extra = {"ContentType": content_type} if content_type else {}
        self.client.put_object(Bucket=self.bucket, Key=check_key(key), Body=data, **extra)
        return key

    def put_file(self, key: str, path: Path, content_type: str | None = None, move: bool = False) -> str:
        extra = {"ExtraArgs": {"ContentType": content_type}} if content_type else {}
        self.client.upload_file(str(path), self.bucket, check_key(key), **extra)
        if move:
            path.unlink(missing_ok=True)
        return key

    def get_bytes(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=check_key(key))["Body"].read()

    def open(self, key: str) -> BinaryIO:
        return self.local_path(key).open("rb")

    def local_path(self, key: str) -> Path:
        from botocore.exceptions import ClientError

        p = self.cache / check_key(key)
        if p.exists():
            try:
                os.utime(p)  # mark as recently used for the LRU eviction
            except OSError:
                pass
            return p
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent)
        os.close(fd)
        try:
            self.client.download_file(self.bucket, key, tmp)
        except ClientError as e:
            Path(tmp).unlink(missing_ok=True)
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                raise FileNotFoundError(key) from None
            raise
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        os.replace(tmp, p)
        self._evict(keep=p)
        return p

    def _evict(self, keep: Path) -> None:
        """Keep the read cache under ``SDT_S3_CACHE_MAX_GB`` by deleting the least recently used files."""
        limit = int(get_settings().s3_cache_max_gb * 1024**3)
        files = []
        total = 0
        for f in self.cache.rglob("*"):
            try:
                if f.is_file():
                    st = f.stat()
                    files.append((st.st_mtime, st.st_size, f))
                    total += st.st_size
            except OSError:
                continue
        if total <= limit:
            return
        for _, size, f in sorted(files):
            if f == keep:
                continue
            try:
                f.unlink()
                total -= size
            except OSError:
                continue
            if total <= limit:
                break

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=check_key(key))
            return True
        except Exception:
            return False

    def size(self, key: str) -> int:
        return int(self.client.head_object(Bucket=self.bucket, Key=check_key(key))["ContentLength"])

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=check_key(key))
        (self.cache / key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> int:
        n = 0
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=check_key(prefix)):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})
                n += len(objs)
        shutil.rmtree(self.cache / prefix, ignore_errors=True)
        return n

    def presigned_url(self, key: str, ttl_s: int) -> str | None:
        return self.client.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key},
                                                  ExpiresIn=ttl_s)


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "s3":
        return S3Storage()
    return LocalStorage(s.data_dir / "objects")


def staging_dir(*parts: str) -> Path:
    p = get_settings().data_dir.joinpath("staging", *[check_key(x) for x in parts])
    p.mkdir(parents=True, exist_ok=True)
    return p


def file_url(key: str, ttl_s: int | None = None) -> str:
    """URL a browser can fetch without auth headers (signed API route, or a presigned S3 URL)."""
    from .security import sign_file_key

    s = get_settings()
    ttl = ttl_s or s.file_url_ttl_s
    direct = get_storage().presigned_url(key, ttl)
    if direct:
        return direct
    exp, sig = sign_file_key(key, ttl)
    return f"{s.public_base_url.rstrip('/')}/api/v1/files/{key}?exp={exp}&sig={sig}"
