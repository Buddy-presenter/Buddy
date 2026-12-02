"""Offline scoring of the reset-request probe: the same rules as the future-plans probe."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "future_plans_score", Path(__file__).resolve().parents[1] / "future-plans" / "score.py"
)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

summarize = _module.summarize
render = _module.render
