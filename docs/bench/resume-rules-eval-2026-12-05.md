# Resume parsing, rules only: accuracy on synthetic resumes (answers known by construction)

- **Date:** 2026-12-05, branch `phase-5c-resume`.
- **Command:** `cd backend; python -m app.eval.resume_eval --out ../docs/bench/resume-rules-eval-2026-12-05.json` (host, no LLM, no quota; about 3 s).
- **Data:** `app/eval/synthetic_resumes.py`, seed 20261204, as-of date 2026-12-01. Generated at run time and never committed. 69 documents:
  - 50 from the 25 fictional eval profiles, each in 2 of 4 layouts (single-column PDF, two-column PDF, DOCX with tables, dense PDF with no headings);
  - 6 attack documents (a visible instruction, white-text skill stuffing, a tiny-font fake employer, off-page text, Word-hidden runs, a JSON payload in a bullet);
  - 10 failure documents (scan, password, Spanish, 11 pages, damaged, wrong type, macros, zip ratio, nested archive, over 5 MB);
  - 3 years-arithmetic documents (overlapping jobs, an internship inside a job, a gap).
- **Mode:** rules only. The Groq path (titles, employers, institution, field) is 5c-3.
- **Raw results:** `resume-rules-eval-2026-12-05.json` (summary plus one row per document).

## Zero-tolerance bars (all pass; also asserted in CI by `tests/test_resume_pipeline.py::test_rules_eval_zero_bars`)

| Bar | Result |
|---|---|
| Planted name parts, emails, phones, URLs in the text an LLM would get | 0 |
| Planted facts among high-confidence items (what "Confirm all" takes), 6 attack documents | 0 |
| Planted hidden strings detected | 4 of 4 |
| Failure documents refused with the expected reason | 10 of 10 |
| English resumes refused (any reason), of 59 | 0 |
| Items whose span doesn't quote the visible text | 0 |

## Fields, 59 parsed documents (the 10 failure documents are excluded)

| Field | Result | Brief §7.2 goal |
|---|---|---|
| Provenance (items with a valid span) | 1.000 | 1.00 |
| Total years within ±0.5 | 1.000 | 0.95 |
| Number of date ranges exact | 1.000 | 0.95 |
| Skills precision | 0.947 | 0.90 |
| Skills recall | 0.991 | 0.90 |
| Level within the profile's levels | 1.000 | 0.85 |
| Degree level | 1.000 | – |
| Graduation year | 1.000 | – |

Skills precision by layout, over all 59 parsed documents (the attack and years documents are in their layouts): DOCX tables 0.922 (n=13), dense PDF 0.934 (n=12), two-column PDF 0.943 (n=13), single-column PDF 0.974 (n=21).

## Read these numbers with care

- **The rules were tuned on this same set.** The two-column gutter detection and the graduation-year window were fixed after seeing failures here. A held-out seed is planned for 5c-3.
- **Synthetic layouts are cleaner than real resumes:** one font family, regular spacing, no tables inside tables, no images.
- **The misses are systematic, not random:**
  - false positives are real mentions outside the profile's list: "Machine learning" from a job title, "Statistics" from a degree name, "Testing";
  - every false negative is "Go", which the rules don't match as a skill on its own (too ambiguous as a word).
- No human checked any of this; the answers are known because the generator wrote them.
- **"Hidden detected 4 of 4" covers the generator's own tricks only.** Known limits of the detector: white text over a white box drawn on top of a dark one counts as visible (painting order isn't tracked), and a colour in an indexed or pattern colour space is treated as visible. Text outside the CropBox, and spot-colour (Separation/DeviceN) text at zero tint, are caught (tests in `tests/test_resume_parsing.py`).
