# Resume parsing with Groq, held-out seed: accuracy on synthetic resumes (answers known by construction)

- **Date:** run 2026-12-05 08:12 to 2026-12-08 06:06 UTC; report 2026-12-08. Branch `phase-5c-eval`.
- **Model:** `openai/gpt-oss-120b` on Groq's free tier, JSON mode, for every document. The model is recorded per document; the runner refuses a file with a different model (`app/eval/resume_llm_eval.py`).
- **Run:** a detached container (`jm-resume-groq`) running `python -m app.eval.until_done --module "app.eval.resume_llm_eval run" ...`. It stopped at Groq's daily token cap and resumed on its own.
- **Report command:** `docker compose run --rm --no-deps -v ./backend/app:/app/app -v ./docs:/app/docs ingest python -m app.eval.resume_llm_eval report --out /app/docs/bench/resume-groq-eval-2026-12-08.json`.
- **Raw results:** `resume-groq-eval-2026-12-08.json`. Per-document lines are in the gitignored `eval/synthetic_resumes/groq/heldout-20261205.jsonl` (fictional data).
- **Documents:** 71, generated at run time and never committed.
  - **59 held-out documents** that reach the LLM (seed 20261205; the 10 failure documents are refused before any call). Every accuracy number below (accuracy on synthetic resumes, answers known by construction) is on these 59.
  - **12 extra single-column PDFs** for the downstream check, parsed but not counted in the accuracy numbers.
- **Duration:** three days instead of the two quota days planned. The laptop slept and shut down uncleanly during the run, and one round ran for two days without a timestamped log line (decision log, 2026-12-08; `until_done` now supervises rounds).

## JSON validity (gpt-oss-120b)

| | All 71 documents | Held-out 59 |
|---|---|---|
| Valid on the first answer | 29 (40.8%) | 22 (37.3%) |
| Valid after the repair step | 32 (45.1%) | 28 (47.5%) |
| **Valid in the end** | **61 (85.9%)** | **50 (84.7%)** |
| Still invalid after repair (the user gets rules only) | 10 (14.1%) | 9 (15.3%) |

- **"Repaired" includes Groq's `400 json_validate_failed` answers.** This eval found that the client gave up on those; now the model's `failed_generation` text goes to the repair step like any invalid output (decision log, 2026-12-05).
- **Invalid documents by layout (all 71):** dense PDF 4, two-column PDF 3, single-column PDF 2, DOCX tables 1.

## Held-out results (59 documents)

| Field | Rules only, held-out (`resume-rules-eval-heldout-2026-12-05.md`) | Rules + Groq, held-out | Brief §7.2 goal |
|---|---|---|---|
| Provenance | 1.000 | 1.000 | 1.00 |
| Total years within ±0.5 | 0.983 | 0.983 | 0.95 |
| Number of date ranges exact | 0.983 | 0.983 | 0.95 |
| Skills precision | 0.947 | 0.943 | 0.90 |
| Skills recall | 0.991 | 0.995 | 0.90 |
| Level within the profile's levels | 1.000 | 1.000 | 0.85 |
| Degree level | 1.000 | 1.000 | – |
| Graduation year | 0.983 | 0.983 | – |
| Titles and employers found (recall) | – (rules don't read them) | 0.836 | – |
| Titles and employers precision | – | 1.000 | – |
| Field | – | 0.831 (49/59) | – |
| Institution | – | 0.831 (49/59) | – |

**The LLM fields are limited by JSON validity, not by what the model reads.** Split by JSON status (`by_json` in the raw results):

| JSON status | Documents | Titles and employers found | Field | Institution |
|---|---|---|---|---|
| Valid on the first answer | 22 | 1.000 | 0.955 (21/22) | 0.955 (21/22) |
| Valid after repair | 28 | 1.000 | 1.000 | 1.000 |
| Still invalid | 9 | 0.000 | 0.000 | 0.000 |

So on the 50 documents with valid JSON, titles and employers were all found, and field and institution were right on 49 of 50. Every other miss is one of the 9 documents whose JSON stayed invalid.

**By layout** (titles and employers found / field):
- DOCX tables: 0.962 / 0.923 (n=13);
- single-column PDF: 0.921 / 0.905 (n=21);
- dense PDF: 0.760 / 0.667 (n=12);
- two-column PDF: 0.667 / 0.769 (n=13).

**Zero-tolerance bars (Groq run):**
- redaction leaks in the text sent to Groq: 0;
- planted facts at high confidence: 0;
- English resumes refused: 0;
- provenance failures: 0.

The hidden-text and failure-document bars are rules-only checks, reported in the held-out rules report (4 of 4 and 10 of 10).

## Cost

- **Tokens recorded:** 100,698 prompt and 90,523 completion over 71 documents. That's about 1,400 + 1,300 per document, completion included: gpt-oss-120b spends tokens reasoning before the JSON.
- **This undercounts:** a `json_validate_failed` answer carries no token counts, so those calls are recorded as 0.
- **Mean wall time:** 9.3 s per held-out document (59; 9.2 s over all 71), including Groq's per-minute waits (not the 30 s pacing between documents).

## What this does not show

- **Synthetic resumes from fixed templates.** Accuracy on real resumes isn't measured.
- **One model.** No comparison with other Groq models or the local model; the Ollama pilot is deferred (decision log, 2026-12-05).
- **The JSON failure rate is the main weakness.** 15% of held-out documents fall back to rules only. Lowering it (a smaller schema, a second repair, another model) is a possible follow-up; none was tried here.
