---
name: redline-check
description: Check that every redline on a marked-up drawing set was actually picked up in the revised set. Reads markups as PDF comments (Bluebeam, Acrobat, Foxit - clouds, boxes, ink, strikeouts, text boxes) or as clouds drawn into the sheet (any colour), matches each sheet by its sheet number, aligns the two sheets automatically, and marks every change EDIT MATCHES / EDIT FOUND - CHECK / NO EDIT FOUND / REVIEW with before/after crops, plus a back-check sign-off log (CSV + PDF). Reports what it saw; a person signs off every line. Use when a drafter, checker or engineer wants to back-check redlines, confirm markups were incorporated, or find missed changes before issuing a revision. It checks; it does not edit the CAD file.
---

# Redline check

Run from this folder (Python 3.10+, `pip install -r requirements.txt`; Tesseract optional, only for sheets with no text layer):

```
python check.py MARKUP.pdf REVISED.pdf OUTDIR [--as-revised]
```

Change detection compares the drawing's own linework and glyphs (exact), with a picture check only where there are no vectors. Default: PDF comments are instructions on the OLD sheet (unchanged = NO EDIT FOUND, edited = EDIT FOUND - CHECK). Use `--as-revised` only when the markups were drawn on a copy that already shows the new design.

Outputs `OUTDIR/report.html` (one row per marked change, markup crop next to revised crop) and `OUTDIR/result.json`.

## What to ask the user for
1. The marked-up PDF (the redlines).
2. The revised PDF the drafter produced (vector PDF plotted from CAD is best).
If sheet numbers are missing on both, the files must have the same page order.

## How to read the result
The tool says what it SAW. It never approves. A person signs every line in backcheck-log.csv / .pdf.
- **EDIT MATCHES**: (`--as-revised` only) the revised area matches the markup exactly.
- **EDIT FOUND - CHECK**: the marked area was edited, or only part of it changed. Confirm it is the right edit.
- **NO EDIT FOUND**: the marked area is unchanged, or the sheet is missing from the revised set.
- **NO EDIT FOUND - CHECK / EDIT FOUND - CHECK on a large mark**: marks bigger than ~2.8 x 2.8 in always need a look; a small edit can hide inside.
- **REVIEW**: a question or note, nothing checkable.

Outputs: report.html (crops side by side), backcheck-log.csv and backcheck-log.pdf (sign-off log), result.json.

## Note check (automatic) and Claude's view (you)
Every EDIT FOUND row gets a rules-based **note check** from the reviewer's words: "change to 'X'" / "revise to X" / quoted text -> is X now in the area; "remove 'X'" -> is X gone; "remove" (no text) -> did linework drop; "add door" -> did a new door swing (arc) appear; "add" -> did linework grow. Result: likely right / likely wrong / blank (nothing checkable). It never changes the status.

## Done exactly as asked? (verdict)
After the run, every checked markup gets a verdict: DONE AS ASKED / NOT AS ASKED / PARTLY / CAN'T TELL, with one sentence naming the values or text compared ("Asked 938.66; the revised sheet shows 938.93").
- Inside Claude Code (you): for each row with a tag and status not REVIEW, open `img/<tag>_markup.png` and `img/<tag>_cand.png`, read the comment and the row's `evidence` (words gone / words new in the area), judge ONLY what the comment names (other red boxes are other markups), and write `verdict` + `verdict_why` into `result.json`. Then run `python check.py --relog OUTDIR`.
- Without a Claude chat only (batch runs, a firm running it on its own): `python check.py --verify OUTDIR` does the same by itself. Inside Claude Code you do it; no API call is needed - through the Anthropic API when `pip install anthropic` + `ant auth login` (or ANTHROPIC_API_KEY) are set up, otherwise through the signed-in `claude` CLI (about $0.06 and ~1 min per markup).
The verdict is an opinion column; it never changes the status.

Never change `status`; a person signs every line.

## Rules
- Never upgrade a status by judgement in chat. The report is the record; a person signs off every line in the back-check log.
- Say plainly what was not checked: comment-only markups, drawing-only changes with no text, scanned (no text layer) sheets.
- It does not edit DWG/DXF. Applying redlines is a separate (custom) tool.

## Tested (honest numbers)
Public City of Seattle Standard Plans (2023 redline markups and the published sets):
- 18-sheet pair, 30 changes: 27 matched vs the revised set; vs the old set 1 wrongly matched (a cloud around a detail that did not change).
- Full set, 76 marked sheets vs published 2023 (180 checks): 145 matched, 23 edited-check, 10 review, 2 not found. About half the partly-changed ones are real (struck text still present in the published sheets).
- Same 76 sheets vs the 2020 set (before the changes): 0 wrongly matched.
- Real Bluebeam comments (Bluebeam University training sheet, 13 markups): 0 wrongly matched vs the untouched sheet; a partly revised copy gave EDIT FOUND for the 2 done instructions and NO EDIT FOUND for the third (that revision was made by us, not a drafter).
- Freehand red pen (Sudbury sample sheets): 65 marks found, 0 wrongly matched on unchanged sheets, 6 of 6 test edits flagged EDIT FOUND.
- Done-as-asked verdicts (Madison tables, 12 instructions: 4 right, 4 wrong value, 4 not done): 12 of 12 right.
- Auto-alignment was tested on SYNTHETIC files built from Seattle's real redlines (tests/make_synthetic.py), not yet on a firm's real Bluebeam file.

Status names (v1.1): numbers above were measured before the rename (DONE = EDIT MATCHES, CHANGED/PARTIAL = EDIT FOUND - CHECK, MISSED = NO EDIT FOUND). Marks larger than ~2.8 x 2.8 in now always get "- CHECK".
