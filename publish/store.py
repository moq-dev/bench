"""An R2 bucket where a run is written once and only latest.json ever changes."""

import base64
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ENDPOINT = "https://dd618f5dbd5da77b8296f1613c301f5c.r2.cloudflarestorage.com"
BUCKET = "bench-moq-dev"
TYPES = {".json": "application/json", ".jsonl": "application/x-ndjson", ".toml": "application/toml", ".mp4": "video/mp4",
         ".wav": "audio/wav", ".svg": "image/svg+xml", ".md": "text/markdown; charset=utf-8"}
IMMUTABLE = "public, max-age=31536000, immutable"
UPLOADS = 16


class Bucket:
    """Every write is conditional, so the server refuses an overwrite even from a racing publisher."""

    def __init__(self, endpoint=ENDPOINT, name=BUCKET):
        self.name = name
        self.client = boto3.client(
            "s3", endpoint_url=endpoint, region_name="auto",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
            # Content-MD5 already guards each body, and R2 documents no x-amz-checksum header for PutObject.
            config=Config(retries=dict(mode="standard", max_attempts=8), max_pool_connections=UPLOADS,
                          request_checksum_calculation="when_required", response_checksum_validation="when_required"))

    def _put(self, key: str, body: bytes, cache: str, **condition):
        self.client.put_object(
            Bucket=self.name, Key=key, Body=body, ContentMD5=base64.b64encode(hashlib.md5(body).digest()).decode(),
            ContentType=TYPES[Path(key).suffix], CacheControl=cache, **condition)

    def create(self, key: str, body: bytes):
        """Write an object that must not exist yet. The same bytes may arrive twice, after a lost reply or a retry."""
        try:
            self._put(key, body, IMMUTABLE, IfNoneMatch="*")
        except ClientError as error:
            # A bucket lock refuses first, before R2 looks at the condition.
            if status(error) != 412 and error.response["Error"]["Code"] != "ObjectLockedByBucketPolicy":
                raise
            held = self.client.head_object(Bucket=self.name, Key=key)["ETag"].strip('"')
            if held != hashlib.md5(body).hexdigest():
                raise FileExistsError(f"{key} is already published with other contents") from error

    def read(self, key: str) -> tuple[dict | None, str | None]:
        """Return a JSON object and its version, or nothing if it does not exist."""
        try:
            found = self.client.get_object(Bucket=self.name, Key=key)
        except ClientError as error:
            if status(error) == 404:
                return None, None
            raise
        return json.loads(found["Body"].read()), found["ETag"]

    def replace(self, key: str, value: dict, version: str | None):
        """Update a pointer only if nobody changed it since `version` was read."""
        condition = dict(IfMatch=version) if version else dict(IfNoneMatch="*")
        self._put(key, encode(value), "public, max-age=60", **condition)

    def create_all(self, files: dict[str, Path]):
        """Upload many objects at once, stopping at the first refusal."""
        with ThreadPoolExecutor(UPLOADS) as pool:
            jobs = [pool.submit(lambda key=key, path=path: self.create(key, path.read_bytes())) for key, path in files.items()]
            try:
                for job in jobs:
                    job.result()
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise


def status(error: ClientError) -> int:
    """Return the HTTP status behind an S3 error."""
    return error.response["ResponseMetadata"]["HTTPStatusCode"]


def encode(value: dict) -> bytes:
    """Write JSON the same way every time, so a retried upload has the same bytes."""
    return (json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n").encode()
