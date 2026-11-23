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
- **Replace PDF** (or uploading the same plan again) hides the old copy and shows the new one. Nothing is deleted
  in the database; the old copy just stops showing in lists, totals, exports and the chatbot.

### Sheets

Filter by All, Floor plans, Ceiling plans or Other, or search by sheet number or title. Floor plans show a scale
badge. Click a page to open it in the plan viewer.

## 4. The plan viewer

**Top blue bar:** logo (back to the project), the plan name, previous and next plan, undo and redo, and
**Download**.

- **Download** has two choices: **Annotated PDF** (the plans with every traced wall marked) and **Excel sheet** (all
  the data: walls, areas, materials, totals).

**Left blue tool bar** (hover a tool for its name and key; it never scrolls):

| Tool | Key | Use |
|---|---|---|
| Gallery | | Opens all plans as thumbnails; click one to open it |
| Select | V | Click a wall or area; drag its corners; drag a mid-point to add a corner |
| Rectangle area | R | Two corners measure an area |
| Polygon area | A | Click the corners, double-click to close |
| Fill floor | F | Click inside a closed room to fill and measure its floor |
| Wall | L | Trace a wall corner to corner, double-click or Enter to finish |
| Count | C | Click each door or fixture |
| Cutout | X | Cut a hole out of the selected area |
| Ruler | M | Click two points to see a distance (nothing is saved) |
| Set scale | K | Click two ends of a known length |
| Hand | H | Drag to move (or hold Space) |
| Zoom | Z | Click to zoom in, Alt+click to zoom out |

Other keys: `0` fit the sheet, `[` and `]` make the selected wall or area 10% smaller or bigger, `Ctrl+C` and
`Ctrl+V` copy and paste, `Ctrl+D` duplicate, `Del` delete, `Ctrl+Z` and `Ctrl+Shift+Z` undo and redo, `?` shows
all of them, Shift keeps a line straight.

**Right panel (Height and walls)**, with an arrow to minimise it:

1. **Scale.** Shows the scale found on the page. Press "Yes, this scale is correct" to verify it, or choose another
   scale in the bottom bar, or use Calibrate.
2. **Wall height.** Type the floor's height (for example `10'-0"`), or press "Ask the assistant for the height" and
   pick one of the heights it found. Save it.
3. **The floor folder.** One folder per floor with one entry per wall type (colour, number of walls, length, area).
   Open a wall type to see its materials: board per side, studs, track, screws, tape, mud, and each wall with
   Materials and Remove buttons. "Floor total" gives the board, sheets, studs, track, screws, tape and mud of the
   floor.

**Bottom bar:** the scale list and Calibrate, the sheet number, the number of items.

The green tag marks Jev found appear on the plan once the scale is verified and the height is saved.

### Tracing a wall

Pick the Wall tool, click along the wall, then double-click (or Enter). Choose a colour and which wall type of the
legend it is. The length comes from your line and the scale, the area from the floor height, and the materials
from the legend of that wall type (layers, sides, framing, no board for concrete or masonry). Anything you change
updates the totals at once.

### Walls with a board on both sides

- **Same board on both sides** (for example "5/8" Type X GWB on each side"): the system counts one wall with
  board on both sides. The wall shows "Same board on both sides · counted as one wall". Nothing to do.
- **A different board on each side:** the wall carries a red "Double sided" mark on the plan and "double sided" in
  the panel. Right-click it and choose **Double trace (two sides)**: the wall becomes two traces, one per face,
  and each face takes its board from the legend by itself. A popup asks for a material only when a side has none.
  "Back to one trace" undoes it.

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

## 6. People

On the project's **People** tab the owner can add or remove people (up to three) and see who has access. People
added to a project cannot create or delete projects or change the team.
