#!/usr/bin/env bash
# Run the project's validation suites and report a summary.
#
#   scripts/validate.sh            # everything; live and integration skip if services are down
#   scripts/validate.sh --static   # lint, format, types, and unit tests only
#
# Live tests need the API at API_URL (default http://localhost:8000):
#   uv run python api_server.py
# Integration tests need OpenSearch on localhost:9200 and Ollama on localhost:11434.
# Eval tests read the cached scores in eval/ and need no services.

set -u
cd "$(dirname "$0")/.." || exit 2

STATIC_ONLY=0
if [ "${1:-}" = "--static" ]; then
    STATIC_ONLY=1
fi

FAILURES=()
RESULTS=()

run_step() {
    local name="$1"
    shift
    echo ""
    echo "== ${name}"
    if "$@"; then
        RESULTS+=("PASS  ${name}")
    else
        RESULTS+=("FAIL  ${name}")
        FAILURES+=("${name}")
    fi
}

run_step "ruff check" uv run ruff check .
run_step "ruff format --check" uv run ruff format --check .
run_step "mypy" uv run mypy .
run_step "unit tests" uv run pytest tests/unit -q
run_step "eval (cached scope scores)" uv run pytest tests/eval -m eval -q

if [ "$STATIC_ONLY" -eq 0 ]; then
    run_step "integration tests" uv run pytest tests/integration -q
    run_step "live API regressions" uv run pytest tests/live -m live -q
fi

echo ""
echo "== Summary"
for line in "${RESULTS[@]}"; do
    echo "  $line"
done

if [ "${#FAILURES[@]}" -gt 0 ]; then
    echo ""
    echo "Failed: ${FAILURES[*]}"
    exit 1
fi
echo ""
echo "All steps passed."
exit 0
