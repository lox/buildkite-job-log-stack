from __future__ import annotations

import json
import logging
from urllib.parse import unquote_plus

from common.ingestion import IngestionService

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)
SERVICE = IngestionService()


def lambda_handler(event, _context):
    failures: list[dict] = []

    for record in event.get("Records", []):
        message_id = record.get("messageId")
        try:
            body = json.loads(record["body"])
            for s3_record in body.get("Records", []):
                bucket = s3_record["s3"]["bucket"]["name"]
                key = unquote_plus(s3_record["s3"]["object"]["key"])
                etag = s3_record["s3"]["object"].get("eTag")
                summary = SERVICE.process_object(bucket=bucket, key=key, etag=etag)
                LOGGER.info("Indexed log object: %s", json.dumps(summary))
        except Exception:
            LOGGER.exception("Failed to process SQS message %s", message_id)
            if message_id:
                failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures}

