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
Each edited area also gets a **note check** from the reviewer's words: "change to 'TRAINING'" -> is TRAINING now there; "remove 'COPY'" -> is COPY gone; "add door" -> did a new door swing appear; "remove walls" -> did the linework drop. Run inside Claude, it also looks at every before/after pair and writes a one-line opinion into the log. Neither changes the status: a person signs.

Test (real Bluebeam markups + 2 text instructions, tests/make_note_tests.py): a drafter who did it right -> 4 of 4 "likely right"; a drafter who edited the areas wrongly -> 2 of 2 wrong text edits "likely wrong" (the other wrong edits were already NO EDIT FOUND).

## Two kinds of markup
- **Instructions on the old sheet** (normal Bluebeam/Acrobat review: "remove walls", "add door"). Default. Area unchanged = NO EDIT FOUND, area edited = EDIT FOUND - CHECK (a person confirms it matches the note), questions = REVIEW. It never says EDIT MATCHES for an instruction it cannot read.
- **Markups on a copy that already shows the new design** (redlines-as-revised, like Seattle's): add `--as-revised`. Area matches = EDIT MATCHES.

## Results on public drawings
City of Seattle Standard Plans, 2023 redline markups:
- 76 marked sheets vs the published set: 152 of 180 changes matched, the rest flagged for a person. Several flags are real: struck text that is still on the published sheets.
- Same markups vs the 2020 sheets (changes never made): 0 changes wrongly called done.

Bluebeam University training sheet (13 real Revu comments from 5 trades):
- vs the untouched sheet: 0 wrongly matched (3 NO EDIT FOUND, 6 questions/notes to REVIEW).
- vs a copy where 2 of 3 instructions were carried out: both EDIT FOUND, the third NO EDIT FOUND.

City of Greater Sudbury sample red-line sheets (freehand red pen, no clouds, rotated civil plan/profile, ~20k paths):
- 43 + 22 pen marks found; vs the unchanged sheets 0 wrongly matched.
- 6 areas edited by us: 4 flagged EDIT FOUND, 2 missed (small edit inside a large mark).

## Limits (beta)
- It checks. It does not edit your CAD file.
- Drawing-only changes with no text ("arrows removed") go to REVIEW.
- EDIT FOUND means something was edited in the marked area, not that it is the right edit.
- Freehand red pen marks are read as instructions; small edits inside a large pen mark can be missed (4 of 6 caught in our test).
- Acrobat 'AutoCAD SHX Text' comments are read as drawing text, never as markups.
- Tested on a public city set (Madison WI contract 8716, Plan Revision 9, 13 sheets): 29 of 35 changed areas flagged, 10 of 10 unchanged areas correctly left as NO EDIT FOUND.
- Real-firm review files not tested yet. Feedback welcome.
- Scanned hand markups not supported.

MIT licence.

Status names (v1.1): numbers above were measured before the rename (DONE = EDIT MATCHES, CHANGED/PARTIAL = EDIT FOUND - CHECK, MISSED = NO EDIT FOUND). Marks larger than ~2.8 x 2.8 in now always get "- CHECK".
