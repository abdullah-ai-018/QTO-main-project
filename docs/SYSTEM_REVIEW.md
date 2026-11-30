# System review: how it works, what can go wrong, what to build next

Date: 2026-11-30. Written from the code on branch `abdullah` and the Queens test run ([TEST_REPORT.md](TEST_REPORT.md)).

## 1. The flow, step by step

| # | Step | Who does it | What is saved |
|---|---|---|---|
| 1 | Upload the PDF; it is checked (password, damage, empty, page limit) | Code | The PDF and its SHA-256 |
| 2 | Every page is rendered to an image; a page with no text is read with OCR | Code (PyMuPDF, PaddleOCR) | Page image, thumbnail, sheet number, title, scale guess |
| 3 | The text of every page is saved line by line, with its position, plus "entities" (dimensions, heights, materials, ratings, tags, section references) | Code | `drywall_context` database |
| 4 | Every page is classified: floor plan, wall schedule, legend, detail, other. A printed title settles most pages; Jev looks at the rest (image + text) | Code first, then Jev | Page kind, "has wall types" yes/no |
| 5 | Wall legend rows are read from the page text: tag, full description, materials, thickness, assembly, kind of wall | **Code (text rules), not Jev** | `wall_pages.wall_types` per page |
| 6 | Pages Jev did not flag are read too, but only rows that print a real specification are kept | Code | Same |
| 7 | The catalog: one entry per tag, the legend row wins over notes, the same PDF wins over others | Code | Built on demand |
| 8 | Sides are worked out from the description each time they are needed: one face, both faces same, or different boards | Code (`materials.legend_faces`) | Not stored, recomputed |
| 9 | Every catalog tag is searched on every floor plan: text layer, then OCR, then (if nothing found) Jev looks at the image. Jev then says yes/no for each callout | Code + Jev | `wall_instances` (one mark per callout) |
| 10 | The estimator verifies the scale, saves the floor height, traces walls and picks the wall type | Estimator | `takeoff_items` |
| 11 | Length, area, board per face, studs, track, screws, tape, mud are counted | Code | Recomputed on every view |
| 12 | Export to Excel or annotated PDF; ask the chatbot | Code + chat model | Chat cost in `ai_runs` |

**Answer to "does Jev save every legend and mark every legend?":**

- **Every page is looked at.** All 34 Queens pages were classified, and every page was read for legend rows.
- **The legend is read by text rules, not by Jev.** Jev only decides which pages hold legends and confirms tag callouts.
  So a legend printed as an image with no text and no OCR, or a legend whose rows the rules cannot split, is missed.
  On Queens, 21 wall types were read correctly.
- **What is saved for each wall type:** tag, full printed description, materials list, thickness, assembly, kind of wall,
  confidence, the page and the text lines it came from. The sides (one or two faces, which board) are worked out from
  the description when needed.
- **Every legend tag is searched on every floor plan**, numbered ones included. On Queens 20 of 21 types were found
  (421 marks on the A-plans). Type 17 was not found. About 70% of the marks are "to review" (orange).
- **Only pages classified as floor plans are searched.** An enlarged plan that Jev calls a "detail" gets no marks.
- **A mark is the printed tag, not the wall.** The app does not measure walls by itself; the estimator traces them.

## 2. How the chatbot works (RAG)

Yes, it is RAG (retrieval-augmented generation): it first finds evidence in your project, then the model answers only
from that evidence. **Update 2026-11-30:** the search is now **hybrid**: the keyword search below plus a meaning
(vector) search with embeddings, and the checks now cover drywall words as well as numbers (see the end of this
section).

| Step | What happens |
|---|---|
| 1. Understand the question | A small model call fixes spelling (English or Roman Urdu), works out the intent (wall question, summary, project question, other trade, off topic), picks the wall tags from the known list, and writes up to 8 search words with close synonyms |
| 2. Fixed evidence from the database | For each tag asked about: its legend definition, how many marks on which sheets, its sides; the traced walls with every number already counted; the heights found in sections; a project outline for summaries |
| 3. Keyword search over the saved page text | Each search word is looked up in `drywall_context`: PostgreSQL full-text search for phrases, exact substring for drawing IDs like 2A or A-401. Pages are ranked by how many different words they match (+ title match, + the open sheet) |
| 4. Evidence blocks | Matching lines with the text printed near them (within about 1 inch) are grouped per page, up to about 36,000 characters |
| 5. Answer | The chat model (now Gemini 3.6 Flash) must answer from the blocks only, in JSON, with exact quotes |
| 6. Checks in code | Each quote must really be in the evidence; each number must be printed there as the same whole value with the same kind of unit. One retry; then "I'm not sure" |

**Chunking:** there are no chunks of fixed size. The "chunk" is one printed text line with its position; evidence is
built per page from the matched lines and their neighbours.

**Meaning or words?** Words. The search finds a page only if it prints one of the search words. The first model call
adds synonyms (for example "gypsum board" for "drywall"), which helps, but a question worded very differently from the
drawings can still miss.

**Meaning search (added 2026-11-30):** every page's text is cut into chunks of about 700 characters (whole printed
lines) and each chunk gets an embedding from Gemini Embedding 2 (768 numbers). The question is embedded the same way;
the closest chunks (cosine similarity ≥ 0.45) raise their pages in the ranking, and a page found only by meaning adds
its closest text. "What sheetrock goes on the stair walls?" now finds the legend that prints "gypsum board". Cost:
about 3 US cents to embed a 34-page set once, and a fraction of a cent per question.

**Word checks (added 2026-11-30):** an answer that says one-sided, double sided, same board on both sides, Type X,
cement board, shaftliner, CMU, concrete, a fire rating or insulation must have the same fact in the evidence. A denied
fact ("2A is not double sided") needs no evidence. Each wall definition now states plainly whether the wall is
one-sided, two-sided with the same board, or double sided (different boards).

**Does it hallucinate?** Much less than a plain chatbot, because of the checks in step 6. What can still slip through:

- A true number attached to the wrong thing (the number is printed in the evidence, but for another floor or wall).
- Words outside the checked list are not checked.
- If the search misses the right page, the answer is "not sure" (safe) or built from a less relevant page.
- It reads text only; it cannot look at the drawing itself.

## 3. Risks and flaws still open

Most important first.

| # | Risk | Effect on a bid | Suggested fix |
|---|---|---|---|
| 1 | **One scale per sheet.** A sheet with an enlarged plan at another scale gives wrong lengths there | Wrong LF and board | Scale regions (draw a box, give it its own scale) |
| 2 | **Revised drawings lose the takeoff.** Replacing a PDF archives the old sheets with their traced walls; nothing is carried to the new sheets | Rework on every revision | Carry traced walls to the new revision by sheet number, then show a compare overlay of what changed |
| 3 | **One height per floor.** Walls to the deck vs to the ceiling, soffits and bulkheads all get the same height | Board off by 10–30% on mixed floors | Height per wall type and per wall, defaulted from the legend ("to underside of deck") |
| 4 | **Legend reading is text rules only.** Unusual layouts, image-only legends, or text exported as curves are missed; sides in unusual words fall back to "both faces" | Missing wall types or double board | Let Jev read the legend rows when the rules find nothing or the sides are unknown; show "sides not printed" for review |
| 5 | **No accuracy benchmark.** Marks were never compared with an estimator's marked plan; 70% are "to review" | Unknown miss rate | 3–5 plan sets marked by an estimator; track missed callouts and missed LF per release |
| 6 | **Walls are traced by hand.** Marks show where tags are, not wall lengths | Speed: the slowest part of the job | Snap-to-line tracing first, then auto-trace of a wall run from its tag |
| 7 | **Enlarged plans and partial plans** classified as "detail" get no marks | Missed walls | Mark tags on every page with a wall drawing, not only "floor plan" |
| 8 | **Doors and windows are not deducted** (agreed for now) | Board slightly high | Keep, but make it a visible project setting |
| 9 | **Two people editing the same wall**: the last save wins, the screen refreshes every few seconds | Lost edits | Lock or warn when someone else edits the same item |
| 10 | **Local only.** The app runs on one laptop at `localhost`; no HTTPS, no backups, AI budget unlimited (`AI_DAILY_BUDGET_USD=0`) | Not ready for a team | Server deploy, HTTPS, nightly database backup, a daily budget |
| 11 | **Only one real plan set** was run end to end | Unknown behaviour on others | Run 5 different architects' sets, including a scanned one and a metric one |
| 12 | **No browser tests** of the screens | A screen can break unnoticed | A few Playwright tests: login, upload, trace, export |
| 13 | Chatbot: keyword search, words not checked, text only | Missed or wrongly attached answers | See section 4 |

## 4. Making the chatbot more mature

1. **Hybrid search:** keep the keyword search and add embeddings (pgvector in the same context database) so a question
   matches by meaning. Rank with both.
2. **Check words, not only numbers:** for wall questions, compare "one-sided / Type X / layers" in the answer with the
   catalog entry.
3. **Tie numbers to their subject:** a floor height must come from a line naming that floor; a wall value from that
   wall's block.
4. **A test set of 50 real questions with known answers**, run on every change, with the score tracked.
5. **Look at the drawing:** for questions the text cannot answer, send the page image region to a vision model.

## 5. Tools a drywall estimator expects

| Tool | Why |
|---|---|
| Scale per region (viewport) | Several scales on one sheet |
| Snap and ortho tracing, arcs, offsets | Fast, exact lines |
| Height per wall, soffits, bulkheads, drywall ceilings (area × layers) | Real board quantity |
| Doors and windows: count, deduct, headers (on/off) | Standard estimating option |
| Accessories: corner bead, J-bead, control joints, resilient channel, insulation (sq ft), sealant, deflection track, blocking, furring, shaftliner | Full material list |
| Assemblies library shared across projects | Same wall types every job |
| Labor: hours per 1,000 sq ft, crew rates; material prices; markup; bid summary and proposal PDF | Turns quantities into a price |
| Revision compare and carry-over | Revisions are constant |
| Notes, RFIs, highlights on the plan | Team communication |
| Excel templates and links to accounting / project tools | Fits their office |

## 6. Making the screens easy for a new user

1. **A guided first run:** four steps shown as a checklist on every floor plan: Verify scale → Save height → Trace walls →
   Download. Each step turns green.
2. **A demo project** ready on first login, so a new user can try without uploading.
3. **Plain help on every panel:** one line under each heading saying what to do now, and a "?" with a 20-second video.
4. **Review queue for orange marks:** one list, "Yes this is 2A / No", with the plan zoomed to each mark.
5. **Click a mark to start tracing** that wall type (no need to pick it again).
6. **A colour key on the plan** of the traced wall types, always visible.
7. **Clear messages:** every error says what to do next; the upload shows time left.
8. **Fewer words, bigger targets:** keep the tool bar icons, add labels on hover; keyboard keys listed under "?".
9. **Undo everywhere** and a confirmation only for deletions.
10. **Settings in plain words:** board size, waste %, units, deductions on/off, with defaults.
