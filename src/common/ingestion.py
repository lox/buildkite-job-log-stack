from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timezone

import boto3

from common.buildkite import MetadataCache, fetch_job_metadata
from common.log_parser import build_chunks, extract_error_events, parse_archive_key, split_log_lines
from common.opensearch import OpenSearchServerlessClient

LOGGER = logging.getLogger(__name__)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _doc_id(*parts: str) -> str:
    joined = "|".join(parts)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


class IngestionService:
    def __init__(self) -> None:
        self.s3 = boto3.client("s3")
        self.archive_prefix = os.environ.get("ARCHIVE_PREFIX", "")
        self.log_chunks_index = os.environ["LOG_CHUNKS_INDEX"]
        self.error_events_index = os.environ["ERROR_EVENTS_INDEX"]
        self.buildkite_token = os.environ.get("BUILDKITE_GRAPHQL_TOKEN", "")
        self.metadata_cache = MetadataCache(os.environ.get("METADATA_TABLE", ""))
        self.search = OpenSearchServerlessClient(os.environ["SEARCH_COLLECTION_ENDPOINT"])

    def _fallback_metadata(self, parsed_key) -> dict:
        return {
            "organization_uuid": parsed_key.organization_uuid,
            "pipeline_uuid": parsed_key.pipeline_uuid,
            "pipeline_name": parsed_key.pipeline_uuid,
            "pipeline_slug": parsed_key.pipeline_uuid,
            "pipeline_url": None,
            "build_uuid": parsed_key.build_uuid,
            "build_number": None,
            "build_url": None,
            "build_state": None,
            "job_uuid": parsed_key.job_uuid,
            "job_label": parsed_key.job_uuid,
            "job_url": None,
            "job_state": None,
            "branch": None,
            "commit": None,
            "message": None,
            "created_at": None,
            "started_at": None,
            "finished_at": None,
        }

    def _load_metadata(self, parsed_key) -> dict:
        cached = self.metadata_cache.get(parsed_key.job_uuid)
        if cached:
            return {**self._fallback_metadata(parsed_key), **cached}

        if not self.buildkite_token:
            return self._fallback_metadata(parsed_key)

        try:
            metadata = fetch_job_metadata(parsed_key.job_uuid, self.buildkite_token)
        except Exception as exc:  # pragma: no cover - network failure path
            LOGGER.warning("Failed to fetch Buildkite metadata for %s: %s", parsed_key.job_uuid, exc)
            return self._fallback_metadata(parsed_key)

        if metadata:
            self.metadata_cache.put(parsed_key.job_uuid, metadata)
            return {**self._fallback_metadata(parsed_key), **metadata}
        return self._fallback_metadata(parsed_key)

    def process_object(self, bucket: str, key: str, etag: str | None = None) -> dict:
        parsed_key = parse_archive_key(key, self.archive_prefix)
        if not parsed_key:
            LOGGER.info("Skipping non-Buildkite log object s3://%s/%s", bucket, key)
            return {"skipped": True, "reason": "unrecognised_key", "bucket": bucket, "key": key}

        response = self.s3.get_object(Bucket=bucket, Key=key)
        body = response["Body"].read().decode("utf-8", errors="replace")
        normalised_etag = etag or (response.get("ETag") or "").strip('"')
        indexed_at = utc_now_iso()
        metadata = self._load_metadata(parsed_key)
        observed_at = (
            metadata.get("finished_at")
            or metadata.get("started_at")
            or metadata.get("created_at")
            or indexed_at
        )

        base_document = {
            "indexed_at": indexed_at,
            "observed_at": observed_at,
            "s3_bucket": bucket,
            "s3_key": key,
            "s3_etag": normalised_etag,
            "organization_uuid": parsed_key.organization_uuid,
            "pipeline_uuid": metadata.get("pipeline_uuid"),
            "pipeline_name": metadata.get("pipeline_name"),
            "pipeline_slug": metadata.get("pipeline_slug"),
            "pipeline_url": metadata.get("pipeline_url"),
            "build_uuid": metadata.get("build_uuid"),
            "build_number": metadata.get("build_number"),
            "build_url": metadata.get("build_url"),
            "build_state": metadata.get("build_state"),
            "job_uuid": metadata.get("job_uuid"),
            "job_label": metadata.get("job_label"),
            "job_url": metadata.get("job_url"),
            "job_state": metadata.get("job_state"),
            "branch": metadata.get("branch"),
            "commit": metadata.get("commit"),
            "message": metadata.get("message"),
            "created_at": metadata.get("created_at"),
            "started_at": metadata.get("started_at"),
            "finished_at": metadata.get("finished_at"),
        }

        lines = split_log_lines(body)
        chunk_docs = []
        for chunk in build_chunks(lines):
            chunk_docs.append(
                {
                    "id": _doc_id(bucket, key, normalised_etag, str(chunk["line_start"]), str(chunk["line_end"])),
                    **base_document,
                    **chunk,
                }
            )

        error_docs = []
        for event in extract_error_events(lines):
            error_docs.append(
                {
                    "id": _doc_id(bucket, key, normalised_etag, "error", str(event["first_line"]), event["fingerprint"]),
                    **base_document,
                    **event,
                }
            )

        self.search.ensure_indices(self.log_chunks_index, self.error_events_index)
        self.search.bulk_index(self.log_chunks_index, chunk_docs)
        self.search.bulk_index(self.error_events_index, error_docs)

        return {
            "bucket": bucket,
            "key": key,
            "chunks_indexed": len(chunk_docs),
            "error_events_indexed": len(error_docs),
        }

