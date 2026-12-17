# The QTO Assistant (chatbot)

A round logo at the bottom-right of a project opens a chat panel. It answers drywall questions about the project using
**only** what the app has saved: the PDF text, the wall catalog read from the legends, the tag marks on the plans, the
walls the estimator traced, and the floor heights printed on the drawings. It never uses outside knowledge, and plain
code (not a model) decides whether an answer may be shown.

Code: `backend/app/routers/assistant.py` (HTTP), `services/ai/qto_assistant.py` (the pipeline),
`assistant_retrieval.py` (evidence), `assistant_traced.py` (traced walls and heights), `assistant_guard.py` (checks and
fixed replies), `services/context/semantic.py` (meaning search). Frontend: `frontend/components/assistant/QtoAssistant.tsx`,
`frontend/lib/assistant.ts`.

Reliability safeguards: chat has a configurable `ASSISTANT_TIMEOUT_S` (default 60, maximum 75 seconds); the
browser aborts fetch at 90 seconds. Within chat, uncertain transport failures are not automatically retried.
The optional `request_id` (16–64 letters, digits, `_` or `-`) deduplicates identical retries for five minutes in
Redis after project/sheet permission checks. Pending duplicates return 429, a changed payload with the same ID
returns 409, and transient unavailable replies release their lease. The frontend reuses the original ID, sheet
and history for its retry button. Redis failure returns a safe unavailable error rather than duplicating paid work.

Only cited evidence can support an answer's numbers and material claims; wall-specific checks keep values with
their source wall. Conflicting source values must be listed without guessing. Partial indexing is disclosed in the
welcome. Meaning search rejects old model/dimension/text caches and incomplete pages; unchanged pages keep their
embeddings. Vectors are streamed into float32 arrays, and height candidates use a fixed three queries per project.
These checks reduce errors; estimator-labelled drawing/question evaluations remain necessary for real accuracy claims.

## Provider

| Setting | Meaning |
|---|---|
| `ASSISTANT_PROVIDER` | `deepseek` (default in `config.py`) or `gemini`. Chosen per call in `qto_assistant._ask` |
| `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL` (`deepseek-flash`), `DEEPSEEK_BASE_URL` | DeepSeek chat completions in JSON mode, temperature 0 |
| `GEMINI_API_KEY`, `ASSISTANT_GEMINI_MODEL` | With `gemini`, the Gemini Interactions API with minimal reasoning. An empty model name uses `GEMINI_MODEL` |
| `EMBEDDING_MODEL`, `EMBEDDING_DIMS` | Gemini embeddings (`gemini-embedding-2`, 768) for meaning search; they need `GEMINI_API_KEY` whichever provider answers |
| `ASSISTANT_MAX_QUESTION_CHARS` (600), `ASSISTANT_EVIDENCE_CHARS` (24000), `ASSISTANT_HISTORY_TURNS` (6) | Limits, see below |

Only text is sent (no drawing images). To use Gemini for answers set `ASSISTANT_PROVIDER=gemini` in `.env` and recreate
the backend container (`docker compose up -d --force-recreate backend`, because `restart` does not re-read `.env`).

## How a question is answered

1. **Cleanup.** The question is whitespace-normalised and cut to `ASSISTANT_MAX_QUESTION_CHARS`. An empty question or a
   pure greeting (hi, hello, salam, good morning ...) is answered with fixed text. If the project's PDFs have not been
   read yet the reply is `not_ready`.
2. **"Measure it".** A request such as "measure wall A3" is answered with no model call: the heights already known and a
   "Measure from the section with AI" button (editors only). Nothing is measured or saved until the button is pressed
   and the estimator chooses a height.
3. **Budget.** If `AI_DAILY_BUDGET_USD` is reached for the company today (UTC) the reply says so (`unavailable`).
4. **Analysis (first model call, `analyze`).** The model gets the question, the last turns, `known_tags` (up to 300 tags
   of the project) and the open sheet, and returns `intent`, a corrected English question (typos, Roman Urdu, follow-ups
   resolved from history), up to 8 search terms, and tags. Tags are kept only if they exist in the project
   (`guard.filter_tags`). If this call fails a keyword analysis is used instead.
5. **Fixed replies by intent.** `greeting` gets the greeting; `other_trade` gets "I'm currently a drywall assistant, so I
   can only help with drywall questions."; `out_of_scope` gets "I'm sorry, I don't have an answer to that." A question
   that mentions another trade only in passing (a plumbing chase wall) stays a drywall question.
6. **Counts from the catalog.** "How many wall types / list them" (English or Roman Urdu) is answered from the saved
   catalog and the conditions set up in the app, never by the model.
7. **Heights.** For a question about heights the app adds height chips and, for a wall type traced with a split, the
   split sentence itself ("Traced walls (A3): 10 ft and 8 ft, half each."), which is always included in the answer.
8. **Evidence** (`gather_evidence`, below).
9. **Answer (second model call, `answer_from_evidence`).** The model must reply with one JSON object containing a status,
   a four-line answer (bold answer, `Where:`, `Why:`, `Goes to:`) and citations, each a quote copied word for word
   (6 to 200 characters) from an evidence block.
10. **Verification in code** (`assistant_guard`). The reply is shown only if every check passes; otherwise the model is
    asked once more with the list of what was wrong, and then the fixed "not sure" reply is used.

## Evidence

Every call reads the live project state, so new uploads, reruns and newly traced walls show up at once. Text taken from
the PDF is untrusted: control characters are stripped and it is handed over as evidence, never as instructions.

Evidence blocks (`Evidence.kind`):

| Kind | Content |
|---|---|
| `wall_definition` | For each asked tag, its printed description, material, thickness and assembly, the sheet and page, the sides as the legend prints them ("It is NOT a double-sided wall: ..."), and warnings (flagged for review, sources disagree). Up to 3 sources per tag. When the list gives no material, the callouts printed around the wall's own drawing are added |
| `wall_marks` | Where each asked tag was marked on the plans, per floor, and the total. If a tag is in the legend but was never found on a plan, the block says so |
| `traced_walls` | One block for the project's traced walls: per floor the saved wall height, then per wall type its length, area, board, studs, track, screws, tape and mud, with the sides and height of each run. Every number is computed in code; the model may only repeat them. Doors and windows are not deducted |
| `page_text` | A snippet of each page that matches the question's terms (exact keyword search); the open sheet always comes first |
| `page_meaning` | Pages found by meaning (embeddings of 700-character chunks, cosine score at least 0.45) when keyword search did not hit them |
| `page_entities` | Structured entities (floor heights, clear heights, ceiling heights, schedules and tables) for height and table questions |
| floor heights | Every height the sections print for the floor asked about, read without a model call |
| `outline` | For a summary question, an outline of the project built by the app |
| `not_found` | "I searched the text and tables of all N saved pages and found none of these words: ..." |

Hybrid search: keyword search is exact for tags, sheet numbers and values; meaning search finds pages that talk about the
same thing in other words ("sheetrock" vs "gypsum board"). A page found by both ranks highest. The total is capped at
`ASSISTANT_EVIDENCE_CHARS` (24000 characters; the blocks the model really sees are trimmed to 1.5x that); wall-type
evidence takes at most 40% of it so it cannot starve the page text; one page snippet is at most 3000 characters; at most
12 pages.

### How tags, legend text and context reach the model

- The question analysis receives the list of known tags so it can resolve "wall 2a" to the printed `2A`.
- For an asked tag the model receives that tag's `wall_definition` block (the printed legend text) and `wall_marks`
  block, plus the `traced_walls` block when the question is about measuring, tracing or quantities (words such as trace,
  length, area, board, sheets, studs, takeoff). A question about one attribute (spacing, board, length) never gets the
  legend text copied back as the answer: if the model cannot confirm it, the reply says so and shows the legend so the
  user can check it.
- A saved Gemini decision for a silent legend (see [WALL_TAGS_AND_MATERIALS.md](WALL_TAGS_AND_MATERIALS.md)) is part of
  how the traced quantities are counted; the traced-walls block uses the same numbers as the screens.

## Guard rules

| Rule | Where | Effect |
|---|---|---|
| Quotes | `verify_citations` | A citation whose evidence id is unknown or whose quote is not in that block is dropped. An answer with no valid citation is refused |
| Numbers | `unsupported_tokens` | Every number-bearing token (`5/8"`, `2A`, `A-401`, `12`) and every value with a unit (`2 ft`) must be printed in the evidence as the same whole value. Tokens the user typed may be repeated; list markers and the words one to ten are ignored |
| Claims | `unsupported_claims` | Words such as one-sided, double sided, same board on both sides, Type X, cement board, shaftliner, CMU, concrete, fire rating, insulation may be asserted only if the evidence says the same. Negations ("not double sided") are exempt |
| Length | `clean_answer` | At most 2400 characters |
| Failed summary | `answer` | If a summary fails the checks twice, the app's own project outline is shown |
| Unknown | `guard.not_sure` | "I'm not sure about this one ..." and the closest sheets found |
| Not in the documents | `not_found` | "I could not find this in your project documents." |
| Nothing traced | `answer` | For a question about traced walls with none traced: "Wall type X is not traced yet on this project", with the next step |
| Provider failure | router | Only the exception type is logged; the user gets "The assistant is temporarily unavailable. Please try again in a moment." (`status: unavailable`) |

Statuses returned: `answered`, `no_answer`, `out_of_scope`, `other_trade`, `unavailable`, `not_ready`.

## Limits and cost

| Limit | Value |
|---|---|
| Question length | 600 characters (request body up to 4000) |
| Chat history | Last 6 turns, 500 characters each (request up to 40 turns) |
| Evidence | 24000 characters |
| Model output | 600 tokens for analysis; 6000 for the answer (reasoning tokens count) |
| Wait in the browser | 90 s (`REPLY_TIMEOUT_MS`); "Still working on it..." after 8 s |
| Daily budget | `AI_DAILY_BUDGET_USD`: the answer is refused once spend reaches it |

Each question's model calls (and the embedding of the question) are booked as one `ai_runs` row of kind `assistant`, so the
daily budget and `GET /projects/{id}/ai/cost` include chat. The panel shows a typing indicator, an offline banner, and a
**Try again** button with a plain reason (offline, timeout, weak connection, busy, server error). Citations link back to
the sheet and page. The three suggested questions come from the project (`suggest_questions`).

## Heights and the measure action

`POST /projects/{id}/assistant/chat` also returns `height_options` (each height with its source, sheet and page, copied
from the saved context) and, for an editor, `measure_action` when a wall type has no legend or section height (or only a
short, partial-height one). The action calls `POST /sheets/{id}/section-heights` (one Gemini crop call, booked as
`section_heights`). A measured height is written to a traced wall only when the estimator chooses "Use this height"
(`PUT /items/{id}/wall-heights`). A measured line is always labelled as the system's own measurement.

## Testing it

Offline (no keys, providers stubbed):

```sh
docker compose exec backend sh -c "pip install -q -r requirements-dev.txt && python -m pytest tests/test_qto_assistant.py tests/test_assistant_guard.py tests/test_assistant_retrieval.py tests/test_assistant_catalog.py tests/test_assistant_heights.py tests/test_semantic_search.py tests/test_deepseek_client.py"
```

| Test file | Covers |
|---|---|
| `test_qto_assistant.py` | The pipeline with a stubbed provider: switching to Gemini, citations, other-trade and out-of-scope replies, the retry after an unsupported number, summary fallback, hidden instructions in PDF text, cost booking, the daily budget, and the HTTP endpoints |
| `test_assistant_guard.py` | Citation, number and claim checks |
| `test_assistant_retrieval.py` | Evidence ranking, caps, hybrid search, tag and marks evidence |
| `test_assistant_catalog.py` | "How many wall types" answered from the catalog |
| `test_assistant_heights.py` | Heights from the saved context, the measure action for editors only, traced splits |
| `test_semantic_search.py` | Chunking, embeddings, meaning search |
| `test_deepseek_client.py` | The DeepSeek client |

Live, by hand: open a project whose PDFs are processed, click the logo, and try (a) a greeting, (b) "What is wall A3?"
(a `wall_definition` answer with a citation), (c) "How many walls of type A3 did I trace?" (the traced-walls block),
(d) "What is the ceiling height on the second floor?" (height chips), (e) "Who won the cricket match?" (fixed no-answer),
(f) an electrical question ("other trade" reply). With `ASSISTANT_PROVIDER` set, a missing key gives the "temporarily
unavailable" reply and a warning in the backend log with only the error type.
