"""Isolated core engine package for BazaarSkinLite."""

from __future__ import annotations

import sys
from pathlib import Path

_CORE_DIR = str(Path(__file__).resolve().parent)
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)
