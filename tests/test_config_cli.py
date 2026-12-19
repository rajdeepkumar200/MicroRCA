#!/usr/bin/env python3
"""Configuration and CLI tests."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from microrca.cli import main, run_demo  # noqa: E402
from microrca.config import Config  # noqa: E402
from microrca.errors import ConfigurationError  # noqa: E402
from microrca.sample_data import INCIDENTS  # noqa: E402


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        config = Config.from_env({})
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 8000)
        self.assertEqual(config.cors_origin, "")

    def test_env_overrides(self):
        config = Config.from_env({
            "MICRORCA_HOST": "0.0.0.0", "MICRORCA_PORT": "9000",
            "MICRORCA_LOG_LEVEL": "debug",
            "MICRORCA_MAX_LOG_LINES": "500"})
        self.assertEqual(config.port, 9000)
        self.assertEqual(config.log_level, "DEBUG")
        self.assertEqual(config.max_log_lines, 500)

    def test_invalid_port_rejected(self):
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_PORT": "not-a-port"})
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_PORT": "70000"})

    def test_invalid_log_level_rejected(self):
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_LOG_LEVEL": "CHATTY"})

    def test_invalid_cors_origin_rejected(self):
        with self.assertRaises(ConfigurationError):
            Config.from_env({"MICRORCA_CORS_ORIGIN": "example.com"})


class TestCli(unittest.TestCase):
    def test_demo_single_incident(self):
        out = io.StringIO()
        code = run_demo(incident="INC-1042", out=out)
        self.assertEqual(code, 0)
        self.assertIn("root cause: payments", out.getvalue())
        self.assertIn("CORRECT", out.getvalue())

    def test_demo_json(self):
        out = io.StringIO()
        code = run_demo(as_json=True, out=out)
        results = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(len(results), 3)
        self.assertEqual({r["root_cause"] for r in results},
                         {"payments", "checkout", "cache"})

    def test_demo_paste_labels_borrowed_metrics(self):
        out = io.StringIO()
        code = run_demo(paste=True,
                        stdin=io.StringIO("api ERROR boom 123\n"), out=out)
        self.assertEqual(code, 0)
        self.assertIn("synthetic service metrics", out.getvalue())

    def test_diagnose_json_file(self):
        inc = INCIDENTS["INC-1044"]
        payload = {"incident_id": "INC-1044", "logs": inc["logs"],
                   "services_current": inc["current"],
                   "services_baseline": inc["baseline"]}
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as handle:
            json.dump(payload, handle)
            path = handle.name
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["diagnose", "--input", path])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["root_cause"],
                             "cache")
        finally:
            os.unlink(path)

    def test_diagnose_missing_file_exit_1(self):
        with redirect_stderr(io.StringIO()):
            code = main(["diagnose", "--input", "/nonexistent/nope.json"])
        self.assertEqual(code, 1)

    def test_diagnose_invalid_payload_exit_2(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as handle:
            json.dump({"services_current": {"api": {"error_rate": -1}}},
                      handle)
            path = handle.name
        try:
            with redirect_stderr(io.StringIO()):
                code = main(["diagnose", "--input", path])
            self.assertEqual(code, 2)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
