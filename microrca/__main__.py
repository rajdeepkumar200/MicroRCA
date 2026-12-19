"""Allow ``python -m microrca serve|demo|diagnose``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
