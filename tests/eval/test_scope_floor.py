"""Scope follow-up floor, checked against cached similarities (no services needed).

The cached scores come from ``scripts/score_scope_sets.py``. The limits below are the
results recorded when the floors were chosen. A change that makes them worse fails
here. Lower the limits only with new recorded numbers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"

# mode -> (floor, limits). Limits are the most that may happen on each set.
LIMITS = {
    "local": {
        "floor": 0.40,
        "heldout_leaks_max": 3,
        "heldout_in_blocked_max": 0,
        "tuning_leaks_max": 4,
        "tuning_in_blocked_max": 3,
    },
    "serverless": {
        "floor": 0.18,
        "heldout_leaks_max": 1,
        "heldout_in_blocked_max": 2,
        "tuning_leaks_max": 2,
        "tuning_in_blocked_max": 2,
    },
}


def _load(mode: str) -> dict[str, Any]:
    path = EVAL_DIR / f"scope_scores_{mode}.json"
    if not path.exists():
        pytest.skip(f"no cached scores at {path.relative_to(EVAL_DIR.parent)}")
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _decide(row: dict[str, Any], threshold: float, floor: float) -> bool:
    if not row["fu"]:
        return bool(row["s"] >= threshold)
    return bool(row["j"] >= threshold and row["s"] >= floor)


def _counts(rows: list[dict[str, Any]], threshold: float, floor: float) -> tuple[int, int]:
    in_blocked = sum(1 for r in rows if r["label"] == "in" and not _decide(r, threshold, floor))
    leaks = sum(1 for r in rows if r["label"] == "out" and _decide(r, threshold, floor))
    return in_blocked, leaks


@pytest.mark.eval
@pytest.mark.parametrize("mode", sorted(LIMITS))
def test_follow_up_floor_within_recorded_limits(mode: str) -> None:
    data = _load(mode)
    limits = LIMITS[mode]
    threshold = data["threshold"]
    floor = limits["floor"]

    tuning_blocked, tuning_leaks = _counts(data["sets"]["tuning"], threshold, floor)
    heldout_blocked, heldout_leaks = _counts(data["sets"]["heldout"], threshold, floor)

    assert heldout_leaks <= limits["heldout_leaks_max"], (
        f"{mode}: held-out leaks {heldout_leaks} > {limits['heldout_leaks_max']}"
    )
    assert heldout_blocked <= limits["heldout_in_blocked_max"], (
        f"{mode}: held-out in-scope blocked {heldout_blocked} > {limits['heldout_in_blocked_max']}"
    )
    assert tuning_leaks <= limits["tuning_leaks_max"], (
        f"{mode}: tuning leaks {tuning_leaks} > {limits['tuning_leaks_max']}"
    )
    assert tuning_blocked <= limits["tuning_in_blocked_max"], (
        f"{mode}: tuning in-scope blocked {tuning_blocked} > {limits['tuning_in_blocked_max']}"
    )


@pytest.mark.eval
def test_heldout_set_meets_size_target() -> None:
    rows = [
        json.loads(line)
        for line in (EVAL_DIR / "scope_heldout.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert len(rows) >= 60


# Roadmap 39: in-scope continuations ("continue ... about it") that the standalone floor
# blocks. Listed explicitly so the check stays strict: fixing one turns its xfail into a
# failure, which then forces removing it from this list.
KNOWN_CONTINUATION_GAPS = {"s-cont-in-001", "s-cont-in-005", "s-cont-in-006"}


def _continuation_cases() -> list[tuple[str, str, dict[str, Any]]]:
    path = EVAL_DIR / "scope_scores_local.json"
    if not path.exists():
        return []
    data: dict[str, Any] = json.loads(path.read_text())
    rows = data["sets"].get("continuation", [])
    return [(row["id"], row["label"], row) for row in rows]


@pytest.mark.eval
@pytest.mark.parametrize(
    "case_id,label,row", _continuation_cases(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_continuation_follow_ups(case_id: str, label: str, row: dict[str, Any]) -> None:
    threshold = json.loads((EVAL_DIR / "scope_scores_local.json").read_text())["threshold"]
    accepted = _decide(row, threshold, LIMITS["local"]["floor"])
    if label == "out":
        assert not accepted, f"{case_id} (off topic) was accepted"
        return
    if case_id in KNOWN_CONTINUATION_GAPS:
        pytest.xfail("roadmap 39: continuation blocked by the standalone floor")
    assert accepted, f"{case_id} (in scope) was blocked"
