"""Backwards-compatible re-export.

The synthetic incidents now live in ``microrca.sample_data`` so the
installed package is self-contained; this module keeps the original
``from data.incidents import INCIDENTS`` import working.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from microrca.sample_data import INCIDENTS  # noqa: E402,F401

__all__ = ["INCIDENTS"]
