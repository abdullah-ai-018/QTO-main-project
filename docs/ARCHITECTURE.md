# Architecture

QTO keeps the original PDF and renders each page with PyMuPDF. A separate wall workflow classifies pages, extracts the wall information printed in the PDF, annotates verified floor plans, and stores estimator decisions. The Next.js viewer renders overlays in the page-image coordinate system using Konva.

## Components

| Component | Responsibility |
|---|---|
| `backend/app/routers/files.py` and `services/documents/` | Uploads, page images and thumbnails, PDF text and cached OCR |
| `backend/app/routers/walls.py` and `services/ai/wall_workflow.py` | Catalog and floor plan processing, scale gate, progress, audit trail and review |
| `backend/app/services/ai/wall_pipeline_providers.py` | Validated Jev, Gemini and Claude inputs and outputs, and the wall-tag catalog extraction |
| `backend/app/services/ai/tag_locator.py` | Finds each catalog tag callout on a floor plan from the PDF text layer, then cached OCR, then Jev image boxes |
| `backend/app/services/context/` and `routers/document_context.py` | Separate context database: page text, entities and drawing references saved per PDF page |
| `backend/app/services/ai/qto_assistant.py`, `assistant_retrieval.py`, `assistant_guard.py` and `routers/assistant.py` | QTO Assistant: answers only from the saved PDF context, the Jev wall catalog and the wall marks, through DeepSeek, with code-verified citations |
| `frontend/components/assistant/QtoAssistant.tsx` | Corner popup that opens on click, suggests questions and links citations to their sheets |
| `backend/app/routers/ai.py`, `services/ai/ai_tasks.py` and `worker.py` | Project-scoped jobs, cost tracking, dispatch and failure handling |
| `frontend/components/project/WallDocuments.tsx` | PDF and classification progress, original wall definitions, and links to the evidence pages |
| `frontend/components/viewer/` | Review controls and independent detection and annotation layers |

## Processing order

1. PDF upload creates a document and renders each page as a sheet.
2. Each page is first classified from its printed text (`services/ai/local_page_kind.py`): a drawing title such as `SECOND FLOOR CONSTRUCTION PLAN` makes a floor plan, and wall or partition type headings make a wall information page. Jev classifies only the pages the text cannot settle. Every wall tag row printed on a wall information page joins the catalog, with its source page and verbatim evidence. No probability drops a tag; rows with no printed specification are only flagged for review. Sheet numbers, insulation labels, window schedule rows, door and window tag families (unless a wall material is printed) and dimension notes are not wall tags.
3. A floor plan run locates every catalog tag callout on the page: the PDF text layer first, cached OCR next, and Jev image boxes for tags that are not text. Each located callout becomes a wall instance whose box is the printed tag. Jev checks each callout and only flags uncertain ones for review.
4. A positive, estimator-verified scale is required on the individual page. Jev observations are saved when the workflow pauses at scale verification.
5. The viewer displays the persistent green Jev layer: a light-green box around each tag callout with a tag marker. Gemini supplies wall-type boundaries for the Jev instances. The viewer draws every boundary returned with evidence.
6. Claude compares the floor plan, wall-type source evidence, and annotations. Its report can flag a wall for review.
7. The estimator keeps, removes, changes the type, or requests reverification for each wall. Approved wall results inherit the stored coordinates and type color. The original Jev observations remain available.

## Persistence and compatibility

PostgreSQL stores documents, sheets, AI runs, page classification and wall definitions, stable wall instances, project wall colors, provider evidence, and user decisions. Redis and Celery handle background page rendering and AI work. Each sheet keeps its own verified scale. The project page restores catalog status after reload, and the viewer restores both layers and the review history.

Manual takeoff, existing counts and openings, materials, revisions and exports continue to use the original records. The independent geometry-based room API and offline fixtures retain their original purpose.

## QTO Assistant

A question is first analysed (typos repaired, tags resolved against the project catalog, other trades and off-topic questions answered with a fixed message). Evidence is then read live from the context database, the wall catalog and the wall marks, with the open sheet ranked first. DeepSeek answers only from that evidence and must cite it; the server rejects any answer whose quotes are not in the evidence or whose numbers and tags are not printed there, and replies with a fixed "no answer" message instead.
