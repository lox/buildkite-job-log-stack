from __future__ import annotations

import base64
import hmac
import json
import logging
import os
from pathlib import Path

from common.opensearch import OpenSearchServerlessClient

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)

BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BASE_DIR / "ui"
INDEX_HTML = (UI_DIR / "index.html").read_text()
APP_JS = (UI_DIR / "app.js").read_text()
STYLES_CSS = (UI_DIR / "styles.css").read_text()

SEARCH = OpenSearchServerlessClient(os.environ["SEARCH_COLLECTION_ENDPOINT"])
LOG_CHUNKS_INDEX = os.environ["LOG_CHUNKS_INDEX"]
ERROR_EVENTS_INDEX = os.environ["ERROR_EVENTS_INDEX"]
BASIC_AUTH_ENABLED = os.environ.get("BASIC_AUTH_ENABLED", "false").lower() == "true"
UI_USERNAME = os.environ.get("UI_USERNAME", "")
UI_PASSWORD = os.environ.get("UI_PASSWORD", "")


def response(status_code: int, body: str, content_type: str, headers: dict | None = None) -> dict:
    merged_headers = {"Content-Type": content_type, "Cache-Control": "no-store"}
    if headers:
        merged_headers.update(headers)
    return {"statusCode": status_code, "headers": merged_headers, "body": body}


def json_response(status_code: int, payload: dict) -> dict:
    return response(status_code, json.dumps(payload), "application/json")


def unauthorised_response() -> dict:
    return response(
        401,
        "Authentication required",
        "text/plain; charset=utf-8",
        headers={"WWW-Authenticate": 'Basic realm="buildkite-log-search"'},
    )


def is_authorised(headers: dict[str, str]) -> bool:
    if not BASIC_AUTH_ENABLED:
        return True

    header = headers.get("authorization", "")
    if not header.startswith("Basic "):
        return False

    try:
        decoded = base64.b64decode(header.split(" ", 1)[1]).decode("utf-8")
    except Exception:
        return False

    username, _, password = decoded.partition(":")
    return hmac.compare_digest(username, UI_USERNAME) and hmac.compare_digest(password, UI_PASSWORD)


def ensure_indices() -> None:
    SEARCH.ensure_indices(LOG_CHUNKS_INDEX, ERROR_EVENTS_INDEX)


def search_logs(query_params: dict) -> dict:
    ensure_indices()
    query = (query_params.get("q") or "").strip()
    pipeline = (query_params.get("pipeline") or "").strip()
    branch = (query_params.get("branch") or "").strip()
    hours = max(1, min(int(query_params.get("hours", "168")), 24 * 30))
    limit = max(1, min(int(query_params.get("limit", "20")), 50))

    filters = [{"range": {"observed_at": {"gte": f"now-{hours}h"}}}]
    if pipeline:
        filters.append({"term": {"pipeline_slug": pipeline}})
    if branch:
        filters.append({"term": {"branch": branch}})

    must = [{"match_all": {}}]
    if query:
        must = [
            {
                "multi_match": {
                    "query": query,
                    "fields": ["text^4", "job_label^2", "pipeline_name^2", "message", "branch"],
                    "type": "best_fields",
                }
            }
        ]

    body = {
        "size": limit,
        "sort": [{"_score": {"order": "desc"}}, {"observed_at": {"order": "desc"}}],
        "query": {"bool": {"must": must, "filter": filters}},
        "_source": {
            "includes": [
                "observed_at",
                "pipeline_name",
                "pipeline_slug",
                "build_number",
                "build_url",
                "build_state",
                "job_label",
                "job_url",
                "job_state",
                "branch",
                "message",
                "line_start",
                "line_end",
                "text_preview",
                "s3_key",
            ]
        },
        "highlight": {
            "pre_tags": ["<mark>"],
            "post_tags": ["</mark>"],
            "fields": {"text": {"fragment_size": 220, "number_of_fragments": 2}},
        },
    }

    data = SEARCH.search(LOG_CHUNKS_INDEX, body)
    hits = []
    for hit in data.get("hits", {}).get("hits", []):
        source = hit.get("_source", {})
        hits.append(
            {
                "score": hit.get("_score"),
                "highlight": (hit.get("highlight") or {}).get("text", []),
                **source,
            }
        )

    return {"items": hits, "total": (data.get("hits", {}).get("total") or {}).get("value", 0)}


def recent_errors(query_params: dict) -> dict:
    ensure_indices()
    hours = max(1, min(int(query_params.get("hours", "24")), 24 * 30))
    limit = max(1, min(int(query_params.get("limit", "12")), 25))

    body = {
        "size": 0,
        "query": {"bool": {"filter": [{"range": {"observed_at": {"gte": f"now-{hours}h"}}}]}},
        "aggs": {
            "recent": {
                "terms": {"field": "fingerprint", "size": limit, "order": {"latest_seen": "desc"}},
                "aggs": {
                    "latest_seen": {"max": {"field": "observed_at"}},
                    "sample": {
                        "top_hits": {
                            "size": 1,
                            "sort": [{"observed_at": {"order": "desc"}}],
                            "_source": {
                                "includes": [
                                    "observed_at",
                                    "pipeline_name",
                                    "build_number",
                                    "build_url",
                                    "job_label",
                                    "job_url",
                                    "matched_line",
                                    "context",
                                    "severity",
                                ]
                            },
                        }
                    },
                },
            }
        },
    }
    data = SEARCH.search(ERROR_EVENTS_INDEX, body)

    items = []
    for bucket in (data.get("aggregations", {}).get("recent", {}) or {}).get("buckets", []):
        top_hit = bucket.get("sample", {}).get("hits", {}).get("hits", [])
        if not top_hit:
            continue
        source = top_hit[0]["_source"]
        items.append(
            {
                "count": bucket.get("doc_count", 0),
                "fingerprint": bucket.get("key"),
                **source,
            }
        )
    return {"items": items}


def lambda_handler(event, _context):
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    if not is_authorised(headers):
        return unauthorised_response()

    raw_path = event.get("rawPath") or "/"
    method = ((event.get("requestContext") or {}).get("http") or {}).get("method", "GET")
    query_params = event.get("queryStringParameters") or {}

    if method == "GET" and raw_path == "/":
        return response(200, INDEX_HTML, "text/html; charset=utf-8")
    if method == "GET" and raw_path == "/app.js":
        return response(200, APP_JS, "application/javascript; charset=utf-8")
    if method == "GET" and raw_path == "/styles.css":
        return response(200, STYLES_CSS, "text/css; charset=utf-8")
    if method == "GET" and raw_path == "/api/search":
        return json_response(200, search_logs(query_params))
    if method == "GET" and raw_path == "/api/recent-errors":
        return json_response(200, recent_errors(query_params))
    if method == "GET" and raw_path == "/healthz":
        return json_response(200, {"status": "ok"})

    return json_response(404, {"error": "not_found"})
