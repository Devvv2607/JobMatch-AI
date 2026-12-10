# Downstream check: what resume parsing changes in matches (LLM-judged, Gemini)

- **Date:** 2026-12-08, branch `phase-5c-eval`. Brief: `docs/briefs/phase-5c.md` §7.3; plan and ablation from the owner (decision log, 2026-12-05).
- **Relevance is LLM-judged (Gemini):** gemini-3.5-flash-lite, `eval_judge` v1 rubric, input v3 (section-aware). Labels are Phase 4's final Gemini labels (`eval-2026-11-25`) plus this check's fill. There are no human labels.
- **Profiles:** the 25 eval profiles, each rendered as a single-column PDF from the held-out seed's facts (20261205). Every comparison is paired by profile, n = 25.
- **Searches:** frozen snapshot 2026-11-25, production interactive rerank (10@128), top 30.
  - **Query mode:** the profile's query plus the profile.
  - **Profile mode:** the profile alone, so the retrievers read its skills and field.
  - Since 5b B0 (2026-12-10) the default `search_field_mode` is `skills`; these numbers were made with the earlier behaviour, so reproducing them needs `SEARCH_FIELD_MODE=replace` (`docs/bench/field-variants-2026-12-10.md`).
- **Profiles compared:**
  - **true:** the eval profile as written.
  - **parsed:** product behaviour. The parse's suggestions are all accepted through the real `apply_confirmation`, on top of the true query, dealbreakers and location preferences, with skills, years, level and field cleared first.
  - **groq-nofield:** the Groq-parsed profile with `field` removed (the owner's ablation).
- **Scoring:** NDCG@10 on condensed lists (unjudged jobs dropped), with the ideal ranking taken from every judged job for the profile, as in Phase 4 (`app/eval/evaluate.py`). Paired bootstrap 95% CI, 10,000 resamples.
- **Judged coverage:** every job in every true and parsed top 10 was judged. That needed 202 new pairs (`fill` in the raw results), judged in one detached run on 2026-12-08. The run's log (`eval/synthetic_resumes/downstream/judge.log`, gitignored) counts 218 of the day's 480 Gemini requests, including retries. Judged@10 is 1.000 for every list (`parsed_top10_judged_mean`).
- **Commands:**
  - searches: `python -m app.eval.resume_downstream search --parser rules|groq|groq-nofield` (in the `ingest` image, current code mounted);
  - pairs: `... build-pairs`, then `python -m app.eval.until_done ... -- --set resume-5c3 --provider gemini --input-version 3 --out judge-v3.jsonl`;
  - report: `python -m app.eval.resume_downstream report --out docs/bench/resume-downstream-2026-12-08.json`.
- **Raw results:** `resume-downstream-2026-12-08.json`, including the cause counts below (`causes`). Rankings are in the gitignored `eval/synthetic_resumes/downstream/`.
- **Labels:** the fill's export is committed under `eval/labels/resume-5c3/export/` (pair index and Gemini labels, no posting text); the raw pairs and judge file are gitignored, as in Phase 4.

## Main result: profile mode

| Comparison (a − b) | NDCG@10 a | NDCG@10 b | a − b [95% CI] | Top-10 overlap |
|---|---|---|---|---|
| **Groq-parsed − true** | 0.424 | 0.524 | **−0.099 [−0.184, −0.020]** | 0.13 |
| Groq-parsed without field − true | 0.516 | 0.524 | −0.008 [−0.031, +0.012] | 0.86 |
| **Groq-parsed − Groq-parsed without field** (the field effect) | 0.424 | 0.516 | **−0.092 [−0.171, −0.018]** | 0.16 |
| Rules-parsed − true | 0.515 | 0.524 | −0.009 [−0.031, +0.011] | 0.85 |

- **With every Groq suggestion accepted, profile-mode matches are worse:** −0.099 NDCG@10 [−0.184, −0.020], and the top 10s share 1.3 jobs out of 10 on average.
- **Rules-only parsing shows no clear difference** from the true profile: −0.009 [−0.031, +0.011].

## Two causes, named separately

1. **The field effect: clear, and it accounts for the Groq result.**
   - Groq suggests a field for 22 of 25 profiles (ml_ai 6, data 5, backend 4, product_analyst 4, full_stack 3). None of the 25 true profiles has a field; rules never set one.
   - Removing only the field takes the Groq profile from −0.099 to −0.008 against true. Parsed vs parsed without field is −0.092 [−0.171, −0.018].
   - **The field was usually right:** Groq's field, accuracy on synthetic resumes (answers known by construction), is 0.831 on the held-out documents, 49/59 (`resume-groq-eval-2026-12-08.md`). So this is about how profile-mode retrieval uses the field, not a parsing error. It's a lever for 5b's B0 (`docs/briefs/phase-5.md`).
2. **The single-level effect: no clear difference detected, and not isolated.**
   - Both parsers suggest one level inferred from years, while 21 of the 25 eval profiles list two (3 list one, 1 lists three; for example intern+junior becomes intern). The level differs on 22 of 25 profiles for both parsers.
   - Its effect is inside the "without field − true" and "rules − true" comparisons: −0.008 [−0.031, +0.012] and −0.009 [−0.031, +0.011]. Neither excludes 0.
   - Those comparisons also include skill differences (the skill set differs on 13 of 25 profiles for Groq and 14 of 25 for rules: an extra "Machine learning" (6), "Testing" (4) or "Statistics" (2) from fixed template text, and "Go" missed once by Groq and twice by rules). So the level effect isn't measured on its own. No run here changed the level alone.
   - The backlog item (suggest the adjacent level too) is in `docs/briefs/phase-5.md`, to decide in 5b.

## Query mode: parsing barely shows here

| Comparison (a − b) | NDCG@10 a | NDCG@10 b | a − b [95% CI] | Top-10 overlap |
|---|---|---|---|---|
| Groq-parsed − true | 0.520 | 0.523 | −0.003 [−0.007, +0.001] | 1.00 |
| Groq-parsed without field − true | 0.520 | 0.523 | −0.003 [−0.007, +0.001] | 1.00 |
| Groq-parsed − Groq-parsed without field | 0.520 | 0.520 | +0.000 [+0.000, +0.000] | 1.00 |
| Rules-parsed − true | 0.519 | 0.523 | −0.004 [−0.008, −0.000] | 1.00 |

- **The typed query decides the top 10.** In every comparison the top-10 sets are identical (overlap 1.00); only the order within them moves.
- Rules-parsed − true is −0.004 [−0.008, −0.0002]: the CI narrowly excludes 0, a decrease of a few thousandths from reordering within identical top-10 sets.

## Limits

- **25 synthetic profiles and resumes, one judge** (Gemini). Phase 4 found its judges disagree on some comparisons, and no second judge was run here.
- **"True" is the eval profile,** which has no field and, for 21 of 25 profiles, two levels. A user filling in the profile by hand might set both differently.
- **Product behaviour means accepting every suggestion.** On the review screen a user can remove the field or the level before saving.
- **The rankings have moved since Phase 4's labels were made.** The true top-10 set differs from Phase 4's `runs.jsonl` (same variant) for 15 of 25 profiles in query mode and 10 of 25 in profile mode (`true_top10_differs_from_phase4_runs`). Every job in these lists was judged anyway, so the comparison isn't affected.
