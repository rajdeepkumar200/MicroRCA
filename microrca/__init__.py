"""MicroRCA — root-cause analysis for microservice incidents.

This package is an independent implementation of the MicroRCA pipeline
design (log template mining, semantic retrieval, anomaly detection and
four-signal root-cause ranking). The original system was built at
Megaviz, Hyderabad, during an AI internship from June to August 2026;
its code is not in this repository. The pipeline stages here are
lightweight, dependency-free stand-ins running on synthetic data. See
README.md, "Background and scope", for the differences.
"""

from .config import Config
from .diagnose import diagnose
from .errors import (BlockedTargetError, ConfigurationError,
                     MicroRCAError, PayloadTooLargeError,
                     ValidationError)
from .website import check_website, diagnose_website, website_signals

__version__ = "0.3.0"

__all__ = [
    "diagnose",
    "check_website",
    "diagnose_website",
    "website_signals",
    "Config",
    "MicroRCAError",
    "ValidationError",
    "PayloadTooLargeError",
    "BlockedTargetError",
    "ConfigurationError",
    "__version__",
]
