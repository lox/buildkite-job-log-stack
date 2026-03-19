from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from common.log_parser import build_chunks, extract_error_events, parse_archive_key, strip_ansi


class LogParserTests(unittest.TestCase):
    def test_parse_archive_key_with_prefix(self):
        parsed = parse_archive_key(
            "buildkite/logs/"
            "11111111-1111-1111-1111-111111111111/"
            "22222222-2222-2222-2222-222222222222/"
            "33333333-3333-3333-3333-333333333333/"
            "44444444-4444-4444-4444-444444444444.log",
            "buildkite/logs",
        )
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.build_uuid, "33333333-3333-3333-3333-333333333333")
        self.assertEqual(parsed.job_uuid, "44444444-4444-4444-4444-444444444444")

    def test_strip_ansi(self):
        self.assertEqual(strip_ansi("\x1b[31mfailed\x1b[0m"), "failed")

    def test_build_chunks_respects_line_count(self):
        chunks = build_chunks([f"line {index}" for index in range(0, 95)], max_lines=25, max_chars=10000)
        self.assertEqual(len(chunks), 4)
        self.assertEqual(chunks[0]["line_start"], 1)
        self.assertEqual(chunks[0]["line_end"], 25)
        self.assertEqual(chunks[-1]["line_end"], 95)

    def test_extract_error_events_merges_nearby_matches(self):
        lines = [
            "booting service",
            "ERROR failed to connect to database",
            "retrying",
            "panic: still broken",
            "cleaning up",
            "service stopped",
        ]
        events = extract_error_events(lines, context_before=1, context_after=1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["severity"], "fatal")
        self.assertEqual(events[0]["first_line"], 1)
        self.assertEqual(events[0]["last_line"], 5)


if __name__ == "__main__":
    unittest.main()

