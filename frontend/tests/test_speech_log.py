"""Spoken words are logged with live decisions by default, and can be turned off (#300)."""

import os
import subprocess
import sys

PROBE = (
    "import time\n"
    "from buddy_desktop.agent_loop import _said\n"
    "from buddy_desktop.transcript_context import ContextSegment, ContextSnapshot\n"
    "segment = ContextSegment('a', 1, 'next slide', True, 0, 1, time.monotonic_ns())\n"
    "now = time.monotonic_ns()\n"
    "print(_said(ContextSnapshot('s', 1, 1, 'x', 'en-US', (segment,), now, True)))\n"
)


def said_with(value):
    # A fresh interpreter: the switch is read once, when Buddy starts.
    environment = {key: item for key, item in os.environ.items() if key != "BUDDY_LOG_SPEECH"}
    if value is not None:
        environment["BUDDY_LOG_SPEECH"] = value
    environment["PYTHONPATH"] = os.pathsep.join(sys.path)
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout.strip()


def test_words_are_logged_by_default():
    assert said_with(None) == "said='next slide'"


def test_zero_turns_the_words_off():
    assert said_with("0") == ""
