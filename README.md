# MicroRCA

MicroRCA is a root-cause analysis service for microservice incidents. It
takes raw service log lines and per-service health signals (current values
against a baseline) and returns a ranked list of likely root causes, with
the anomaly scores and log evidence behind each ranking. It is available
as a Python library, a command-line tool and a small HTTP API, and it runs
on the Python 3.10+ standard library with no runtime dependencies. It can
also probe a website directly (status, timing, TLS, content checks) and
diagnose a failing website alongside the backend services behind it; see
[Website health checks](#website-health-checks).

## Contents

- [Overview](#overview)
- [Background and scope](#background-and-scope)
- [Architecture](#architecture)
- [Quick start](#quick-start)
  - [Demo](#demo)
  - [HTTP API](#http-api)
  - [Library use](#library-use)
  - [Package installation](#package-installation)
  - [Docker](#docker)
- [Website health checks](#website-health-checks)
- [API reference](#api-reference)
  - [Endpoints](#endpoints)
  - [Diagnose request](#diagnose-request)
  - [Diagnose response](#diagnose-response)
  - [Website check](#website-check)
  - [Errors](#errors)
- [Configuration](#configuration)
- [Testing](#testing)
- [Deployment](#deployment)
- [Project structure](#project-structure)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [Security](#security)
- [Licence](#licence)

## Overview

For each incident, MicroRCA:

1. Mines log templates from the raw log lines by masking variable parts
   (numbers, addresses, identifiers) and grouping lines by their constant
   parts.
2. Scores four health signals per service against the supplied baseline:
   `error_rate`, `latency_p95_ms`, `log_burst_rate` and `saturation`.
3. Ranks services by a weighted combination of the capped signal scores,
   with an additional boost when a log template matches a known failure
   signature. The boost is what separates a likely cause from a downstream
   service that is only showing symptoms.
4. Returns the ranking with per-service evidence, the top log templates,
   an explanation and any warnings about missing input.

5. Optionally probes a website URL and maps the result onto the same
   four signals, so a website failure can be ranked against backend
   services instead of being looked at in isolation.

Input is validated strictly, with configurable size limits. The HTTP API
returns JSON with stable error codes, request identifiers and timing
headers. Configuration is read from environment variables, and logs are
structured JSON lines.

## Background and scope

The original MicroRCA was built at Megaviz, Hyderabad, during an AI
internship from June to August 2026. That system used Drain3 for log
template mining, Sentence-BERT embeddings for semantic retrieval,
Isolation Forest and an LSTM-Autoencoder for anomaly detection, and a
four-signal XGBoost model for root-cause ranking. It produced a diagnosis
in under 3 seconds, with 24 of 24 tests passing. The original code is
company intellectual property and is not part of this repository.

This repository is an independent implementation of the same pipeline
design, written for demonstration and review. The pipeline stages and
interfaces follow the original design, but the models are lightweight,
dependency-free stand-ins, and all bundled data is synthetic. No Megaviz
code or data is included.

| Stage | Original MicroRCA | This repository |
| --- | --- | --- |
| Log template mining | Drain3 | Variable masking and template grouping (`microrca/parser.py`) |
| Semantic retrieval | Sentence-BERT embeddings | TF-IDF cosine similarity (`microrca/retrieval.py`) |
| Anomaly detection | Isolation Forest and LSTM-Autoencoder | Four-signal z-scores against a baseline (`microrca/anomaly.py`) |
| Root-cause ranking | Four-signal XGBoost model | Hand-weighted four-signal ranker with a knowledge-base boost (`microrca/ranker.py`) |
| Data | Service logs and metrics from the original deployment | Three synthetic incidents (`microrca/sample_data.py`) |

Scores, confidence values and timings produced by this code are computed
from the synthetic incidents above. They demonstrate the pipeline and are
not measurements from production traffic. Confidence values are heuristic
scores, not calibrated probabilities. See [Limitations](#limitations) for
the full list of differences from the original system.

## Architecture

```mermaid
flowchart LR
    subgraph inputs [Inputs]
        logs[Raw log lines]
        metrics[Per-service signals<br/>current vs baseline]
    end
    subgraph pipeline [Diagnosis pipeline]
        parse[Template mining<br/>masking and grouping]
        retrieve[Retrieval over templates<br/>TF-IDF]
        anomaly[Anomaly scoring<br/>four-signal z-scores]
        rank[Root-cause ranking<br/>weighted, with knowledge boost]
        explain[Explanation and evidence]
    end
    logs --> parse --> retrieve --> rank
    metrics --> anomaly --> rank --> explain
    explain --> out[Ranked causes<br/>confidence, signals, evidence]
```

The four signals scored for every service are `error_rate`,
`latency_p95_ms`, `log_burst_rate` and `saturation`. Each z-score is
capped before weighting, so a single extreme signal does not dominate the
ranking. A knowledge-base boost is added when a log template matches a
known failure signature, which helps distinguish the service that caused
an incident from a downstream service with louder symptoms.

The library, CLI and HTTP API all call the same `diagnose` function, so
validation, limits and output shape are identical on every surface. The
website probe (`microrca/website.py`) is a separate, self-contained
module: it fetches a URL under strict safety limits and adapts the result
into the four signals above, without changing the diagnosis API.

## Quick start

Python 3.10 or later is required. There are no runtime dependencies to
install.

### Demo

```bash
python3 -m microrca demo
```

This diagnoses the three bundled synthetic incidents. Output from a
representative run (timings vary by machine):

```text
=== INC-1042: Payment service latency spike (synthetic incident) ===

INC-1042 — root cause: payments (confidence 99%)
Diagnosis took 0.6 ms (under 3s)
Templates found: 5
Most likely root cause: payments (confidence 99%). Strongest signal is latency p95 ms. error rate z=41.0, latency p95 ms z=123.0, log burst rate z=34.0, saturation z=5.3.
Ranking:
  1. payments   score=22.266  confidence=99% top signal: latency_p95_ms
  2. database   score=11.736  confidence=59% top signal: latency_p95_ms
  3. checkout   score=7.557   confidence=38% top signal: latency_p95_ms
  4. gateway    score=3.362   confidence=17% top signal: latency_p95_ms
Expected cause: payments — CORRECT
```

The remaining two incidents are reported in the same format:
INC-1043 identifies `checkout` at 98% confidence and INC-1044 identifies
`cache` at 89% confidence. All three match the expected cause recorded in
the synthetic data.

Two related commands are available:

```bash
python3 -m microrca demo --incident INC-1042   # one incident only
python3 -m microrca demo --paste               # log lines from stdin
```

With `--paste`, the pasted logs have no metrics of their own, so they are
scored against the synthetic INC-1042 metrics. The output states this
explicitly. `python3 demo.py` is kept as a compatibility wrapper around
the same demo command.

### HTTP API

```bash
python3 -m microrca serve            # http://127.0.0.1:8000
curl -s http://127.0.0.1:8000/health
```

Example response (uptime and counters vary):

```json
{"status": "ok", "service": "microrca", "version": "0.3.0", "uptime_seconds": 0.9, "requests_total": 0, "errors_total": 0}
```

To run a diagnosis, post the bundled example payload:

```bash
curl -s -X POST http://127.0.0.1:8000/diagnose \
  -H 'Content-Type: application/json' \
  --data @examples/incident-1042.json
```

For this payload the response reports `"root_cause": "payments"`,
`"confidence": 0.99`, `"under_3s": true` and `"templates_found": 5`,
with a ranking of `payments` (22.266), `database` (11.736), `checkout`
(7.557) and `gateway` (3.362). It also includes the top templates,
anomaly z-scores, an explanation, any warnings and a `request_id`.
`diagnosis_ms` is measured per request and varies.

### Library use

```python
from microrca import diagnose
from microrca.sample_data import INCIDENTS

inc = INCIDENTS["INC-1042"]          # synthetic incident
result = diagnose(inc["logs"], inc["current"], inc["baseline"], "INC-1042")
print(result["root_cause"], result["confidence"])   # payments 0.99
```

### Package installation

```bash
pip install .
microrca --version
microrca demo --incident INC-1042
microrca diagnose --input examples/incident-1042.json
microrca diagnose --logs /path/to/service.log   # logs only, no ranking
microrca website https://example.com --expect-text "Example Domain"
```

### Docker

```bash
docker build -t microrca:0.3.0 .
docker run --rm -p 127.0.0.1:8000:8000 microrca:0.3.0
# or: docker compose up --build
curl -s http://127.0.0.1:8000/health
```

The image is based on `python:3.12-slim`, runs as a non-root user and
includes a health check against `/health`. The Compose file binds the
port to localhost, drops all Linux capabilities and runs with a read-only
filesystem. Continuous integration builds the image and checks `/health`
on every push and pull request.

## Website health checks

MicroRCA can also find problems in a website itself, not only in the
backend services behind it. A check performs a real HTTP(S) GET request
(following redirects) and returns a structured health report. It is
available as a CLI command, an API endpoint and a library function, and
its result can be fed into the same four-signal diagnosis used for
backend services.

### What it checks

Each report contains the final status and status text, the redirect
chain, DNS, connect, TLS, time-to-first-byte and total timings (the
first four are for the final hop; total covers the whole check
including redirects), the content type, how many body bytes were read
(capped, with truncation reported), the page title when the response is
HTML, an optional expected-text check, and for HTTPS the TLS version
and the number of days until the certificate expires. Problems are
reported as findings with a severity (`critical`, `error` or
`warning`). The report's `ok` flag is false when any finding is
`critical` or `error`; warnings alone leave it true.

| Finding | Severity | Meaning |
| --- | --- | --- |
| `dns_failure`, `connection_failed`, `timeout` | critical | The site could not be reached at all |
| `tls_error`, `tls_certificate_invalid` | critical | TLS handshake or certificate verification failed |
| `cert_expired` | critical | The TLS certificate has expired |
| `server_error` | critical | Final status is 5xx |
| `client_error` | error | Final status is 4xx |
| `redirect_loop`, `too_many_redirects`, `invalid_redirect`, `blocked_redirect` | error/critical | Redirects never reach a usable page, or point at a blocked target |
| `expected_text_missing` | error | The expected text is not in the response body |
| `cert_expiring_soon` | error within 7 days, warning within 30 | Certificate expiry is near |
| `slow_ttfb`, `slow_total` | warning | Time to first byte over 1 s, or total check over 3 s (configurable in the library) |
| `missing_title`, `empty_body` | warning | HTML page with no title, or a successful but empty page |
| `mixed_content` | warning | HTTPS page referencing `http://` resources in `src`, `href` or `action` attributes |
| `insecure_redirect`, `unexpected_redirect` | warning | Redirect downgrades HTTPS to HTTP, or ends on a redirect status |

### What it cannot detect

A probe sees one page from one vantage point, the way a simple HTTP
client sees it. It does not run JavaScript, so client-side rendering
failures, broken scripts and most frontend bugs are invisible to it; it
cannot log in, submit forms or walk a user journey; and it says nothing
about other pages, regions or browsers. A healthy probe therefore does
not prove users are fine, and a failing probe does not by itself prove
the backend is at fault: DNS, TLS, hosting, a CDN, a redirect rule or a
frontend deployment can all break a website while every backend service
is healthy. That is why the probe is designed to be combined with
backend signals (see below) rather than treated as a verdict on its
own. There is also no HTTP proxy support: checks always connect
directly, so they do not work from networks that require an egress
proxy.

### Safety: SSRF protection

Fetching caller-supplied URLs is a server-side request forgery (SSRF)
surface, so the probe is built defensively:

- Only `http` and `https` URLs are accepted, and URLs containing
  credentials (`user:pass@host`) are rejected.
- The hostname is resolved first and every resolved address is
  validated. If any address is not globally routable (private,
  loopback, link-local including the cloud metadata address
  `169.254.169.254`, reserved, multicast, CGNAT or documentation
  ranges), the target is blocked before any connection is made. Local
  and metadata hostnames (`localhost`, `*.local`, `*.internal`,
  `metadata.google.internal`) are blocked by name as well.
- The connection is then made to one of those validated addresses
  directly, rather than re-resolving the hostname. For HTTPS, TLS
  still uses the original hostname for SNI and certificate
  verification, so pinning the address does not weaken TLS. This
  removes the usual DNS-rebinding time-of-check/time-of-use gap: the
  address that was validated is the address that is connected to.
  Every redirect hop is resolved, validated and pinned the same way,
  and a redirect to a blocked target is reported as a
  `blocked_redirect` finding instead of being followed.
- Residual risk, stated plainly: DNS answers are trusted at resolution
  time, so a hostile resolver can still point a public name at a
  different public address. For HTTPS, certificate verification is the
  control; plain HTTP has no equivalent. Operators who do not want the
  API to fetch URLs at all can disable the endpoint with
  `MICRORCA_WEBSITE_CHECKS=0`.
- A single overall deadline bounds the whole check, redirects are
  capped (5 by default), response headers are capped, and the body is
  read up to a cap (512 KB by default) with truncation reported rather
  than silently applied. Gzip/deflate bodies are decompressed under
  the same cap.
- If certificate verification fails, one extra handshake is made with
  verification disabled only to read the certificate dates, so an
  expired certificate is reported as expired. No HTTP request is sent
  on that connection and nothing from it is trusted.
- `--allow-private` (CLI) and `allow_private=True` (library) disable
  the address blocking for local testing only. The HTTP API never
  accepts this option from callers.

### Command line

```bash
microrca website https://example.com --expect-text "Example Domain" --timeout 5
microrca website https://example.com --json          # JSON report
microrca website http://127.0.0.1:8000/ --allow-private   # local testing
microrca website https://example.com --diagnose      # plus diagnosis
```

Exit codes: `0` when the site is healthy (warnings allowed), `1` when
it is unhealthy, and `2` for an invalid or blocked target. Verified
output against a local test server (timings vary by machine):

```text
$ microrca website http://127.0.0.1:18765/old --allow-private \
    --expect-text "Hello MicroRCA" --timeout 5
Website: http://127.0.0.1:18765/old
Status: 200 OK
Final URL: http://127.0.0.1:18765/
Redirect: 301 http://127.0.0.1:18765/old -> http://127.0.0.1:18765/
Timing: dns 0.0 ms, connect 0.0 ms, tls n/a, ttfb 0.3 ms, total 1.7 ms
Content: text/html; charset=utf-8, 83 bytes read
Title: Local Test Site
Expected text 'Hello MicroRCA': found
Findings: none
Result: HEALTHY
```

### Website check API

```bash
curl -s -X POST http://127.0.0.1:8000/website/check \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com", "expect_text": "Example Domain", "timeout": 5}'
```

A `200` response means the check ran; the body's `ok` flag and
`findings` list say whether the website is healthy. Invalid input
returns `400`, a blocked (non-public) target returns `403` with code
`blocked_target`, and a disabled endpoint returns `403` with code
`website_checks_disabled`. See [Website check](#website-check) in the
API reference for the request and response shape.

### Diagnosing a website with backend services

`website_signals(report)` maps a probe onto the four diagnosis signals:
a down or 5xx site is `error_rate` 1.0, a 4xx or missing expected text
is 0.5, a healthy site is 0.0, `latency_p95_ms` uses the probe's total
time, and `log_burst_rate` and `saturation` are 0.0 because a probe
observes neither. `diagnose_website` runs the probe and the existing
diagnosis together, with the website as one extra service:

```python
from microrca import diagnose_website

result = diagnose_website(
    "https://example.com",
    services_current={...},    # backend signals, as for diagnose()
    services_baseline={...},
)
print(result["website"]["ok"], result["website"]["findings"])
print(result["diagnosis"]["root_cause"])
print(result["interpretation"])
```

If a backend service ranks above the website, the website failure is
most likely a symptom of that backend cause. If the website itself
ranks first and no backend service is anomalous, the problem is more
likely at the edge: DNS, TLS, hosting, CDN, redirects or the frontend
deployment. The existing `diagnose` API is unchanged.


## API reference

All responses are JSON. Every response carries an `X-Request-Id` header
(echoed from the caller when supplied and valid, otherwise generated) and
an `X-Response-Time-Ms` header.

### Endpoints

| Endpoint | Description |
| --- | --- |
| `GET /` | Service information and endpoint list |
| `GET /health` | Liveness: status, version, uptime, request and error counters |
| `GET /ready` | Readiness: configuration valid and pipeline callable |
| `POST /diagnose` | Run a diagnosis |
| `POST /website/check` | Probe a website URL and report its health (absent from `GET /` when disabled) |

### Diagnose request

The request body must be JSON with `Content-Type: application/json`. A
complete example is provided in
[examples/incident-1042.json](examples/incident-1042.json). The shape is:

```json
{
  "incident_id": "INC-1042",
  "logs": ["2026-12-11T10:01:02Z payments ERROR payment timeout after 5000ms order_id=88412"],
  "services_current": {
    "payments": {"error_rate": 0.42, "latency_p95_ms": 5100,
                 "log_burst_rate": 18.0, "saturation": 0.98}
  },
  "services_baseline": {
    "payments": {"error_rate": {"mean": 0.01, "std": 0.01},
                 "latency_p95_ms": {"mean": 180, "std": 40},
                 "log_burst_rate": {"mean": 1.0, "std": 0.5},
                 "saturation": {"mean": 0.45, "std": 0.10}}
  }
}
```

Rules enforced by validation:

- `logs` and `services_current` are individually optional, but at least
  one must be non-empty. The aliases `log_lines`, `current` and `baseline`
  are accepted, but not together with their canonical names.
- Unknown fields and unknown signal names are rejected, not ignored.
- Signal values must be finite numbers of 0 or more. Baseline `std` must
  be 0 or more.
- A logs-only request succeeds with `root_cause: null` and a warning that
  ranking requires metrics. A metrics-only request ranks normally and
  warns that template evidence is empty.

### Diagnose response

A successful request returns `200` with a diagnosis object containing
`incident_id`, `diagnosis_ms`, `under_3s`, `templates_found`,
`top_templates`, `similar_incidents`, `anomalies`, `ranking`,
`root_cause`, `confidence`, `explanation`, `warnings` and `request_id`.
Each entry in `ranking` contains `service`, `score`, `confidence`,
`top_signal` and `evidence`.

### Website check

The request body must be JSON with `Content-Type: application/json`:

```json
{"url": "https://example.com", "expect_text": "Example Domain",
 "timeout": 5, "max_redirects": 5}
```

`url` is required. `expect_text`, `timeout` (seconds, capped by
`MICRORCA_WEBSITE_TIMEOUT_SECONDS`) and `max_redirects` are optional.
Unknown fields are rejected; in particular there is no `allow_private`
field, so API callers can never reach private or loopback targets. A
successful check returns `200` with the health report described in
[Website health checks](#website-health-checks): `url`, `final_url`,
`ok`, `status`, `status_text`, `redirects`, `redirect_count`,
`timings_ms`, `content_type`, `content_length`, `bytes_read`,
`body_truncated`, `title`, `title_present`, `expected_text`, `tls`,
`findings`, `error`, `checked_at`, the mapped four `signals`, and
`request_id`. A website that is down or broken is still a `200`: the
check succeeded, the website did not.

### Errors

Errors always have the shape
`{"error": {"code": "...", "message": "...", "request_id": "..."}}`.
Stack traces are never included in a response.

| Status | Code | Condition |
| --- | --- | --- |
| 400 | `invalid_json` | Body is not valid JSON |
| 400 | `validation_error` | Wrong types, unknown fields or signals, invalid values |
| 400 | `empty_input` | Neither logs nor metrics supplied |
| 403 | `blocked_target` | Website check target resolves to a non-public address |
| 403 | `website_checks_disabled` | `POST /website/check` called while `MICRORCA_WEBSITE_CHECKS=0` |
| 404 | `not_found` | Unknown route |
| 405 | `method_not_allowed` | Known route, wrong method (`Allow` header set) |
| 411 | `length_required` | Missing `Content-Length` |
| 413 | `payload_too_large` | Body, log lines, line length or service count over the configured limit |
| 415 | `unsupported_media_type` | `Content-Type` is not `application/json` |
| 500 | `internal_error` | Unexpected failure |

## Configuration

Configuration is read from environment variables only. There are no
secrets to configure. [.env.example](.env.example) contains a template
with the default values. Invalid values fail at startup with a clear
error.

| Variable | Default | Meaning |
| --- | --- | --- |
| `MICRORCA_HOST` | `127.0.0.1` | API bind host |
| `MICRORCA_PORT` | `8000` | API bind port (`0` selects an ephemeral port) |
| `MICRORCA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `MICRORCA_MAX_BODY_BYTES` | `1000000` | Maximum HTTP request body size |
| `MICRORCA_MAX_LOG_LINES` | `10000` | Maximum log lines per diagnosis |
| `MICRORCA_MAX_LINE_LENGTH` | `8192` | Maximum characters per log line |
| `MICRORCA_MAX_SERVICES` | `200` | Maximum services in current and baseline input |
| `MICRORCA_CORS_ORIGIN` | empty (CORS disabled) | One exact `http(s)` origin to allow |
| `MICRORCA_WEBSITE_CHECKS` | `1` | Set to `0` to disable `POST /website/check` entirely |
| `MICRORCA_WEBSITE_TIMEOUT_SECONDS` | `10` | Default and maximum website-check deadline |
| `MICRORCA_WEBSITE_MAX_REDIRECTS` | `5` | Redirects a website check will follow |
| `MICRORCA_WEBSITE_MAX_BODY_BYTES` | `524288` | Response body cap for website checks |

Logs are structured JSON lines written to stderr: one line per request
with `request_id`, `method`, `path`, `status` and `duration_ms`, plus a
diagnosis-completion line with `incident_id` and `root_cause`.

## Testing

The test suite uses the standard-library `unittest` framework and needs no
additional packages:

```bash
python3 -m unittest discover -s tests -v     # full suite, 121 tests
python3 -m unittest tests.test_pipeline      # original 24 pipeline tests
make test                                    # full suite, verbose
```

The suite is organised as follows:

| File | Coverage | Tests |
| --- | --- | --- |
| `tests/test_pipeline.py` | The original 24 pipeline tests: parser, retrieval, anomaly scoring, ranking and end-to-end diagnosis of the three synthetic incidents | 24 |
| `tests/test_validation.py` | Size limits, malformed input, NaN/Infinity/boolean rejection, empty input, determinism | 18 |
| `tests/test_api.py` | The HTTP server on an ephemeral port: health and readiness, routing, error codes, payload limits | 17 |
| `tests/test_config_cli.py` | Environment configuration parsing and the CLI | 11 |
| `tests/test_website.py` | Website probe against a local test server (status, redirects, timing, title, expected text, body cap, chunked/gzip), SSRF blocking with mocked DNS, TLS certificate reporting, CLI exit codes, API endpoint and disable flag | 51 |

Continuous integration (`.github/workflows/ci.yml`) runs the suite on
Python 3.10 to 3.13, smoke-tests the demo and the installed `microrca`
command, and builds the Docker image and checks `/health`, on every push
and pull request.

## Deployment

- The API provides no authentication, TLS or rate limiting. Run it behind
  a reverse proxy or API gateway that provides those controls, and keep
  the default localhost bind unless such a proxy is in place. See
  [SECURITY.md](SECURITY.md).
- The server is threaded (`ThreadingHTTPServer`), shuts down gracefully
  on SIGINT and SIGTERM, and holds no state beyond in-memory request
  counters. It can be replicated behind a load balancer. `/health` and
  `/ready` are the liveness and readiness probes.
- Responses echo caller-supplied log examples in `top_templates`. Treat
  responses with the same care as the input logs.
- Nothing is persisted. There is no database, cache or queue to operate.
- `POST /website/check` fetches caller-supplied URLs. Private, loopback
  and metadata targets are blocked and the connection is pinned to a
  validated address (see [Safety: SSRF protection](#safety-ssrf-protection)),
  but it is still an outbound-request feature: disable it with
  `MICRORCA_WEBSITE_CHECKS=0` if the deployment does not need it, and
  apply the same authentication and rate limiting as the rest of the
  API.

## Project structure

```text
microrca/
  __init__.py       Public API: diagnose, check_website, Config, errors
  diagnose.py       Orchestrator: validate, parse, retrieve, rank, explain
  parser.py         Log template mining (stand-in for Drain3)
  retrieval.py      TF-IDF retrieval (stand-in for Sentence-BERT)
  anomaly.py        Four-signal z-score anomaly scoring (stand-in)
  ranker.py         Weighted ranking with knowledge boost (stand-in)
  validation.py     Input validation and size limits
  config.py         Environment configuration (MICRORCA_*)
  errors.py         Typed errors with stable codes and HTTP statuses
  observability.py  Structured JSON logging
  website.py        Website health probe with SSRF protection
  api.py            HTTP API on the standard library, no framework
  cli.py            microrca serve, demo, diagnose and website commands
  sample_data.py    Three synthetic incidents
data/incidents.py   Compatibility re-export of the synthetic incidents
demo.py             Compatibility wrapper for the demo command
examples/           Example API payload (synthetic incident INC-1042)
tests/              121 tests: the original 24 pipeline tests plus 97 more
Dockerfile          Container image definition
docker-compose.yml  Single-host deployment
Makefile            Test, demo, serve, lint and Docker targets
.github/workflows/  Continuous integration
```

## Limitations

- **Stand-in models.** Template mining is variable masking and grouping,
  not Drain3. Retrieval is TF-IDF, not Sentence-BERT. Anomaly scoring is
  z-scores, not Isolation Forest and an LSTM-Autoencoder. Ranking is
  hand-weighted, not a trained XGBoost model. Behaviour on real
  production logs will differ from the original system.
- **Synthetic data only.** The three incidents, their metrics and the
  knowledge-base signatures were created for this repository. Confidence
  values are heuristic scores capped at 0.99, not calibrated
  probabilities. A correct diagnosis in the demo means the result matches
  the expected cause recorded in the synthetic data.
- **Small knowledge base.** The failure-signature table is hand-written
  and tuned to the synthetic incidents. It should not be expected to
  generalise to unseen failure modes.
- **No authentication, TLS or rate limiting** in the API itself. See
  [Deployment](#deployment) and [SECURITY.md](SECURITY.md).
- **No persistence or streaming ingestion.** Each diagnosis is a single
  request and response over a bounded batch of logs and metrics.
- **Website probe limits.** One page, one vantage point, no JavaScript
  execution, no login or form flows, and no HTTP proxy support. A
  single probe mapped to `error_rate`/`latency_p95_ms` is a coarse
  symptom sample, not a metric window. See
  [What it cannot detect](#what-it-cannot-detect).

## Roadmap

Each stand-in sits behind the function signatures the corresponding model
would use, so replacing one is a localised change:

1. **Drain3.** Replace the internals of `parser.parse_logs` with a
   `drain3.TemplateMiner`, keeping the `Template` return shape.
2. **Sentence-BERT.** Replace `retrieval.embed` and `retrieval.build_index`
   with sentence-transformers embeddings and cosine search, or a vector
   database once the incident corpus outgrows memory.
3. **Isolation Forest and LSTM-Autoencoder.** Train on baseline windows
   per service, keeping the output shape of `anomaly.score_all` so the
   ranker is unchanged. This requires representative normal-traffic data
   for validation.
4. **XGBoost ranker.** Train on labelled past incidents using the four
   signals plus retrieval and knowledge-base features, replacing the
   weighted scoring in `ranker.py` while keeping the `RankedCause` shape
   and evidence fields.
5. **Real incident corpus.** Replace `sample_data` and the hand-written
   `KNOWLEDGE_BASE` with retrieved, labelled past incidents, and measure
   accuracy and latency on held-out data before quoting any figure.
6. **Hardening for real traffic.** Authentication, rate limiting,
   request-size tuning against real log volumes, metrics export (for
   example Prometheus) and load testing.

Dependencies for the real models would be added under the `models`
optional extra in `pyproject.toml`, keeping the default installation
dependency-free.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and change
guidelines. In summary: keep the original 24 pipeline tests passing, add
tests for every behaviour change, validate all caller input, and describe
the stand-in models as stand-ins.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and for
the known limits of the HTTP API, including the absence of authentication,
TLS and rate limiting in the service itself, and the SSRF protections and
residual risks of the website-check endpoint.

## Licence

This project is licensed under the MIT License. See [LICENSE](LICENSE)
for the full text.
