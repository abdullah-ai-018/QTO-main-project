#!/bin/sh
# Run every integration test inside the backend container:
#   docker compose exec backend sh tests/run_all.sh
# Each test seeds its own demo project and talks to the running API on localhost:8000.
# No API keys are needed: AI calls are mocked inside the tests.
cd /app || exit 1
status=0
for t in tests/integration/*.py; do
  printf '%-45s ' "$t"
  if out=$(python "$t" 2>&1); then
    echo "PASSED"
  else
    echo "FAILED"
    printf '%s\n' "$out"
    status=1
  fi
done
exit $status
