from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlencode, urlparse

import boto3
import urllib3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

COMMON_FIELDS = {
    "indexed_at": {"type": "date"},
    "observed_at": {"type": "date"},
    "s3_bucket": {"type": "keyword"},
    "s3_key": {"type": "keyword"},
    "s3_etag": {"type": "keyword"},
    "organization_uuid": {"type": "keyword"},
    "pipeline_uuid": {"type": "keyword"},
    "pipeline_name": {
        "type": "text",
        "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
    },
    "pipeline_slug": {"type": "keyword"},
    "pipeline_url": {"type": "keyword"},
    "build_uuid": {"type": "keyword"},
    "build_number": {"type": "integer"},
    "build_url": {"type": "keyword"},
    "build_state": {"type": "keyword"},
    "job_uuid": {"type": "keyword"},
    "job_label": {
        "type": "text",
        "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
    },
    "job_url": {"type": "keyword"},
    "job_state": {"type": "keyword"},
    "branch": {"type": "keyword"},
    "commit": {"type": "keyword"},
    "message": {"type": "text"},
    "created_at": {"type": "date"},
    "started_at": {"type": "date"},
    "finished_at": {"type": "date"},
}

LOG_CHUNKS_INDEX_BODY = {
    "settings": {"index": {"number_of_shards": 2, "number_of_replicas": 1}},
    "mappings": {
        "dynamic": "false",
        "properties": {
            **COMMON_FIELDS,
            "line_start": {"type": "integer"},
            "line_end": {"type": "integer"},
            "text": {"type": "text"},
            "text_preview": {"type": "text"},
            "error_terms": {"type": "keyword"},
            "has_error_hint": {"type": "boolean"},
        },
    },
}

ERROR_EVENTS_INDEX_BODY = {
    "settings": {"index": {"number_of_shards": 2, "number_of_replicas": 1}},
    "mappings": {
        "dynamic": "false",
        "properties": {
            **COMMON_FIELDS,
            "first_line": {"type": "integer"},
            "last_line": {"type": "integer"},
            "matched_line": {"type": "text"},
            "context": {"type": "text"},
            "fingerprint": {"type": "keyword"},
            "severity": {"type": "keyword"},
            "error_terms": {"type": "keyword"},
        },
    },
}


class OpenSearchServerlessClient:
    def __init__(self, endpoint: str, region: str | None = None):
        self.endpoint = endpoint.rstrip("/")
        self.region = region or os.environ.get("AWS_REGION", "us-east-1")
        self.service = "aoss"
        self.session = boto3.Session()
        self.http = urllib3.PoolManager()
        self._indices_ensured = False

    def _signed_headers(self, method: str, url: str, body: bytes | None) -> dict[str, str]:
        credentials = self.session.get_credentials()
        if credentials is None:
            raise RuntimeError("No AWS credentials available for OpenSearch request signing")

        frozen = credentials.get_frozen_credentials()
        request = AWSRequest(
            method=method,
            url=url,
            data=body,
            headers={"content-type": "application/json", "host": urlparse(url).netloc},
        )
        SigV4Auth(frozen, self.service, self.region).add_auth(request)
        return dict(request.headers.items())

    def _request(
        self,
        method: str,
        path: str,
        body: Any | None = None,
        params: dict[str, Any] | None = None,
        expected: tuple[int, ...] = (200,),
        parse_json: bool = True,
    ) -> tuple[int, Any]:
        query = f"?{urlencode(params, doseq=True)}" if params else ""
        url = f"{self.endpoint}{path}{query}"
        encoded_body: bytes | None
        if body is None:
            encoded_body = None
        elif isinstance(body, bytes):
            encoded_body = body
        elif isinstance(body, str):
            encoded_body = body.encode("utf-8")
        else:
            encoded_body = json.dumps(body).encode("utf-8")

        headers = self._signed_headers(method, url, encoded_body)
        response = self.http.request(method, url, body=encoded_body, headers=headers, retries=False)
        text = response.data.decode("utf-8") if response.data else ""
        parsed = json.loads(text) if parse_json and text else None
        if response.status not in expected:
            raise RuntimeError(
                f"OpenSearch request {method} {path} failed with status {response.status}: {text}"
            )
        return response.status, parsed

    def ensure_indices(self, log_chunks_index: str, error_events_index: str) -> None:
        if self._indices_ensured:
            return
        self._ensure_index(log_chunks_index, LOG_CHUNKS_INDEX_BODY)
        self._ensure_index(error_events_index, ERROR_EVENTS_INDEX_BODY)
        self._indices_ensured = True

    def _ensure_index(self, index_name: str, definition: dict) -> None:
        status, _ = self._request("HEAD", f"/{index_name}", expected=(200, 404), parse_json=False)
        if status == 200:
            return
        self._request("PUT", f"/{index_name}", body=definition, expected=(200, 201))

    def bulk_index(self, index_name: str, documents: list[dict]) -> None:
        if not documents:
            return

        lines: list[str] = []
        for document in documents:
            doc_id = document["id"]
            payload = {key: value for key, value in document.items() if key != "id"}
            lines.append(json.dumps({"index": {"_index": index_name, "_id": doc_id}}))
            lines.append(json.dumps(payload))
        body = ("\n".join(lines) + "\n").encode("utf-8")

        _, data = self._request(
            "POST",
            "/_bulk",
            body=body,
            expected=(200,),
        )
        if data and data.get("errors"):
            failures = [
                item["index"].get("error")
                for item in data.get("items", [])
                if item.get("index", {}).get("error")
            ]
            raise RuntimeError(f"OpenSearch bulk index failed: {failures[:3]}")

    def search(self, index_name: str, query: dict) -> dict:
        _, data = self._request("POST", f"/{index_name}/_search", body=query, expected=(200,))
        return data or {}

