# Resume parsing, rules only, held-out seed: accuracy on synthetic resumes (answers known by construction)

- **Date:** 2026-12-05, branch `phase-5c-eval`.
- **Command:** `cd backend; python -m app.eval.resume_eval --seed 20261205 --out ../docs/bench/resume-rules-eval-heldout-2026-12-05.json` (host, no LLM, no quota).
- **Held-out seed:** 20261205 (`HELD_OUT_SEED`), declared in the decision log before its first run. The rules were tuned on seed 20261204 only and were not changed after this run.
- **What changes between seeds:** the facts (names, contacts, employers, titles, dates, education, bullets). The layout each profile gets is fixed by profile order, and the skills come from the eval profiles, so both are the same as in the tuned set.
- **Data:** 69 documents generated at run time, never committed (50 main, 6 attack, 10 failure, 3 years-arithmetic).
- **Raw results:** `resume-rules-eval-heldout-2026-12-05.json`.

## Held-out next to the tuned set (59 parsed documents each)

| Field | Tuned seed 20261204 (#18) | Held-out seed 20261205 | Brief §7.2 goal |
|---|---|---|---|
| Provenance | 1.000 | 1.000 | 1.00 |
| Total years within ±0.5 | 1.000 | 0.983 (58/59) | 0.95 |
| Number of date ranges exact | 1.000 | 0.983 (58/59) | 0.95 |
| Skills precision | 0.947 | 0.947 | 0.90 |
| Skills recall | 0.991 | 0.991 | 0.90 |
| Level within the profile's levels | 1.000 | 1.000 | 0.85 |
| Degree level | 1.000 | 1.000 | – |
| Graduation year | 1.000 | 0.983 (58/59) | – |

Tuned numbers: `resume-rules-eval-2026-12-05.json`.

**Zero-tolerance bars, held-out:**
- redaction leaks: 0;
- planted facts at high confidence: 0;
- hidden strings detected: 4 of 4;
- failure documents refused with the expected reason: 10 of 10;
- English resumes refused: 0 of 59;
- provenance failures: 0.

**By layout, held-out** (years within ±0.5 / date ranges exact / graduation year):
- two-column PDF 0.923 / 0.923 / 0.923 (n=13);
- every other layout 1.000 on all three (single-column PDF n=21, dense PDF n=12, DOCX tables n=13).

## The one failure: p17-pdf_two_col

- **Result:** 1 of 4 date ranges found, 1.9 years against 6.0, and the wrong graduation year.
- **Cause:** the column gutter wasn't detected on this page.
  - The left column (skills, education) is much shorter than the right (four jobs), so lines from the two columns were read interleaved.
  - The left column's "Education" heading then ended the experience section after the first job, and jobs 2–4 were read as education.
- **This is a real weakness, not noise.** The tuned set had no two-column page with this shape. The gutter rules were tuned there (`resume-rules-eval-2026-12-05.md`, "What this does not show"), so the tuned 1.000 overstated two-column reading.

## Why skills are identical

Skill mentions come from each profile's skill list, and the false positives come from fixed templates ("Machine learning" in a title, "Statistics" in a degree name, "Testing"). Both are the same under any seed, so skills precision and recall don't move. The held-out seed tests dates, names, education and layout reading; it doesn't test skill matching.
