#!/usr/bin/env python3
"""Original MicroRCA pipeline tests (24). Run: python3 -m tests.test_pipeline"""

import sys
import unittest

sys.path.insert(0, __file__.rsplit("/", 1)[0].rsplit("/", 1)[0])

from data.incidents import INCIDENTS
from microrca import anomaly, diagnose, parser, ranker, retrieval


class TestParser(unittest.TestCase):
    def test_masks_numbers(self):
        self.assertIn("<NUM>", parser.mask_variables("retry after 5000ms"))

    def test_masks_ip(self):
        self.assertIn("<IP>", parser.mask_variables("connect 10.0.0.5 failed"))

    def test_masks_uuid(self):
        self.assertIn("<UUID>", parser.mask_variables("id 550e8400-e29b-41d4-a716-446655440000"))

    def test_groups_identical_templates(self):
        lines = ["a ERROR timeout after 100ms", "a ERROR timeout after 200ms",
                 "b INFO ok"]
        self.assertEqual(len(parser.parse_logs(lines)), 2)

    def test_counts_occurrences(self):
        lines = ["x ERROR fail 1", "x ERROR fail 2", "x ERROR fail 3"]
        self.assertEqual(parser.parse_logs(lines)[0]["count"], 3)

    def test_ignores_blank_lines(self):
        self.assertEqual(len(parser.parse_logs(["", "  ", "a INFO ok"])), 1)

    def test_keeps_examples(self):
        out = parser.parse_logs(["a ERROR fail 42"])
        self.assertEqual(out[0]["examples"], ["a ERROR fail 42"])


class TestRetrieval(unittest.TestCase):
    def _index(self):
        templates = parser.parse_logs(INCIDENTS["INC-1042"]["logs"])
        idf, vectors = retrieval.build_index(templates)
        return templates, idf, vectors

    def test_identical_query_scores_high(self):
        templates, idf, vectors = self._index()
        hits = retrieval.retrieve("payments ERROR payment timeout after 5000ms",
                                  templates, idf, vectors)
        self.assertGreater(hits[0]["score"], 0.5)

    def test_unrelated_query_scores_low(self):
        templates, idf, vectors = self._index()
        hits = retrieval.retrieve("squirrel banana piano", templates, idf, vectors)
        self.assertTrue(not hits or hits[0]["score"] < 0.3)

    def test_top_k_respected(self):
        templates, idf, vectors = self._index()
        hits = retrieval.retrieve("payments ERROR", templates, idf, vectors, top_k=2)
        self.assertLessEqual(len(hits), 2)

    def test_empty_query_returns_nothing(self):
        templates, idf, vectors = self._index()
        self.assertEqual(retrieval.retrieve("", templates, idf, vectors), [])


class TestAnomaly(unittest.TestCase):
    def test_spike_scores_high(self):
        current = {"error_rate": 0.42, "latency_p95_ms": 5100,
                   "log_burst_rate": 18.0, "saturation": 0.98}
        baseline = {"error_rate": {"mean": 0.01, "std": 0.01},
                    "latency_p95_ms": {"mean": 180, "std": 40},
                    "log_burst_rate": {"mean": 1.0, "std": 0.5},
                    "saturation": {"mean": 0.45, "std": 0.10}}
        self.assertGreater(anomaly.score_service(current, baseline)["combined"], 5)

    def test_healthy_scores_low(self):
        current = {"error_rate": 0.01, "latency_p95_ms": 180,
                   "log_burst_rate": 1.0, "saturation": 0.45}
        baseline = {"error_rate": {"mean": 0.01, "std": 0.01},
                    "latency_p95_ms": {"mean": 180, "std": 40},
                    "log_burst_rate": {"mean": 1.0, "std": 0.5},
                    "saturation": {"mean": 0.45, "std": 0.10}}
        self.assertLess(anomaly.score_service(current, baseline)["combined"], 1)

    def test_score_all_sorted_desc(self):
        current = {"a": {"error_rate": 0.5, "latency_p95_ms": 5000,
                         "log_burst_rate": 20.0, "saturation": 0.9},
                   "b": {"error_rate": 0.01, "latency_p95_ms": 150,
                         "log_burst_rate": 1.0, "saturation": 0.3}}
        baseline = {s: {k: {"mean": 0.01 if k == "error_rate" else 150 if "latency" in k else 1.0 if "burst" in k else 0.4,
                          "std": 0.01 if k == "error_rate" else 40 if "latency" in k else 0.5 if "burst" in k else 0.1}
                        for k in anomaly.SIGNALS} for s in ("a", "b")}
        scored = anomaly.score_all(current, baseline)
        self.assertEqual(scored[0]["service"], "a")

    def test_four_signals_present(self):
        self.assertEqual(len(anomaly.SIGNALS), 4)


class TestRanker(unittest.TestCase):
    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(ranker.WEIGHTS.values()), 1.0)

    def test_highest_anomaly_ranks_first(self):
        anomalies = [
            {"service": "payments",
             "signals": {"error_rate": 40.0, "latency_p95_ms": 100.0,
                         "log_burst_rate": 30.0, "saturation": 5.0}, "combined": 50.0},
            {"service": "gateway",
             "signals": {"error_rate": 1.0, "latency_p95_ms": 2.0,
                         "log_burst_rate": 1.0, "saturation": 1.0}, "combined": 1.0},
        ]
        ranked = ranker.rank(anomalies, [])
        self.assertEqual(ranked[0]["service"], "payments")

    def test_confidence_bounded(self):
        anomalies = [{"service": "x",
                      "signals": {s: 100.0 for s in anomaly.SIGNALS}, "combined": 100.0}]
        self.assertLessEqual(ranker.rank(anomalies, [])[0]["confidence"], 0.99)


class TestDiagnose(unittest.TestCase):
    def test_incident_1042_root_cause(self):
        inc = INCIDENTS["INC-1042"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1042")
        self.assertEqual(result["root_cause"], "payments")

    def test_incident_1043_root_cause(self):
        inc = INCIDENTS["INC-1043"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1043")
        self.assertEqual(result["root_cause"], "checkout")

    def test_incident_1044_root_cause(self):
        inc = INCIDENTS["INC-1044"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1044")
        self.assertEqual(result["root_cause"], "cache")

    def test_all_diagnoses_under_3s(self):
        for incident_id, inc in INCIDENTS.items():
            result = diagnose(inc["logs"], inc["current"], inc["baseline"], incident_id)
            self.assertTrue(result["under_3s"], incident_id)

    def test_explanation_names_cause(self):
        inc = INCIDENTS["INC-1042"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1042")
        self.assertIn("payments", result["explanation"])

    def test_templates_found(self):
        inc = INCIDENTS["INC-1042"]
        result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1042")
        self.assertGreater(result["templates_found"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
