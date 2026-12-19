"""Command-line interface: ``microrca serve|demo|diagnose|website``.

Exit codes: 0 success, 2 invalid input/configuration, 1 other failure.
For ``website``: 0 healthy (warnings allowed), 1 unhealthy,
2 invalid or blocked target.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, TextIO

from . import __version__
from .config import Config
from .diagnose import diagnose
from .errors import MicroRCAError
from .sample_data import INCIDENTS
from .website import check_website, diagnose_website


def _show(result: dict, true_cause: str | None = None,
          out: TextIO = sys.stdout) -> None:
    print(f"\n{result['incident_id']} — root cause: {result['root_cause']} "
          f"(confidence {result['confidence']:.0%})", file=out)
    print(f"Diagnosis took {result['diagnosis_ms']} ms "
          f"({'under 3s' if result['under_3s'] else 'OVER 3s'})", file=out)
    print(f"Templates found: {result['templates_found']}", file=out)
    print(result["explanation"], file=out)
    for warning in result.get("warnings", []):
        print(f"Warning: {warning}", file=out)
    if result["ranking"]:
        print("Ranking:", file=out)
        for i, r in enumerate(result["ranking"], 1):
            print(f"  {i}. {r['service']:10s} score={r['score']:<7} "
                  f"confidence={r['confidence']:.0%} "
                  f"top signal: {r['top_signal']}", file=out)
    if true_cause:
        mark = "CORRECT" if result["root_cause"] == true_cause else "WRONG"
        print(f"Expected cause: {true_cause} — {mark}", file=out)


def run_demo(paste: bool = False, incident: str | None = None,
             as_json: bool = False, stdin: TextIO = sys.stdin,
             out: TextIO = sys.stdout) -> int:
    """Diagnose the built-in synthetic incidents (or pasted logs)."""
    config = Config.from_env()
    if paste:
        lines = [line for line in stdin.read().splitlines() if line.strip()]
        if not lines:
            print("No logs pasted.", file=sys.stderr)
            return 2
        # Pasted logs carry no metrics of their own. Borrow INC-1042's
        # synthetic metrics so the ranking stage has something to score,
        # and say so out loud rather than implying they are real.
        inc = INCIDENTS["INC-1042"]
        print("Note: pasted logs have no metrics; scoring them against "
              "INC-1042's synthetic service metrics for demonstration.",
              file=out)
        result = diagnose(lines, inc["current"], inc["baseline"],
                          "PASTED-LOGS", config=config)
        if as_json:
            print(json.dumps(result, indent=2), file=out)
        else:
            _show(result, out=out)
        return 0

    selected = ({incident: INCIDENTS[incident]} if incident else INCIDENTS)
    results = []
    for incident_id, inc in selected.items():
        result = diagnose(inc["logs"], inc["current"], inc["baseline"],
                          incident_id, config=config)
        results.append(result)
        if not as_json:
            print(f"\n=== {incident_id}: {inc['title']} "
                  f"(synthetic incident) ===", file=out)
            _show(result, inc["true_cause"], out=out)
    if as_json:
        print(json.dumps(results, indent=2), file=out)
    return 0


def _run_diagnose_file(args: argparse.Namespace) -> int:
    config = Config.from_env()
    if args.logs:
        text = (sys.stdin.read() if args.logs == "-"
                else open(args.logs, encoding="utf-8").read())
        lines = text.splitlines()
        result = diagnose(lines, {}, {}, args.incident_id, config=config)
    else:
        text = (sys.stdin.read() if args.input == "-"
                else open(args.input, encoding="utf-8").read())
        try:
            payload: Any = json.loads(text)
        except json.JSONDecodeError as exc:
            print(f"error: input is not valid JSON: {exc}", file=sys.stderr)
            return 2
        if not isinstance(payload, dict):
            print("error: input JSON must be an object", file=sys.stderr)
            return 2
        result = diagnose(
            payload.get("logs", payload.get("log_lines", [])),
            payload.get("services_current", payload.get("current", {})),
            payload.get("services_baseline", payload.get("baseline", {})),
            payload.get("incident_id", args.incident_id), config=config)
    print(json.dumps(result, indent=2))
    return 0


def _show_website(report: dict, out: TextIO | None = None) -> None:
    out = sys.stdout if out is None else out
    status = report["status"]
    status_line = (f"{status} {report['status_text'] or ''}".strip()
                   if status is not None else "unreachable")
    print(f"Website: {report['url']}", file=out)
    print(f"Status: {status_line}", file=out)
    if report["final_url"] != report["url"]:
        print(f"Final URL: {report['final_url']}", file=out)
    for hop in report["redirects"]:
        print(f"Redirect: {hop['status']} {hop['url']} -> "
              f"{hop['location']}", file=out)
    timings = report["timings_ms"]

    def _ms(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f} ms"

    print(f"Timing: dns {_ms(timings['dns'])}, "
          f"connect {_ms(timings['connect'])}, "
          f"tls {_ms(timings['tls'])}, ttfb {_ms(timings['ttfb'])}, "
          f"total {_ms(timings['total'])}", file=out)
    content = report["content_type"] or "unknown content type"
    truncated = " (truncated at cap)" if report["body_truncated"] else ""
    print(f"Content: {content}, {report['bytes_read']} bytes read"
          f"{truncated}", file=out)
    print(f"Title: {report['title'] or '(none)'}", file=out)
    if report["tls"]:
        tls = report["tls"]
        print(f"TLS: {tls['version'] or 'unknown version'}, "
              f"certificate expires in "
              f"{tls['cert_days_remaining']} day(s) "
              f"({tls['cert_expires_at']})", file=out)
    if report["expected_text"] is not None:
        expected = report["expected_text"]
        state = "found" if expected["found"] else "NOT FOUND"
        print(f"Expected text {expected['text']!r}: {state}", file=out)
    if report["findings"]:
        print("Findings:", file=out)
        for finding in report["findings"]:
            print(f"  [{finding['severity']}] {finding['code']}: "
                  f"{finding['message']}", file=out)
    else:
        print("Findings: none", file=out)
    print(f"Result: {'HEALTHY' if report['ok'] else 'UNHEALTHY'}",
          file=out)


def run_website(url: str, expect_text: str | None = None,
                timeout: float | None = None,
                max_redirects: int | None = None,
                allow_private: bool = False,
                as_json: bool = False, with_diagnosis: bool = False,
                out: TextIO | None = None) -> int:
    """Probe one website; 0 healthy, 1 unhealthy, 2 invalid/blocked."""
    out = sys.stdout if out is None else out
    config = Config.from_env()
    options = {
        "expect_text": expect_text,
        "timeout": (float(config.website_timeout_seconds)
                    if timeout is None else timeout),
        "max_redirects": (config.website_max_redirects
                          if max_redirects is None else max_redirects),
        "max_body_bytes": config.website_max_body_bytes,
        "allow_private": allow_private,
    }
    if with_diagnosis:
        combined = diagnose_website(url, config=config, **options)
        report = combined["website"]
        if as_json:
            print(json.dumps(combined, indent=2), file=out)
        else:
            _show_website(report, out=out)
            diagnosis = combined["diagnosis"]
            if diagnosis["confidence"] > 0:
                print(f"Diagnosis: root cause "
                      f"{diagnosis['root_cause']} (confidence "
                      f"{diagnosis['confidence']:.0%})", file=out)
            else:
                print("Diagnosis: no anomalous service", file=out)
            print(combined["interpretation"], file=out)
    else:
        report = check_website(url, **options)
        if as_json:
            print(json.dumps(report, indent=2), file=out)
        else:
            _show_website(report, out=out)
    return 0 if report["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="microrca",
        description="MicroRCA — root-cause analysis for microservice "
                    "incidents (independent implementation; "
                    "synthetic demo data).")
    parser.add_argument("--version", action="version",
                        version=f"microrca {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the HTTP API server")
    serve.add_argument("--host", help="bind host (default: MICRORCA_HOST "
                                      "or 127.0.0.1)")
    serve.add_argument("--port", type=int,
                       help="bind port (default: MICRORCA_PORT or 8000)")

    demo = sub.add_parser("demo", help="diagnose the synthetic incidents")
    demo.add_argument("--paste", action="store_true",
                      help="read log lines from stdin instead")
    demo.add_argument("--incident", choices=sorted(INCIDENTS),
                      help="run only this synthetic incident")
    demo.add_argument("--json", action="store_true",
                      help="emit JSON instead of the text report")

    diag = sub.add_parser("diagnose",
                          help="diagnose a JSON payload or a log file")
    source = diag.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", metavar="FILE",
                        help="JSON file with logs/services_current/"
                             "services_baseline ('-' for stdin)")
    source.add_argument("--logs", metavar="FILE",
                        help="plain-text log file, one line per entry "
                             "('-' for stdin); metrics ranking unavailable")
    diag.add_argument("--incident-id", default="INC-?")

    web = sub.add_parser(
        "website", help="check a website's health (status, timing, "
                        "TLS, title, expected text)")
    web.add_argument("url", help="http(s) URL to probe")
    web.add_argument("--expect-text", metavar="TEXT",
                     help="fail if this exact text is not in the page")
    web.add_argument("--timeout", type=float, metavar="SECONDS",
                     help="overall deadline (default: "
                          "MICRORCA_WEBSITE_TIMEOUT_SECONDS or 10)")
    web.add_argument("--max-redirects", type=int, metavar="N",
                     help="redirects to follow (default 5)")
    web.add_argument("--allow-private", action="store_true",
                     help="allow private/loopback targets "
                          "(local testing only)")
    web.add_argument("--diagnose", action="store_true",
                     help="also run the four-signal diagnosis with "
                          "the website as one service")
    web.add_argument("--json", action="store_true",
                     help="emit the JSON report instead of text")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from .api import serve  # deferred: keeps --help fast
            config = Config.from_env()
            overrides = {}
            if args.host:
                overrides["host"] = args.host
            if args.port is not None:
                overrides["port"] = args.port
            if overrides:
                config = Config(**{**config.__dict__, **overrides}).validate()
            serve(config)
            return 0
        if args.command == "demo":
            return run_demo(paste=args.paste, incident=args.incident,
                            as_json=args.json)
        if args.command == "diagnose":
            return _run_diagnose_file(args)
        if args.command == "website":
            return run_website(
                args.url, expect_text=args.expect_text,
                timeout=args.timeout, max_redirects=args.max_redirects,
                allow_private=args.allow_private, as_json=args.json,
                with_diagnosis=args.diagnose)
        parser.print_help()
        return 2
    except MicroRCAError as exc:
        print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
