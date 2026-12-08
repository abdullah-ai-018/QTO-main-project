# User guide

The screens in the order you meet them. Everything uses one blue (`#1e4d78`) with white surfaces.

## 1. Log in

The login page is a single screen with a site photo behind the card. "Forgot password?" asks for your email and
sends a link to choose a new one. "Create an account" makes a company and its first (owner) login.

## 2. Projects

After login the **Projects** page lists every project you can open as a small card (name, client or address,
status, number of sheets, bid date). The top blue bar has the logo (click it to come back here), your initials and
log out.

- **New project** opens a form: name, client, site address, bid due date, and optionally up to three people (an
  email and a password you choose for each). The people see only this project.
- The pills show how many projects, open bids and sheets you have. Search and the Open / All / Closed switch
  narrow the list.
- A person added to a single project lands straight inside it.

## 3. A project

Four tabs:

| Tab | What is there |
|---|---|
| **Sheets** | Upload box, the PDFs of the project, text search over all sheets, and one thumbnail per page |
| **Wall types & conditions** | The wall types read from the legends and their settings |
| **Quantities & export** | Totals for the whole project |
| **People** | Who can open this project (owner and up to three added people) |

### Uploading a PDF

Drop the PDF on the upload box or press **Choose files**. A popup in the middle of the screen shows each step:
rendering the pages, saving the text of every page, reading each page and its type, reading the wall legends and
marking the wall tags. When it is finished it says the project is ready. Other people of the project see a slim
notice instead of the popup. The preparation runs once for everyone; when it is done every teammate can work.

- A password-protected, damaged or empty PDF is refused at once with a plain message.
- If one page of a big PDF cannot be read, the rest is kept and the PDF row names the page that was left out.
- **The same PDF uploaded again** (even after it was deleted) is not read again: its earlier copy comes back with
  its analysis, scales, heights and traced walls, so you carry on where you stopped. **Delete** only hides a PDF.
- **A revised PDF** (Replace PDF): once it is ready, each sheet takes over the floor height, the scale and the traced
  walls of the earlier sheet with the same number (walls only when the sheet size is the same; they are marked
  "carried over, check it").
- **Replace PDF** (or uploading the same plan again) swaps the old copy for the new one, but only once the new one
  has been read. Until then the old PDF stays in use (its row says so), and if the new one fails the old one is
  simply kept. Nothing is deleted in the database; the replaced copy just stops showing in lists, totals, exports
  and the chatbot.

### Sheets

Filter by All, Floor plans, Ceiling plans or Other, or search by sheet number or title. Floor plans show a scale
badge. Click a page to open it in the plan viewer.

## 4. The plan viewer

**Top blue bar:** logo (back to the project), the plan name, undo and redo, the theme switch and
**Download**.

**Open plans as tabs:** every plan you open is a tab under the top bar. Click a tab to show that plan, press its x
to close it. Clicking a plan in the gallery opens it in a new tab and keeps the others open, so you can move between
several plans at any time. The tabs are kept while you stay in this browser tab.

- **Download** has two choices: **Annotated PDF** (the plans with every traced wall marked, our logo in a corner of
  every page) and **Excel sheet** (all the data, laid out as the estimator's hand-in to QA).
- **The Excel template:** *Cover* (job, totals, plans with their scales, sign-off and QA result), *Summary* (by wall
  type), *Walls*, *By sheet*, *Boards*, *Items*, *QA check* and *Project*. QA picks OK / Check / Revise beside each
  line and writes a comment. *QA check* already answers what the system can see: unverified scales, walls with no
  length or height, board material not chosen, wall types with no tag.

**Light and dark theme:** the sun / moon button in the top bar (and on the login page) switches between blue and
white, and black, dark yellow and white. The choice is remembered. When the app opens, a short loading screen shows
the Protake logo moving to the middle (blue in the light theme, black with a yellow logo in the dark theme).

**Top ribbon** (under the top bar, every button labelled): Navigate (Previous, Next, Fit page, Zoom in, Zoom out,
Pan), Edit (Undo, Redo), Scale (Set scale, Verify scale), Measure (Ruler, Area, Rectangle, Count), Takeoff (Wall, Fill
floor, Double trace) and View (Straight, Panel, Shortcuts). It fits the screen width; on a narrow screen it scrolls
sideways.

**Side rail** (left, hover a button for its name): the gallery and the estimator's own tools: Select, Rectangle area,
Polygon area, Fill floor, Wall, Count, Cutout, Ruler, Set scale, Hand and Zoom. Shortcuts: `+` and `-` zoom, `0` fits
the sheet, `O` straight lines, `D` double trace, `P` the right panel, `?` the list.

Other keys: `0` fit the sheet, `[` and `]` make the selected wall or area 10% smaller or bigger, `Ctrl+C` and
`Ctrl+V` copy and paste, `Ctrl+D` duplicate, `Del` delete, `Ctrl+Z` and `Ctrl+Shift+Z` undo and redo, `?` shows
all of them, Shift keeps a line straight.

While a box or menu is open (a question box, the shortcuts list, a right-click menu, the wall-type picker, the heights
split, the plan gallery), or while the focus is inside a materials popup, these keys do nothing to the plan.

**Right panel (Height and walls)**, with an arrow to minimise it:


1. **Scale.** Shows the scale found on the page. Press "Yes, this scale is correct" to verify it, or choose another
   scale in the bottom bar, or use Calibrate.
2. **Wall types and the panel:** the right panel shows the scale and the walls traced on this floor, with their materials.
   There is no floor height to type: each wall is given its own height when it is traced (see below).
3. **The floor folder.** One folder per floor with one entry per wall type (colour, number of walls, length, area).
   Open a wall type to see its materials: board per side, studs, track, screws, tape, mud, and each wall with
   Materials and Remove buttons. "Floor total" gives the board, sheets, studs, track, screws, tape and mud of the
   floor.

**Bottom bar:** the scale list and Calibrate, the sheet number, the number of items.

The tag marks appear on the plan once the scale is verified and the height is saved. Only wall tags on the drawing
are marked: tags in the notes, legends and title-block column are skipped, and a callout the analysis says is not a
wall tag (a note number, a detail mark) is left out. Every wall type of the
legend is searched for, lettered tags (2A, WT-8) and numbered ones (1, 10) alike. A number is marked only where it
is printed alone as a callout and the analysis confirms it is a wall tag, so room numbers, grid bubbles and
dimensions are not marked.

### Tracing a wall

Pick the Wall tool, click along the wall, then double-click (or Enter). The picker opens with three steps:
1. the colour; 2. the wall type, chosen for you from the tag printed nearest to the wall (or the type you traced last);
3. **how high the wall goes**: the heights the drawings print for this floor, grouped (floor to floor, floor to deck,
floor to ceiling, named heights such as deck to deck, ceiling notes). The floor-to-floor height is the usual choice.
Pick one or type a height, then press **Enter** to save. Each wall keeps its own height, and its quantities use it. The length comes from your line and the scale, the area from the floor height, and the materials
from the legend of that wall type (layers, sides, framing, no board for concrete or masonry). Anything you change
updates the totals at once.

**A wall with more than one height.** One wall type often runs to the deck in one place, to the ceiling in another and
is only 4'-0" high in a third. Right-click the traced wall and choose **Split into heights...** (or press the resize
button on the wall's row in the right panel). Give each part its length in feet (the last part takes the rest, so the
parts always add up to the wall) and pick its height from the same chips, or type it (`4'`, `10'-6"`). Save. The panel
then shows "3 heights" for that wall and "How this wall is counted" lists each part (for example "part 1: 12 ft x 4 ft =
48 sq ft"); board, sheets, studs, track, screws, tape and mud follow the parts. The parts are kept as shares of the
wall's length, so correcting the scale keeps them in proportion. **Back to one height** removes the split; Undo and
Redo restore it. When a wall type's legend says where it goes ("to underside of deck", "full height"), the picker
selects that height for you with the note "The legend says this wall goes to the deck": this is worked out by the
system from the legend text, so check it.

### Materials of a wall

The materials form (right-click a wall, **Change materials**) opens already filled in from the legend: the board and
layers on each side, one side only for a one-sided wall. "What the legend prints" shows the legend row itself, and the
common boards are one click away. A side saved with no material takes the legend's board, so a wall never shows
"material not chosen" when the legend says what it is. When the legend prints no board at all, the form asks for it.
A chase wall, furring or liner with one board and no side named counts that board on one face.

### One-sided, two-sided and double-sided walls

The legend decides, and the wall-type list shows it under each tag:

| The legend prints | Counted as | Signal |
|---|---|---|
| "… ON ONE SIDE", "… EXTERIOR SIDE ONLY", "… KITCHENETTE SIDE" | One-sided: board on one face | none ("One-sided wall · board on one face only") |
| "… EACH SIDE", "EA. SIDE", "BOTH SIDES" | Two-sided, the same board on each face | none ("Same board on both sides · counted as one wall") |
| "5/8" GWB ONE SIDE, 1/2" CEMENT BOARD OTHER SIDE" | Two faces with different boards | red "Double sided" |
| No side at all | The usual partition: the board on both faces | none |

Board GWB, gypsum board, "GYP. BD.", G.W.B. and cement board are read, with their layers ("TWO LAYERS OF",
"(2) LAYERS") and Type X.

- **Same board on both sides** (for example "5/8" Type X GWB on each side"): the system counts one wall with
  board on both sides. The wall shows "Same board on both sides · counted as one wall". Nothing to do.
- **A different board on each side:** the wall carries a red "Double sided" mark on the plan and "double sided" in
  the panel. Right-click it and choose **Double trace (two sides)**: the wall becomes two traces, one per face,
  and each face takes its board from the legend by itself. A popup asks for a material only when a side has none.
  "Back to one trace" goes back. Undo and Redo cover both.
- **One trace or two count the same board.** A one-sided wall type double traced has its board on side A only and
  nothing on side B; a concrete or masonry wall takes board on neither. Both faces use the length and height of the
  first trace. Undoing a drawn or pasted wall that was double traced later removes both faces, and Redo brings both back.

### Right-click menus

- On a wall: Show materials, Change materials, Double trace, Copy, Duplicate, Bigger, Smaller, Resize to, **Fill
  floor here**, Delete.
- On the empty sheet: **Fill floor here**, Trace a wall, Draw an area, Ruler, Paste here, Zoom in, Zoom out, Fit.

**Fill floor** finds the room around the point (plan lines and traced walls are the barriers) and measures it. If
the room is not closed it says so; trace a wall across the gap and fill again. On a wall or a line it looks a little
beside the point.

### Working with other people

Everyone sees the same sheet: the viewer refreshes the items every few seconds, so a wall traced by a teammate
appears on your screen.

## 5. The chatbot

The round blue button in the corner opens the QTO Assistant; press it again to close it. It answers only from the
project's PDF text, the wall catalog, the tag marks and the walls you traced, and always names the sheet and page.

Examples: "What is wall type 3A?", "How many marks of 2A are there?", "How long is the traced 2A wall and what
board does it need?", "What are the heights of the 1st floor?". For heights it gives three groups, with the sheets
and rooms they were read from: the **floor height** (floor to floor), the **deck height** (clear height up to the
underside of the deck) and the **ceiling height**. Deck and ceiling are told apart by size, because drawings do not
label them, so it also asks you to verify them on the drawing. A summary question that cannot be backed by the text
falls back to the project outline the app built itself.

Every number in an answer must be printed in the evidence as that same value (so "2 ft" is never backed by "12 ft")
and with the same kind of unit (a length, an area, inches). An answer that fails is asked again once, then the
assistant says it is not sure. Each question's AI cost counts in the daily AI budget; when the budget is used up the
assistant says so instead of answering.

## 6. People

On the project's **People** tab the owner can add or remove people (up to three) and see who has access. People
added to a project cannot create or delete projects or change the team.
