#!/bin/sh
# OCR every markup page, one page per process: PaddleOCR's memory grows with each page,
# so a fresh process per page keeps it bounded. Safe to stop and rerun; it resumes.
#   sh backend/scripts/ocr_markups.sh <plan-set-slug> [<plan-set-slug> ...]
cd "$(dirname "$0")/../.."
for slug in "$@"; do
  tries=0
  while [ $tries -lt 120 ]; do
    tries=$((tries + 1))
    docker compose run --rm -T -e PAGES_PER_RUN=1 backend python scripts/benchmark_plansets.py markups "$slug" 2>&1 \
      | grep "markups p" || true
    python3 -c "import json,sys; sys.exit(0 if json.load(open('data/benchmark/$slug/markups.json')).get('done') else 1)" 2>/dev/null && break
  done
done
