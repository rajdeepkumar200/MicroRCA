#!/usr/bin/env python3
"""MicroRCA demo command (thin wrapper over ``microrca demo``).

Diagnoses the built-in synthetic incidents, or logs pasted on stdin
with ``--paste``. Kept for backwards compatibility; new code should use
``python -m microrca demo`` or the installed ``microrca`` command.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from microrca.cli import main  # noqa: E402


if __name__ == "__main__":
    argv = ["demo"] + sys.argv[1:]
    raise SystemExit(main(argv))
