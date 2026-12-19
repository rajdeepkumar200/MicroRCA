# Changelog

All notable changes to MicroRCA are recorded in this file.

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
