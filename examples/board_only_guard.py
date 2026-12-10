#!/usr/bin/env python3
"""Backward-compatible wrapper delegating to skills/llm-kaneki-meeting/scripts/board_only_guard.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_TARGET = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "llm-kaneki-meeting"
    / "scripts"
    / "board_only_guard.py"
)
_SPEC = importlib.util.spec_from_file_location("_llm_kaneki_board_only_guard", _TARGET)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)

globals().update({k: v for k, v in vars(_MOD).items() if k != "__name__"})

if __name__ == "__main__":
    raise SystemExit(_MOD.main())
