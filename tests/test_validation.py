#!/usr/bin/env python3
"""Validation, limits and determinism tests.

The original 24 pipeline tests live in test_pipeline.py."""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from microrca import diagnose  # noqa: E402
from microrca.config import Config  # noqa: E402
from microrca.errors import PayloadTooLargeError, ValidationError  # noqa: E402
from microrca.sample_data import INCIDENTS  # noqa: E402

SMALL = Config(max_log_lines=3, max_line_length=20, max_services=2)


class TestDiagnoseValidation(unittest.TestCase):
    def test_empty_input_is_safe(self):
        result = diagnose([], {}, {})
        self.assertIsNone(result["root_cause"])
        self.assertEqual(result["confidence"], 0.0)
        self.assertTrue(result["warnings"])

    def test_none_metrics_are_safe(self):
        result = diagnose(["api ERROR boom"], None, None)
        self.assertIsNone(result["root_cause"])
        self.assertEqual(result["templates_found"], 1)

    def test_logs_only_warns_ranking_unavailable(self):
        result = diagnose(["api ERROR boom"], {}, {})
        self.assertTrue(any("ranking is unavailable" in w
                            for w in result["warnings"]))

    def test_string_is_not_a_list_of_logs(self):
        with self.assertRaises(ValidationError):
            diagnose("api ERROR boom", {}, {})

    def test_non_string_log_line_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose(["ok", 42], {}, {})

    def test_too_many_log_lines_rejected(self):
        with self.assertRaises(PayloadTooLargeError):
            diagnose(["a b"] * 4, {}, {}, config=SMALL)

    def test_overlong_log_line_rejected(self):
        with self.assertRaises(PayloadTooLargeError):
            diagnose(["x" * 21], {}, {}, config=SMALL)

    def test_too_many_services_rejected(self):
        current = {f"svc{i}": {} for i in range(3)}
        with self.assertRaises(PayloadTooLargeError):
            diagnose([], current, {}, config=SMALL)

    def test_unknown_signal_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"api": {"cpu_percent": 90}}, {})

    def test_nan_and_inf_rejected(self):
        for bad in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValidationError):
                diagnose([], {"api": {"error_rate": bad}}, {})

    def test_bool_is_not_a_number(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"api": {"error_rate": True}}, {})

    def test_negative_signal_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"api": {"error_rate": -0.1}}, {})

    def test_negative_std_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"api": {"error_rate": 0.5}},
                     {"api": {"error_rate": {"mean": 0.01, "std": -1}}})

    def test_malformed_baseline_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"api": {}}, {"api": {"error_rate": 0.01}})

    def test_blank_service_name_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {"  ": {"error_rate": 0.5}}, {})

    def test_incident_id_control_chars_rejected(self):
        with self.assertRaises(ValidationError):
            diagnose([], {}, {}, "INC-\n1042")

    def test_result_is_json_serialisable(self):
        import json
        inc = INCIDENTS["INC-1042"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"],
                          "INC-1042")
        json.dumps(result)  # must not raise

    def test_deterministic_output(self):
        inc = INCIDENTS["INC-1044"]
        first = diagnose(inc["logs"], inc["current"], inc["baseline"],
                         "INC-1044")
        second = diagnose(list(reversed(inc["logs"])),
                          dict(reversed(list(inc["current"].items()))),
                          inc["baseline"], "INC-1044")
        self.assertEqual(first["root_cause"], second["root_cause"])
        self.assertEqual([r["service"] for r in first["ranking"]],
                         [r["service"] for r in second["ranking"]])
        self.assertEqual([a["service"] for a in first["anomalies"]],
                         [a["service"] for a in second["anomalies"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
