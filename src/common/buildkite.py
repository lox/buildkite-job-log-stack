from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import boto3
import urllib3

LOGGER = logging.getLogger(__name__)
HTTP = urllib3.PoolManager()
GRAPHQL_URL = "https://graphql.buildkite.com/v1"

JOB_METADATA_QUERY = """
query GetJob($uuid: ID!) {
  job(uuid: $uuid) {
    __typename
    ... on JobTypeCommand {
      uuid
      label
      state
      url
      exitStatus
      createdAt
      startedAt
      finishedAt
      build {
        uuid
        number
        url
        state
        branch
        message
        commit
        createdAt
        startedAt
        finishedAt
        pipeline {
          uuid
          name
          slug
          url
        }
      }
    }
  }
}
"""


class MetadataCache:
    def __init__(self, table_name: str):
        self._table = None
        if table_name:
            self._table = boto3.resource("dynamodb").Table(table_name)

    def get(self, job_uuid: str) -> dict | None:
        if not self._table:
            return None
        response = self._table.get_item(Key={"pk": f"job#{job_uuid}"})
        item = response.get("Item")
        if not item:
            return None
        try:
            return json.loads(item["payload"])
        except (KeyError, json.JSONDecodeError):
            LOGGER.warning("Ignoring corrupt metadata cache entry for job %s", job_uuid)
            return None

    def put(self, job_uuid: str, payload: dict) -> None:
        if not self._table:
            return
        self._table.put_item(
            Item={
                "pk": f"job#{job_uuid}",
                "payload": json.dumps(payload),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )


def fetch_job_metadata(job_uuid: str, token: str) -> dict | None:
    if not token:
        return None

    payload = json.dumps({"query": JOB_METADATA_QUERY, "variables": {"uuid": job_uuid}}).encode(
        "utf-8"
    )
    response = HTTP.request(
        "POST",
        GRAPHQL_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        body=payload,
        timeout=urllib3.Timeout(connect=3.0, read=10.0),
        retries=False,
    )

    if response.status >= 400:
        raise RuntimeError(f"Buildkite GraphQL request failed with status {response.status}")

    data = json.loads(response.data.decode("utf-8"))
    if data.get("errors"):
        raise RuntimeError(f"Buildkite GraphQL returned errors: {data['errors']}")

    job = (data.get("data") or {}).get("job")
    if not job:
        return None

    build = job.get("build") or {}
    pipeline = build.get("pipeline") or {}

    return {
        "job_uuid": job.get("uuid"),
        "job_label": job.get("label"),
        "job_state": job.get("state"),
        "job_url": job.get("url"),
        "job_exit_status": job.get("exitStatus"),
        "pipeline_uuid": pipeline.get("uuid"),
        "pipeline_name": pipeline.get("name"),
        "pipeline_slug": pipeline.get("slug"),
        "pipeline_url": pipeline.get("url"),
        "build_uuid": build.get("uuid"),
        "build_number": build.get("number"),
        "build_url": build.get("url"),
        "build_state": build.get("state"),
        "branch": build.get("branch"),
        "message": build.get("message"),
        "commit": build.get("commit"),
        "created_at": build.get("createdAt") or job.get("createdAt"),
        "started_at": build.get("startedAt") or job.get("startedAt"),
        "finished_at": build.get("finishedAt") or job.get("finishedAt"),
    }

