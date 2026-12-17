# Production checklist

Things that are fine for local development but must be done before real users (production or a
client pilot) can reach the app over the network.

## Licenses (buy before launch)

| Package | License | Local dev | Before production |
|---|---|---|---|
| PyMuPDF (`fitz`) | AGPL-3.0 or Artifex commercial | Fine | **Buy the Artifex commercial license** (decided), or switch PDF code to pypdfium2 |
| PaddleOCR / PaddlePaddle | Apache-2.0 | Fine | Keep the NOTICE files |
| OpenCV, Shapely, NumPy | Apache-2.0 / BSD | Fine | Nothing |
| Next.js, React, Konva | MIT | Fine | Nothing |
| Plus Jakarta Sans | SIL OFL 1.1 | Fine | Keep the font license |

PDF code lives only in `backend/app/services/documents/` and `backend/app/services/detection/`, so a
library switch stays contained.

## AI providers

- Paid tiers on every key used with client drawings (free tiers may train on inputs).
- Obtain client permission for sending drawings to Jev, Gemini, and Claude. Uploads queue Jev analysis when its key is configured.
- Rotate every key that was ever shared in chat, email or screenshots.
- Set `AI_DAILY_BUDGET_USD` (0 means no limit). Re-check the prices in
  `backend/app/services/ai/pricing.py` against the provider pages listed there; a model missing from
  that table is reported as "unpriced". With a positive daily budget, unknown models and unresolved unpriced spend
  stop further paid work. Capped requests serialize per company and page calls check/book spend one at a time.
  An already-started provider call can exceed the remaining amount; use provider billing caps for a hard monetary ceiling.

## Build

- Build images from pypi.org, not a mirror (`PIP_INDEX_URL` unset).

## Config and security

- `ENV=production`. The app then refuses to start with either database's default password or `AI_MOCK=true`.
  Set matching database passwords and URL-encoded connection URLs. PostgreSQL initialization variables only apply to new volumes.
- Cap request bodies at the reverse proxy too (e.g. nginx `client_max_body_size 301m`). The app turns
  away an oversized upload from its `Content-Length` before reading it, but a chunked body without one is
  only stopped after it has been received.
- The app has no login. Put it behind your own access control (VPN, reverse-proxy auth) before exposing it. Set `CORS_ORIGINS` to the
  app's exact origin so browser writes are accepted.

## Added with the current system

- Keep `MAX_UPLOAD_MB` and `MAX_PDF_PAGES` in step with the proxy limit and the server's memory: four pages are
  rendered at once (each a few hundred MB for a very large sheet).
- `AI_PARALLEL` (default 4) sends that many pages to the model at once; lower it if a provider rate-limits you.
- Replaced uploads are archived, not deleted: plan storage grows. Delete a project to free its files.
- Back up both PostgreSQL databases (application and context) and the storage volume together.
  Pause backend, worker, renderer and indexer writes for one consistent backup set. Keep the two `pg_dump -Fc`
  archives and the storage archive under the same backup identifier, outside Git and with restricted access.
  Restore with `pg_restore --exit-on-error` into separate databases and extract storage into a separate volume;
  compare all table data and file hashes before a recovery cutover. Never restore over the live databases as a test.
  On 2026-12-15 the isolated verification stack restored all 18 application tables, 9 context tables and 74 storage
  files with identical data/file hashes. This validates the procedure, not an offsite backup or its future schedule.
