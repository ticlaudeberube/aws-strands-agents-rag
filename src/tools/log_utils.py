"""Helpers for logging user input without writing its text."""

from __future__ import annotations

import hashlib


def describe_text(text: str) -> str:
    """Summarise user text for logs: its length and a short SHA-256 digest.

    Use this instead of logging question or query text. The digest lets operators
    match repeated inputs without storing the content.
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"len={len(text)} sha256={digest}"
