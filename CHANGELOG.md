# Changelog

All notable changes to MicroRCA are recorded in this file.

## 0.3.0

- Added website health checks (`microrca/website.py`, standard library
  only): `microrca website <url>` CLI command, `POST /website/check`
  API endpoint and `check_website` / `diagnose_website` /
  `website_signals` library functions. A check reports final status,
  redirect chain, DNS/connect/TLS/TTFB/total timings, capped response
  size, content type, title, optional expected text, TLS certificate
  expiry and severity-rated findings (down, 5xx/4xx, slow, redirect
  loop, missing title/text, expiring certificate, mixed content).
- SSRF protection for the probe: http/https only, credentials in URLs
  rejected, every resolved address validated (private, loopback,
  link-local, reserved and other non-public ranges blocked, including
  cloud metadata addresses), and the connection pinned to a validated
  address with TLS SNI/certificate verification against the original
  hostname. `--allow-private` exists for local CLI/library testing
  only; the API never accepts it and can be disabled entirely with
  `MICRORCA_WEBSITE_CHECKS=0`.
- Website results map onto the existing four diagnosis signals, so a
  failing website can be diagnosed alongside backend services without
  changing the `diagnose` API.
- Test suite expanded to 121 tests (51 new website tests using a local
  test server and mocked DNS).

## 0.2.0

- Hardened the pipeline: type hints, docstrings, strict input validation
  with size limits, deterministic ordering, structured JSON logging and
  environment-based configuration.
- Added a zero-dependency HTTP API on the standard-library `http.server`:
  `GET /`, `GET /health`, `GET /ready` and `POST /diagnose`, with JSON
  errors, request identifiers, timing headers and graceful shutdown.
- Added the `microrca` CLI (`serve`, `demo`, `diagnose`) and the
  `python -m microrca` entry point. `demo.py` is kept as a compatibility
  wrapper.
- Added packaging: `pyproject.toml`, a Dockerfile (non-root user, health
  check), Docker Compose, a Makefile, GitHub Actions CI and
  `.env.example`.
- Expanded the test suite beyond the original 24 pipeline tests with API,
  validation, configuration and CLI coverage (70 tests in total).
- Moved the synthetic incidents into the package
  (`microrca.sample_data`); `data.incidents` re-exports them for
  compatibility.

## 0.1.0

- Initial implementation of the pipeline design: Drain-style template
  mining, TF-IDF retrieval, four-signal anomaly scoring and weighted
  ranking over three synthetic incidents, using dependency-free stand-in
  models.
- 24 pipeline tests, all passing. All three synthetic incidents are
  diagnosed with the expected root cause.
