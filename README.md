
# QTO wall review

QTO renders architectural PDFs page by page and lets an estimator review AI-identified walls on the original drawing. Wall detections, annotations, and estimator decisions are stored separately from manual takeoff quantities and existing exports.

Each uploaded PDF also has searchable [document context](docs/DOCUMENT_CONTEXT.md) in a separate PostgreSQL database.

## Run locally

1. Copy `.env.example` to `.env` if you do not already have one. Generate a random `JWT_SECRET` of at least 32 characters. Keep keys in `.env`.
2. Set `TYPESAFE_API_KEY`, `GEMINI_API_KEY`, and `ANTHROPIC_API_KEY`. Use model IDs enabled for your accounts in `JEV_MODEL`, `GEMINI_MODEL`, and `CLAUDE_MODEL` or the optional `WALL_CHECK_TIER2` verifier override. Leave `AI_MOCK=false` for the live workflow. Jev needs image access enabled. Set `AI_DAILY_BUDGET_USD` if you want the app to stop starting further work once recorded spend reaches the limit.
3. Run `docker compose up --build`, then open [QTO](http://localhost:3000). The API and Celery worker use PostgreSQL, Redis, and the shared PDF storage volume.
4. Upload a PDF that contains a floor plan and wall information. The worker renders the PDF and queues Jev page classification and wall information extraction when configured. Use **Analyze wall information** on the project page for an existing upload or **Retry analysis** after a failure.
5. Open a classified floor plan, select **AI walls**, and start the page run. Jev locates every printed wall tag from the catalog on the plan (text layer, then OCR, then image) and marks each one. The app verifies a clear printed scale on vector PDF pages automatically. Calibrate scans or manually confirm ambiguous scales before resuming.
6. Toggle **Jev detection** and **Wall annotations** independently. Gemini proposes visible wall boundaries and the project color is applied to each known type. Claude compares the result to the clean plan and source information. Select a wall to inspect its evidence and choose **Keep Wall**, **Remove Wall**, **Change Wall Type**, or **Request Reverification**. Review decisions and their history are saved as you make them.

Use **Rescan wall coverage** to run the improved Jev search on an already processed page with gaps. Existing decisions and original red observations stay on the sheet.

Jev provides typed choices, probabilities, and image boxes. QTO uses existing PDF text or cached OCR for the literal wording of wall schedules. Review incomplete legends, unknown tags, and coverage warnings on dense drawings. AI accuracy and billing vary with the enabled models, drawings, and provider responses.

## Verify locally with mocked providers

```sh
docker compose exec backend pip install -r requirements-dev.txt
docker compose exec backend python -m pytest
docker compose exec backend python -m pytest tests/test_wall_workflow.py tests/test_wall_pipeline_providers.py
docker compose exec frontend npm run typecheck
```

`test_wall_workflow.py` uploads and renders a generated PDF into an isolated test database and stubs provider responses. The existing [backend test guide](backend/tests/README.md) covers offline detection benchmarks and container integration scripts.

## QTO Assistant

Click the round logo in the bottom-right corner of a project to ask questions about its PDFs. Set `DEEPSEEK_API_KEY` in `.env`. The assistant answers only from the project's saved PDF context and the wall catalog and marks, cites the sheet and page, and says it has no answer for anything else. Text from the PDFs is sent to the DeepSeek API to produce each answer.

While it works, the panel shows a typing indicator ("Still working on it..." after 8 seconds). If something fails it says what went wrong (offline, weak connection or server unreachable, timeout, expired session, too many requests, server error) and offers a **Try again** button; an offline banner appears as soon as the browser loses its connection.
