"""Score the labelled scope sets once and cache the similarities for offline checks.

For every question this stores the best anchor similarity of the question on its
own (``s``) and, for follow-ups, of the prior user turn joined to it (``j``). The
floor decisions in ``tests/eval/test_scope_floor.py`` are computed from these
values, so the check runs without Ollama or AWS.

Usage:
    uv run python scripts/score_scope_sets.py --mode local
    uv run python scripts/score_scope_sets.py --mode serverless   # calls Bedrock

Writes ``eval/scope_scores_<mode>.json``. Re-run after changing the embedding model,
the anchors, or the labelled sets.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

SETS = {
    "tuning": PROJECT_ROOT / "eval" / "scope_labels.jsonl",
    "heldout": PROJECT_ROOT / "eval" / "scope_heldout.jsonl",
    "continuation": PROJECT_ROOT / "eval" / "scope_continuation.jsonl",
}


def _load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _build_client(mode: str):  # type: ignore[no-untyped-def]
    if mode == "serverless":
        os.environ["DEPLOYMENT_MODE"] = "serverless"
        from src.tools.bedrock_client import BedrockClient

        from src.config.settings import Settings

        return BedrockClient(Settings())
    from src.tools.ollama_client import OllamaClient

    return OllamaClient()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["local", "serverless"], required=True)
    args = parser.parse_args()

    from src.agents import guardrails
    from src.agents.guardrails import ScopeGate
    from src.config.settings import Settings

    client = _build_client(args.mode)
    threshold = Settings().resolved_scope_threshold if args.mode == "local" else 0.35
    if args.mode == "serverless":
        os.environ["DEPLOYMENT_MODE"] = "serverless"
        threshold = Settings().resolved_scope_threshold
    gate = ScopeGate(embed=client.embed_text, threshold=threshold)
    anchors = gate._anchors()

    def best(vector: list[float]) -> float:
        return max(guardrails._cosine(vector, anchor) for anchor in anchors)

    result: dict = {"mode": args.mode, "threshold": threshold, "sets": {}}
    for name, path in SETS.items():
        rows = []
        for row in _load(path):
            history = row.get("history") or []
            s = best(client.embed_text(row["question"]))
            j = None
            prior = next((m["content"] for m in reversed(history) if m.get("role") == "user"), None)
            if prior:
                j = best(client.embed_text(f"{prior} {row['question']}"))
            rows.append(
                {"id": row["id"], "label": row["label"], "fu": j is not None, "s": s, "j": j}
            )
        result["sets"][name] = rows
        print(f"{name}: scored {len(rows)} questions", flush=True)

    out = PROJECT_ROOT / "eval" / f"scope_scores_{args.mode}.json"
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(f"wrote {out.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
