"""Vercel Python FastAPI entrypoint (Fluid Compute)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from api_server import _ensure_initialized, app

_ensure_initialized()
