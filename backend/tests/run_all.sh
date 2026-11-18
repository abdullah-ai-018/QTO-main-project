#!/bin/sh
# Run every integration test inside the backend container:
#   docker compose exec backend sh tests/run_all.sh
# Each test seeds its own demo project and talks to the running API on localhost:8000.
# No API keys are needed: AI calls are mocked inside the tests.
cd /app
status=0
for t in tests/integration/*.py; do
  printf '%-45s ' "$t"
  out=$(python "$t" 2>&1)
  if echo "$out" | grep -q "^FAIL\|Traceback"; then
    echo "FAILED"; echo "$out" | grep -E "^FAIL|Error|Traceback" | head -5; status=1
  else
    echo "$out" | grep -E "^ALL " | tail -1
  fi
done
exit $status
