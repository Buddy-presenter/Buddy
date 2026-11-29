"""The nightly quality canary fails when decisions get worse (#263). No real Jev calls."""

import asyncio
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def canary():
    spec = importlib.util.spec_from_file_location(
        "quality_canary", ROOT / "scripts/quality_canary.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DoNothing:
    """A decider that never acts: every action, slide and search sentence is a miss."""

    def __init__(self, *_args, **_kwargs):
        pass

    async def select(self, _passage):
        from buddy_api.agent_provider import Selection

        return Selection(choice="c0", reason="stay", confidence=0.9, evidence=())

    async def aclose(self):
        pass


def test_a_regressed_decider_fails_the_canary(monkeypatch, tmp_path):
    module = canary()
    monkeypatch.setattr(module, "JevDecisionProvider", DoNothing)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(sys, "argv", ["canary", "--output", str(tmp_path / "s.json")])
    assert asyncio.run(module.main()) == 1
    summary = (tmp_path / "s.json").read_text()
    assert "below floor" in summary


def test_without_a_key_it_refuses_to_run(monkeypatch):
    module = canary()
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["canary"])
    assert asyncio.run(module.main()) == 2


def test_navigation_labels_match_any_slide_tool():
    module = canary()
    assert module.expected_matches("next_slide@q4", "slide@q4")
    assert not module.expected_matches("next_slide@q4", "slide@team")
