#!/usr/bin/env python3
"""HTTP API tests.

Runs the real stdlib server on an ephemeral port and talks to it with
http.client — no mocks, no external dependencies.
"""

import http.client
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from microrca.api import make_server  # noqa: E402
from microrca.config import Config  # noqa: E402
from microrca.sample_data import INCIDENTS  # noqa: E402


class ApiTestCase(unittest.TestCase):
    config = Config(host="127.0.0.1", port=0, log_level="CRITICAL",
                    max_body_bytes=100_000)

    @classmethod
    def setUpClass(cls):
        cls.server = make_server(cls.config)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            raw = response.read()
            return response.status, dict(response.getheaders()), raw
        finally:
            conn.close()

    def post_json(self, payload, path="/diagnose", headers=None):
        merged = {"Content-Type": "application/json"}
        merged.update(headers or {})
        return self.request("POST", path,
                            body=json.dumps(payload).encode(), headers=merged)


class TestHealthAndRouting(ApiTestCase):
    def test_root_lists_endpoints(self):
        status, _, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("POST /diagnose", json.loads(raw)["endpoints"])

    def test_health_ok(self):
        status, headers, raw = self.request("GET", "/health")
        body = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertIn("X-Request-Id", headers)
        self.assertIn("X-Response-Time-Ms", headers)

    def test_ready_ok(self):
        status, _, raw = self.request("GET", "/ready")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "ready")

    def test_unknown_route_404_json_error(self):
        status, _, raw = self.request("GET", "/nope")
        body = json.loads(raw)
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")
        self.assertIn("request_id", body["error"])

    def test_wrong_method_405_with_allow(self):
        status, headers, raw = self.request("GET", "/diagnose")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "POST")
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "method_not_allowed")

    def test_caller_request_id_echoed(self):
        _, headers, _ = self.request(
            "GET", "/health", headers={"X-Request-Id": "test-req-123"})
        self.assertEqual(headers["X-Request-Id"], "test-req-123")


class TestDiagnoseEndpoint(ApiTestCase):
    def test_diagnose_synthetic_incident(self):
        inc = INCIDENTS["INC-1042"]
        status, _, raw = self.post_json({
            "incident_id": "INC-1042", "logs": inc["logs"],
            "services_current": inc["current"],
            "services_baseline": inc["baseline"]})
        body = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(body["root_cause"], "payments")
        self.assertTrue(body["under_3s"])
        self.assertIn("request_id", body)

    def test_diagnose_accepts_current_baseline_aliases(self):
        inc = INCIDENTS["INC-1043"]
        status, _, raw = self.post_json({
            "logs": inc["logs"], "current": inc["current"],
            "baseline": inc["baseline"]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["root_cause"], "checkout")

    def test_empty_input_400(self):
        status, _, raw = self.post_json({"logs": [], "services_current": {}})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "empty_input")

    def test_malformed_json_400(self):
        status, _, raw = self.request(
            "POST", "/diagnose", body=b"{not json",
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "invalid_json")

    def test_non_object_json_400(self):
        status, _, raw = self.request(
            "POST", "/diagnose", body=b"[1, 2, 3]",
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "validation_error")

    def test_unknown_field_400(self):
        status, _, raw = self.post_json({"logs": ["a ERROR x"],
                                         "surprise": True})
        self.assertEqual(status, 400)
        self.assertIn("unknown fields", json.loads(raw)["error"]["message"])

    def test_wrong_content_type_415(self):
        status, _, raw = self.request(
            "POST", "/diagnose", body=b"{}",
            headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "unsupported_media_type")

    def test_invalid_signal_value_400(self):
        status, _, raw = self.post_json(
            {"services_current": {"api": {"error_rate": "high"}}})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "validation_error")

    def test_logs_only_returns_warning_not_crash(self):
        status, _, raw = self.post_json(
            {"logs": ["api ERROR connection refused"]})
        body = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertIsNone(body["root_cause"])
        self.assertTrue(body["warnings"])


class TestPayloadLimits(ApiTestCase):
    config = Config(host="127.0.0.1", port=0, log_level="CRITICAL",
                    max_body_bytes=2_048, max_log_lines=5)

    def test_oversized_body_413(self):
        status, _, raw = self.post_json({"logs": ["x" * 5_000]})
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "payload_too_large")

    def test_too_many_log_lines_413(self):
        status, _, raw = self.post_json({"logs": ["a ERROR x"] * 6})
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw)["error"]["code"],
                         "payload_too_large")


if __name__ == "__main__":
    unittest.main(verbosity=2)
