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
| Archivo font | SIL OFL 1.1 | Fine | Nothing |

PDF code lives only in `backend/app/services/documents/` and `backend/app/services/detection/`, so a
library switch stays contained.

## AI providers

- Paid tiers on every key used with client drawings (free tiers may train on inputs).
- Obtain client permission for sending drawings to Jev, Gemini, and Claude. Uploads queue Jev analysis when its key is configured.
- Rotate every key that was ever shared in chat, email or screenshots.
- Set `AI_DAILY_BUDGET_USD` (0 means no limit). Re-check the prices in
  `backend/app/services/ai/pricing.py` against the provider pages listed there; a model missing from
  that table is reported as "unpriced" and does not count toward the budget.

## Build

- Build images from pypi.org, not a mirror (`PIP_INDEX_URL` unset).

## Config and security

- `ENV=production`. The app then refuses to start with the default database password or `AI_MOCK=true`
  (and, in every environment, without a `JWT_SECRET` of 32+ random characters).
- Cap request bodies at the reverse proxy too (e.g. nginx `client_max_body_size 301m`). The app turns
  away an oversized upload from its `Content-Length` before reading it, but a chunked body without one is
  only stopped after it has been received.
- The browser login is an `HttpOnly`, `SameSite=Lax` cookie (and `Secure` outside `ENV=dev`, so serve
  over HTTPS). Serve the app and the API on the same site (e.g. `app.example.com` and
  `api.example.com`), or browsers treat the cookie as third-party and drop it. Set `CORS_ORIGINS` to the
  app's exact origin: changes sent with the cookie from any other origin are refused.

## Added with the current system

- Set `SMTP_*` and `APP_URL` so "Forgot password?" sends real email (without them the link is only logged).
- Keep `MAX_UPLOAD_MB` and `MAX_PDF_PAGES` in step with the proxy limit and the server's memory: four pages are
  rendered at once (each a few hundred MB for a very large sheet).
- `AI_PARALLEL` (default 4) sends that many pages to the model at once; lower it if a provider rate-limits you.
- Replaced uploads are archived, not deleted: plan storage grows. Delete a project to free its files.
- Back up both PostgreSQL databases (application and context) and the storage volume together.
