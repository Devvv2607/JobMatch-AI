# 5b B0: how the profile's field shapes profile mode (2026-12-10)

All relevance numbers are **LLM-judged (Gemini)**: `gemini-3.5-flash-lite`, `eval_judge` v1
rubric, input v3. Nothing here is human-labelled. 25 fictional eval profiles, so the
study is underpowered: decisions rest on effect sizes with their 95% CIs, not on
significance.

## Why

The 5c-3 downstream check found that a field set by the resume parser lowers profile-mode
NDCG@10 by −0.092 [−0.171, −0.018] (`docs/bench/resume-downstream-2026-12-08.md`). Before
5b, a profile with a field searched with the field's words **instead of** its skills
(`SearchRequest.query_text`). B0's first experiment tests other ways to use the field.

## Setup

- **Variants**, each eval profile with its own field (`EvalProfile.field`; the Phase 4
  profiles have none in `profile.field`), flag `search_field_mode`:
  - **F0**: no field (the Phase 4 profile-mode request: the skills are the query);
  - **F1**: `replace`, the field's words replace the skills (**production today**);
  - **F2**: `combine`, field words plus skills as the query;
  - **F3**: `boost`, skills as the query, +0.1 on the final score when the job title has a
    field word (can only reorder the reranked top 10);
  - **F3b**: `boost_fused`, as F3, plus the same +0.1 on the fused list (scaled to [0, 1])
    before the top 10 is cut.
  The boost size was fixed before measuring (decision log, 2026-12-08 and 2026-12-10).
- **Pipeline**: production's interactive rerank 10@128 on the frozen snapshot 2026-11-25,
  both modes, top 30.
- **Labels**: Phase 4's final labels, 5c-3's fill, and this fill: 47 new pairs (every
  unjudged job in any variant's top 10), judged in one detached run on 2026-12-10, 48
  Gemini requests, 0 failures. Judged@10 is 1.000 for every list.
- **Scoring**: condensed lists, ideal ranking from every judged job for the profile
  (Phase 4's convention); paired bootstrap 95% CI, 10,000 resamples. Recall@30 counts
  judged-relevant jobs (grade ≥ 2) in the top 30.
- **Subsets**: all pairs; posted within 90 days of the snapshot (334 jobs dropped).

## Query mode

The field never enters query mode. Measured: every variant's top 30 is identical to F0's
for **25 of 25** profiles (`query_mode_same_top30_as_F0`).

## Profile mode: each variant against F0 (no field)

ΔNDCG@10, mean [95% CI], a − b:

| Comparison | All pairs | Posted ≤ 90 days | Top-10 overlap |
|---|---|---|---|
| F1 − F0 (production today) | **−0.155 [−0.263, −0.056]** | **−0.166 [−0.275, −0.066]** | 0.03 |
| F2 − F0 (combine) | +0.044 [+0.001, +0.087] | +0.042 [−0.003, +0.087] | 0.60 |
| F3 − F0 (boost) | +0.003 [−0.001, +0.009] | +0.004 [+0.000, +0.009] | 1.00 |
| F3b − F0 (boost, fused) | +0.003 [−0.006, +0.012] | +0.003 [−0.005, +0.013] | 0.90 |

MRR and Recall@30, all pairs:

| Comparison | ΔMRR | ΔRecall@30 |
|---|---|---|
| F1 − F0 | −0.157 [−0.373, +0.057] | −0.239 [−0.346, −0.133] |
| F2 − F0 | +0.138 [+0.021, +0.264] | −0.042 [−0.094, +0.007] |
| F3 − F0 | +0.000 [+0.000, +0.000] | +0.000 [+0.000, +0.000] |
| F3b − F0 | −0.001 [−0.003, +0.001] | −0.014 [−0.031, +0.001] |

Means (all pairs): NDCG@10 F0 0.524, F1 0.368, F2 0.568, F3 0.527, F3b 0.527.

## Profile mode against keyword (B0's success test)

Keyword is Phase 4's profile-mode BM25 ranking over the skills (`profile:bm25` in
`eval/labels/eval-2026-11-25/runs.jsonl`). B0's success test: the profile-mode pipeline
beats keyword with a paired 95% CI above 0.

| Comparison | All pairs | Posted ≤ 90 days |
|---|---|---|
| F0 − keyword | +0.029 [−0.023, +0.080] | +0.010 [−0.046, +0.061] |
| F1 − keyword | −0.126 [−0.236, −0.026] | −0.156 [−0.269, −0.050] |
| **F2 − keyword** | **+0.074 [+0.017, +0.129]** | +0.052 [−0.005, +0.107] |
| F3 − keyword | +0.033 [−0.021, +0.083] | +0.014 [−0.043, +0.067] |
| F3b − keyword | +0.032 [−0.023, +0.084] | +0.013 [−0.045, +0.067] |

## Reading

- **Production's field handling (F1) is worse than no field**, on both subsets, with
  CIs well below 0. Its top 10 shares 0.03 of F0's jobs on average: the field's few
  generic words ("backend engineer") replace the profile's skills. This matches 5c-3's
  −0.092 with parsed fields and is a **production fix candidate**.
- **F2 (combine) is the only variant that moves NDCG@10 up**: +0.044 [+0.001, +0.087] on
  all pairs, +0.042 [−0.003, +0.087] on the ≤90-day subset. Under the brief's
  non-inferiority rule (CI lower bound above −0.01) it passes on both subsets. Against
  keyword, its CI is above 0 on all pairs, but not on the ≤90-day subset. MRR rises; Recall@30 dips
  (−0.042 [−0.094, +0.007]), so F2 puts relevant jobs higher in a slightly narrower top 30.
- **The boosts (F3, F3b) change almost nothing**: no clear change; not worse.
- **Caveats**: one judge (Gemini); four variants compared with F0, so the F2 result is the
  best of four and its "above 0" on all pairs is not Holm-corrected; the Groq robustness
  check on the blind pairs (brief, step 7) has not run yet.
- **Drift check**: F0 re-run today against Phase 4's stored `profile:rerank_10_128`
  ranking: top-10 overlap 0.94, ΔNDCG@10 +0.008 [−0.000, +0.020] (all pairs), so the
  code changes since Phase 4 barely move this baseline.

## Reproduce

In the `ingest` image with the current code mounted (`make` EVAL_RUN):
- `python -m app.eval.field_variants search` (250 searches, ~4 min on the laptop);
- `python -m app.eval.field_variants pending`, `build-pairs`, then
  `python -m app.eval.until_done --log /eval/labels/field-5b0/judge.log -- --set field-5b0 --provider gemini --input-version 3 --out judge-v3.jsonl`;
- `python -m app.eval.field_variants report --out /docs/bench/field-variants-2026-12-10.json`.

Rankings: `eval/labels/field-5b0/runs.jsonl` (job ids only) and `posted.json`. Labels:
`eval/labels/field-5b0/export/` (pair index and Gemini labels, no posting text). The raw
pairs, judge file and log are gitignored, as in Phase 4.
