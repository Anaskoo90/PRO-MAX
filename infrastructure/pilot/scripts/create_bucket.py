"""Create the pilot's S3 bucket in MinIO over HTTPS (certificate checked), if it is missing.

Runs through app-env.sh, so it uses the same endpoint, credentials and CA bundle as the API.
Prints no credential.
"""

from __future__ import annotations

import asyncio
import os
import sys

import aioboto3
from botocore.exceptions import ClientError


async def main() -> int:
    bucket = os.environ["S3_BUCKET"]
    session = aioboto3.Session()
    last_error = ""
    for _ in range(30):
        try:
            async with session.client(
                "s3",
                endpoint_url=os.environ["S3_ENDPOINT_URL"],
                region_name=os.environ.get("S3_REGION", "us-east-1"),
                aws_access_key_id=os.environ["S3_ACCESS_KEY"],
                aws_secret_access_key=os.environ["S3_SECRET_KEY"],
            ) as client:
                try:
                    await client.head_bucket(Bucket=bucket)
                    print(f"minio-init: bucket '{bucket}' already exists")
                except ClientError:
                    await client.create_bucket(Bucket=bucket)
                    print(f"minio-init: created bucket '{bucket}'")
                return 0
        except Exception as error:  # noqa: BLE001 - retried; only the type is shown
            last_error = type(error).__name__
        await asyncio.sleep(2)
    print(f"minio-init: could not reach MinIO over HTTPS ({last_error})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
