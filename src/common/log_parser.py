from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
HEX_RE = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)
NUMBER_RE = re.compile(r"\b\d+\b")
WHITESPACE_RE = re.compile(r"\s+")
FALSE_POSITIVE_RE = re.compile(
    r"\b(?:0|zero)\s+(?:errors?|failures?)\b|\bno\s+errors?\b",
    re.IGNORECASE,
)

ERROR_TERM_PATTERNS = {
    "error": re.compile(r"\berror\b", re.IGNORECASE),
    "failed": re.compile(r"\bfail(?:ed|ure)?\b", re.IGNORECASE),
    "exception": re.compile(r"\bexception\b", re.IGNORECASE),
    "fatal": re.compile(r"\bfatal\b", re.IGNORECASE),
    "panic": re.compile(r"\bpanic\b", re.IGNORECASE),
    "traceback": re.compile(r"\btraceback\b", re.IGNORECASE),
    "assert": re.compile(r"\bassert(?:ion)?\b", re.IGNORECASE),
    "segfault": re.compile(r"\bseg(?:mentation)? fault\b|\bsegfault\b", re.IGNORECASE),
}

SEVERE_TERMS = {"exception", "fatal", "panic", "traceback", "segfault"}


@dataclass(frozen=True)
class ParsedArchiveKey:
    organization_uuid: str
    pipeline_uuid: str
    build_uuid: str
    job_uuid: str


def strip_ansi(text: str) -> str:
    clean = ANSI_ESCAPE_RE.sub("", text)
    return clean.replace("\r\n", "\n").replace("\r", "\n")


def _normalise_prefix(prefix: str) -> str:
    return prefix.strip("/")


def parse_archive_key(key: str, archive_prefix: str = "") -> ParsedArchiveKey | None:
    path = key.lstrip("/")
    prefix = _normalise_prefix(archive_prefix)
    if prefix:
        if path == prefix:
            return None
        if not path.startswith(f"{prefix}/"):
            return None
        path = path[len(prefix) + 1 :]

    parts = path.split("/")
    if len(parts) != 4 or not parts[3].endswith(".log"):
        return None

    organization_uuid, pipeline_uuid, build_uuid, filename = parts
    job_uuid = filename[:-4]
    for value in (organization_uuid, pipeline_uuid, build_uuid, job_uuid):
        if not UUID_RE.fullmatch(value):
            return None

    return ParsedArchiveKey(
        organization_uuid=organization_uuid,
        pipeline_uuid=pipeline_uuid,
        build_uuid=build_uuid,
        job_uuid=job_uuid,
    )


def split_log_lines(text: str) -> list[str]:
    clean = strip_ansi(text)
    return clean.splitlines()


def extract_error_terms(text: str) -> list[str]:
    if FALSE_POSITIVE_RE.search(text):
        return []
    return [term for term, pattern in ERROR_TERM_PATTERNS.items() if pattern.search(text)]


def is_error_line(text: str) -> bool:
    return bool(extract_error_terms(text))


def _preview(text: str, limit: int = 280) -> str:
    compact = WHITESPACE_RE.sub(" ", text).strip()
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 1].rstrip()}…"


def build_chunks(lines: list[str], max_lines: int = 40, max_chars: int = 6000) -> list[dict]:
    if not lines:
        return [
            {
                "line_start": 1,
                "line_end": 1,
                "text": "",
                "text_preview": "",
                "error_terms": [],
                "has_error_hint": False,
            }
        ]

    chunks: list[dict] = []
    current: list[str] = []
    start_index = 0
    current_chars = 0

    def flush(end_index: int) -> None:
        if not current:
            return
        joined = "\n".join(current)
        error_terms = sorted({term for line in current for term in extract_error_terms(line)})
        chunks.append(
            {
                "line_start": start_index + 1,
                "line_end": end_index + 1,
                "text": joined,
                "text_preview": _preview(joined),
                "error_terms": error_terms,
                "has_error_hint": bool(error_terms),
            }
        )

    for index, line in enumerate(lines):
        projected = current_chars + len(line) + 1
        if current and (len(current) >= max_lines or projected > max_chars):
            flush(index - 1)
            current = []
            current_chars = 0
            start_index = index

        if not current:
            start_index = index
        current.append(line)
        current_chars += len(line) + 1

    flush(len(lines) - 1)
    return chunks


def make_fingerprint(text: str) -> str:
    normalised = strip_ansi(text).lower()
    normalised = UUID_RE.sub("<uuid>", normalised)
    normalised = HEX_RE.sub("<hex>", normalised)
    normalised = NUMBER_RE.sub("<num>", normalised)
    normalised = re.sub(r'"[^"\n]+"', '"<str>"', normalised)
    normalised = WHITESPACE_RE.sub(" ", normalised).strip()
    sample = normalised[:1200]
    return hashlib.sha1(sample.encode("utf-8")).hexdigest()


def extract_error_events(
    lines: list[str],
    context_before: int = 3,
    context_after: int = 8,
) -> list[dict]:
    match_indexes = [index for index, line in enumerate(lines) if is_error_line(line)]
    if not match_indexes:
        return []

    merged: list[dict] = []
    current: dict | None = None

    for index in match_indexes:
        start = max(0, index - context_before)
        end = min(len(lines) - 1, index + context_after)
        error_terms = set(extract_error_terms(lines[index]))

        if current and start <= current["end"] + 1:
            current["end"] = max(current["end"], end)
            current["matched_indexes"].append(index)
            current["error_terms"].update(error_terms)
        else:
            if current:
                merged.append(current)
            current = {
                "start": start,
                "end": end,
                "matched_indexes": [index],
                "error_terms": error_terms,
            }

    if current:
        merged.append(current)

    events: list[dict] = []
    for entry in merged:
        start = entry["start"]
        end = entry["end"]
        first_match = entry["matched_indexes"][0]
        context = "\n".join(lines[start : end + 1])
        error_terms = sorted(entry["error_terms"])
        severity = "fatal" if any(term in SEVERE_TERMS for term in error_terms) else "error"
        events.append(
            {
                "first_line": start + 1,
                "last_line": end + 1,
                "matched_line": lines[first_match],
                "context": context,
                "fingerprint": make_fingerprint(context),
                "severity": severity,
                "error_terms": error_terms,
            }
        )
    return events

