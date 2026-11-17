"""Tests for log redaction of user input (roadmap item 3)."""

from __future__ import annotations

import re
from pathlib import Path

from src.tools.log_utils import describe_text

REPO_ROOT = Path(__file__).resolve().parents[3]

# A logger call at INFO or higher whose arguments reference user input.
_USER_TEXT_LOG = re.compile(
    r"logger\.(info|warning|error|exception|critical)\(.*"
    r"(\{\s*(question|query|prompt|answer)\b|,\s*(question|query|prompt|answer)\s*[,)])"
)


def test_describe_text_hides_content() -> None:
    summary = describe_text("What is the secret passphrase?")
    assert "secret" not in summary
    assert "passphrase" not in summary
    assert summary.startswith("len=30 sha256=")


def test_describe_text_is_stable_and_distinguishes_inputs() -> None:
    assert describe_text("same") == describe_text("same")
    assert describe_text("first") != describe_text("second")


def test_no_user_text_in_info_or_higher_logs() -> None:
    """Fails if a logger call at INFO or higher interpolates question or query text."""
    offenders: list[str] = []
    files = list((REPO_ROOT / "src").rglob("*.py")) + [REPO_ROOT / "api_server.py"]
    for path in files:
        if "__pycache__" in path.parts:
            continue
        for lineno, line in enumerate(path.read_text().splitlines(), start=1):
            if _USER_TEXT_LOG.search(line) and "describe_text" not in line:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert offenders == [], "user text logged at INFO or higher:\n" + "\n".join(offenders)
