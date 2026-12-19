# Security policy

## Reporting a vulnerability

Please report suspected vulnerabilities privately to the repository owner,
for example through GitHub private vulnerability reporting, rather than
opening a public issue. Include the affected endpoint or function, a
minimal reproduction and the impact you observed.

## Scope and known limits

- The HTTP API has no authentication, no TLS and no rate limiting. It is
  intended to run behind a reverse proxy or API gateway that provides
  those controls. Do not expose it directly to the internet.
- Request bodies, log lines and service counts are size-limited through
  the `MICRORCA_MAX_*` settings. Oversized input is rejected, not
  truncated.
- The service holds no secrets and reads no credentials. Configuration is
  limited to the `MICRORCA_*` variables listed in `.env.example`.
- Diagnosis output echoes caller-supplied log examples in
  `top_templates`. Treat responses with the same care as the logs sent
  in, as they may contain sensitive strings from the input.
- Error responses never include stack traces. Internal failures return a
  generic `internal_error` with a request identifier for log correlation.

## Supported versions

Only the latest version on the default branch is supported.
