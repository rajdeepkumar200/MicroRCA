"""Synthetic incidents bundled with MicroRCA.

These incidents are synthetic and contain no Megaviz data. They exist
so the pipeline can be run and tested end to end. Each incident: raw log lines
+ per-service signal snapshots (current vs 1h baseline mean/std).
"""

from __future__ import annotations

from typing import Any

INCIDENTS: dict[str, dict[str, Any]] = {
    "INC-1042": {
        "title": "Payment service latency spike",
        "true_cause": "payments",
        "logs": [
            "2026-12-11T10:01:02Z payments ERROR payment timeout after 5000ms order_id=88412",
            "2026-12-11T10:01:03Z payments ERROR payment timeout after 5000ms order_id=88413",
            "2026-12-11T10:01:04Z payments WARN connection pool exhausted active=50 max=50",
            "2026-12-11T10:01:05Z database WARN slow query 4200ms query=SELECT * FROM orders",
            "2026-12-11T10:01:06Z payments ERROR payment timeout after 5000ms order_id=88415",
            "2026-12-11T10:01:07Z gateway INFO retrying payments attempt=2",
            "2026-12-11T10:01:08Z payments WARN connection pool exhausted active=50 max=50",
            "2026-12-11T10:01:09Z checkout INFO order placed order_id=88416 total=1299",
            "2026-12-11T10:01:10Z payments ERROR payment timeout after 5000ms order_id=88417",
            "2026-12-11T10:01:11Z database WARN slow query 3800ms query=SELECT * FROM orders",
        ],
        "current": {
            "payments": {"error_rate": 0.42, "latency_p95_ms": 5100, "log_burst_rate": 18.0, "saturation": 0.98},
            "database": {"error_rate": 0.05, "latency_p95_ms": 4200, "log_burst_rate": 4.0, "saturation": 0.91},
            "checkout": {"error_rate": 0.08, "latency_p95_ms": 900, "log_burst_rate": 2.0, "saturation": 0.40},
            "gateway": {"error_rate": 0.02, "latency_p95_ms": 300, "log_burst_rate": 1.0, "saturation": 0.30},
        },
        "baseline": {
            "payments": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 180, "std": 40}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.45, "std": 0.10}},
            "database": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 120, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.50, "std": 0.10}},
            "checkout": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 200, "std": 50}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.40, "std": 0.10}},
            "gateway": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 150, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.35, "std": 0.10}},
        },
    },
    "INC-1043": {
        "title": "Checkout 500s after deploy",
        "true_cause": "checkout",
        "logs": [
            "2026-12-11T09:14:01Z checkout ERROR NullPointerException in PriceCalculator line=214",
            "2026-12-11T09:14:02Z checkout ERROR NullPointerException in PriceCalculator line=214",
            "2026-12-11T09:14:03Z checkout ERROR request failed status=500 path=/checkout",
            "2026-12-11T09:14:04Z gateway WARN upstream checkout returned 500",
            "2026-12-11T09:14:05Z checkout INFO deploy v2.14.1 flag=new_pricing enabled=true",
            "2026-12-11T09:14:06Z checkout ERROR request failed status=500 path=/checkout",
            "2026-12-11T09:14:07Z payments INFO payment succeeded order_id=88100",
            "2026-12-11T09:14:08Z checkout ERROR NullPointerException in PriceCalculator line=219",
        ],
        "current": {
            "checkout": {"error_rate": 0.61, "latency_p95_ms": 2400, "log_burst_rate": 22.0, "saturation": 0.55},
            "gateway": {"error_rate": 0.12, "latency_p95_ms": 800, "log_burst_rate": 5.0, "saturation": 0.45},
            "payments": {"error_rate": 0.01, "latency_p95_ms": 190, "log_burst_rate": 1.0, "saturation": 0.42},
            "search": {"error_rate": 0.01, "latency_p95_ms": 160, "log_burst_rate": 1.0, "saturation": 0.38},
        },
        "baseline": {
            "checkout": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 200, "std": 50}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.40, "std": 0.10}},
            "gateway": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 150, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.35, "std": 0.10}},
            "payments": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 180, "std": 40}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.45, "std": 0.10}},
            "search": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 140, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.40, "std": 0.10}},
        },
    },
    "INC-1044": {
        "title": "Search timeouts — cache eviction storm",
        "true_cause": "cache",
        "logs": [
            "2026-12-11T08:40:01Z search WARN cache miss rate 0.92 key=product:99120",
            "2026-12-11T08:40:02Z cache WARN evicted 12000 keys reason=memory_pressure",
            "2026-12-11T08:40:03Z search ERROR search timeout after 3000ms query=laptop",
            "2026-12-11T08:40:04Z cache WARN evicted 14000 keys reason=memory_pressure",
            "2026-12-11T08:40:05Z search WARN cache miss rate 0.95 key=product:99121",
            "2026-12-11T08:40:06Z database INFO slow query 900ms query=SELECT * FROM products",
            "2026-12-11T08:40:07Z search ERROR search timeout after 3000ms query=phone",
            "2026-12-11T08:40:08Z cache WARN evicted 11000 keys reason=memory_pressure",
        ],
        "current": {
            "cache": {"error_rate": 0.03, "latency_p95_ms": 700, "log_burst_rate": 25.0, "saturation": 0.97},
            "search": {"error_rate": 0.35, "latency_p95_ms": 3100, "log_burst_rate": 12.0, "saturation": 0.60},
            "database": {"error_rate": 0.04, "latency_p95_ms": 900, "log_burst_rate": 3.0, "saturation": 0.70},
            "gateway": {"error_rate": 0.02, "latency_p95_ms": 250, "log_burst_rate": 1.0, "saturation": 0.30},
        },
        "baseline": {
            "cache": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 90, "std": 20}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.50, "std": 0.10}},
            "search": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 140, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.40, "std": 0.10}},
            "database": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 120, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.50, "std": 0.10}},
            "gateway": {"error_rate": {"mean": 0.01, "std": 0.01}, "latency_p95_ms": {"mean": 150, "std": 30}, "log_burst_rate": {"mean": 1.0, "std": 0.5}, "saturation": {"mean": 0.35, "std": 0.10}},
        },
    },
}
