from __future__ import annotations

import logging
import os

import boto3

from common.ingestion import IngestionService

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)
S3 = boto3.client("s3")
SERVICE = IngestionService()


def lambda_handler(event, _context):
    bucket = event.get("bucket") or os.environ["RAW_BUCKET"]
    prefix = (event.get("prefix") or os.environ.get("ARCHIVE_PREFIX", "")).strip("/") + "/"
    limit = int(event.get("limit", 250))
    continuation_token = event.get("continuation_token")

    kwargs = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": min(limit, 1000)}
    if continuation_token:
        kwargs["ContinuationToken"] = continuation_token

    response = S3.list_objects_v2(**kwargs)
    summaries = []

    for entry in response.get("Contents", [])[:limit]:
        if entry["Key"].endswith("/"):
            continue
        result = SERVICE.process_object(
            bucket=bucket,
            key=entry["Key"],
            etag=(entry.get("ETag") or "").strip('"'),
        )
        summaries.append(result)

    output = {
        "processed": len(summaries),
        "items": summaries,
        "next_continuation_token": response.get("NextContinuationToken"),
        "is_truncated": response.get("IsTruncated", False),
    }
    LOGGER.info("Backfill summary: %s", output)
    return output

