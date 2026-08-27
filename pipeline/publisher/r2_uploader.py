"""Cloudflare R2 (S3-compatible) 업로드.

썸네일 + sitemap.xml 업로드에 사용.
boto3 S3 client 로 R2 endpoint 에 직접 PUT.

CLI:
  python -m pipeline.publisher.r2_uploader /tmp/t.jpg --key thumbnails/test.jpg
"""

from __future__ import annotations

import argparse
import logging
import mimetypes
import sys
from pathlib import Path

import boto3
from botocore.config import Config

from pipeline.config import (
    R2_ACCESS_KEY,
    R2_BUCKET,
    R2_ENDPOINT,
    R2_PUBLIC_BASE,
    R2_SECRET,
)

log = logging.getLogger("pipeline.publisher.r2_uploader")


_s3 = None


def _client():
    global _s3
    if _s3 is None:
        if not (R2_ENDPOINT and R2_ACCESS_KEY and R2_SECRET):
            raise RuntimeError(
                "R2 credentials missing. Set R2_ACCOUNT_ID / R2_ACCESS_KEY / R2_SECRET in .env"
            )
        _s3 = boto3.client(
            "s3",
            endpoint_url=R2_ENDPOINT,
            aws_access_key_id=R2_ACCESS_KEY,
            aws_secret_access_key=R2_SECRET,
            region_name="auto",
            config=Config(signature_version="s3v4"),
        )
    return _s3


def upload_file(local_path: Path, key: str, content_type: str | None = None) -> str:
    """파일 업로드 → 공개 URL 반환."""
    if content_type is None:
        content_type, _ = mimetypes.guess_type(str(local_path))
        if not content_type:
            content_type = "application/octet-stream"

    s3 = _client()
    s3.upload_file(
        str(local_path),
        R2_BUCKET,
        key,
        ExtraArgs={"ContentType": content_type, "CacheControl": "public, max-age=31536000"},
    )
    url = public_url(key)
    log.info("r2 upload ok: %s → %s", key, url)
    return url


def upload_bytes(data: bytes, key: str, content_type: str) -> str:
    """바이트 직접 업로드 → 공개 URL 반환 (sitemap.xml 등)."""
    s3 = _client()
    s3.put_object(
        Bucket=R2_BUCKET,
        Key=key,
        Body=data,
        ContentType=content_type,
        CacheControl="public, max-age=300",  # sitemap 은 짧게
    )
    url = public_url(key)
    log.info("r2 upload ok (bytes): %s → %s", key, url)
    return url


def public_url(key: str) -> str:
    """R2 공개 URL — R2_PUBLIC_BASE 가 설정되어 있으면 그걸 사용."""
    if R2_PUBLIC_BASE:
        return f"{R2_PUBLIC_BASE.rstrip('/')}/{key.lstrip('/')}"
    # fallback: r2.dev URL (버킷 public 활성화 필요)
    return f"https://{R2_BUCKET}.r2.dev/{key.lstrip('/')}"


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("file", type=Path)
    p.add_argument("--key", required=True)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    print(upload_file(args.file, args.key))
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
