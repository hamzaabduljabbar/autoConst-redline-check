# Redline Check

Did the drafter pick up every redline? Give it the marked-up PDF and the revised PDF. It checks every cloud, strikeout and comment, and gives you one list:

| Sheet | Change | Status |
|---|---|---|
| 266 | typo on note 2 corrected | EDIT MATCHES |
| 430a | previous note 8 removed | NO EDIT FOUND |
| 422g | note 2 revised | EDIT FOUND - CHECK |

Each line has the markup next to the revised sheet so the check takes seconds.

## Run it
```
pip install -r requirements.txt
python check.py markup.pdf revised.pdf out            # add --as-revised for Seattle-style redlines
```
Open `out/dashboard.html` (one offline file, images inside, email it to the checker): totals, not-done items first, before/after side by side or overlay slider, markup location on the sheet, Accept/Reject with notes, export the sign-off CSV. Also written: `out/report.html`, `out/backcheck-log.csv` and `backcheck-log.pdf`. Works with Claude Code as a skill (see SKILL.md).

## What it reads
- Bluebeam / Acrobat / Foxit comments: clouds, rectangles, ink, strikeouts, text boxes.
- Redlines drawn into the sheet (flattened): clouds found by shape, any colour.
- Sheet numbers from the title block (E-101, A2.03, M-201...), then lines the two sheets up even if the revised one is plotted at another scale or position.

## Did they do it RIGHT, not just something?
## How it decides whether an area changed
On sheets plotted from CAD it compares the drawing itself, line by line and character by character (glyph and position), so nothing has to be read or guessed:
- same linework -> NO EDIT FOUND ("identical, line for line")
- linework removed / added -> EDIT FOUND ("10 items removed, 7 added")
- the same linework at an offset (rows added or removed above) -> NO EDIT FOUND, "it moved, it was not edited"
- a white box drawn over content -> EDIT FOUND ("content blanked out")
- lines stored differently but drawing the same picture (a fresh export) -> no edit
Where there are no vectors (tables pasted in as pictures, scans) it falls back to comparing the pictures.

Every checked markup gets a verdict: **DONE AS ASKED / NOT AS ASKED / PARTLY / CAN'T TELL**, with one sentence ("Asked 938.66; the revised sheet shows 938.93"). Claude reads the comment and the before/after crops itself (Claude is the OCR; the text layer is only a hint). Used as a Claude Code skill, Claude does this in the chat - no API key. Without a Claude chat (batch runs, a firm running it on its own) use `python check.py --verify out`: it uses the Anthropic API if set up, otherwise the signed-in `claude` CLI (~$0.06 a markup).

The rules-based **note check** still runs too ("change to 'TRAINING'" -> is TRAINING now there; "remove 'COPY'" -> is COPY gone). Neither changes the status: a person signs.

Test (City of Madison P47 + P31B tables, 12 instructions like "change 946.41 to 946.66"; on a copy we drafted 4 right, 4 with the wrong value, 4 not at all): 12 of 12 verdicts right, run by `--verify` on its own.

Note test (real Bluebeam markups, tests/make_note_tests.py): a drafter who drew a line where a door was asked for, and added walls where removal was asked for, is now caught as edited (before: missed).

## Two kinds of markup
- **Instructions on the old sheet** (normal Bluebeam/Acrobat review: "remove walls", "add door"). Default. Area unchanged = NO EDIT FOUND, area edited = EDIT FOUND - CHECK (a person confirms it matches the note), questions = REVIEW. It never says EDIT MATCHES for an instruction it cannot read.
- **Markups on a copy that already shows the new design** (redlines-as-revised, like Seattle's): add `--as-revised`. Area matches = EDIT MATCHES.

## Results on public drawings
City of Seattle Standard Plans, 2023 redline markups:
- 76 marked sheets vs the published set: 145 of 180 changes matched, 23 flagged EDIT FOUND - CHECK, 10 REVIEW, 2 not found. Several flags are real: struck text that is still on the published sheets.
- Same markups vs the 2020 sheets (changes never made): 0 changes wrongly called done.

Bluebeam University training sheet (13 real Revu comments from 5 trades):
- vs the untouched sheet: 0 wrongly matched (3 NO EDIT FOUND, 6 questions/notes to REVIEW).
- vs a copy where 2 of 3 instructions were carried out: both EDIT FOUND, the third NO EDIT FOUND.

City of Greater Sudbury sample red-line sheets (freehand red pen, no clouds, rotated civil plan/profile, ~20k paths):
- 43 + 22 pen marks found; vs the unchanged sheets 0 wrongly matched.
- 6 areas edited by us: 6 of 6 flagged EDIT FOUND (2 were values whited out, caught by the linework check).

Arizona DOT change-order sheets (2025 redlines vs the 2026 sheet): the reviewer's station changes were not made, reported NO EDIT FOUND (an older version wrongly said edited).

## Limits (beta)
- It checks. It does not edit your CAD file.
- Drawing-only changes with no text ("arrows removed") go to REVIEW.
- EDIT FOUND means something was edited in the marked area; the verdict says whether it is the right edit.
- Freehand red pen marks are read as instructions.
- Acrobat 'AutoCAD SHX Text' comments are read as drawing text, never as markups.
- Verdicts need a specific comment: "updated grading" with no target gets CAN'T TELL.
- Tables pasted in as pictures have no linework: they fall back to the picture check, which can miss a single changed digit.
- Most "edited" tests use edits we made on public drawings, not a real drafter's revision.
- Real-firm review files not tested yet. Feedback welcome.
- Scanned hand markups not supported.

MIT licence.

Marks larger than ~2.8 x 2.8 in always get "- CHECK" unless they only moved. All numbers above re-measured with v1.2 (Dec 2026).
