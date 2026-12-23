#!/usr/bin/env python3
"""Executable entrypoint for mcp-diet."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp_diet.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
