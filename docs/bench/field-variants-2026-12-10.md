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
  - **F1**: `replace`, the field's words replace the skills (**production before 5b B0**);
  - **F2**: `combine`, field words plus skills as the query;
  - **F3**: `boost`, skills as the query, +0.1 on the final score when the job title has a
    field word (can only reorder the reranked top 10);
  - **F3b**: `boost_fused`, as F3, plus the same +0.1 on the fused list (scaled to [0, 1])
    before the top 10 is cut.
  The boost size was fixed before measuring (decision log, 2026-12-08 and 2026-12-10).
- **Pipeline**: production's interactive rerank 10@128 on the frozen snapshot 2026-11-25,
  both modes, top 30.
- **Labels**: Phase 4's final labels, 5c-3's fill, and this fill: 47 new pairs (every
  unjudged job in any variant's top 10), judged in one detached run on 2026-12-10, all 47
  labelled (`eval/labels/field-5b0/export/`; 48 Gemini requests per the run's gitignored
  log `eval/labels/field-5b0/judge.log`). Judged@10 is 1.000 for every list.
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
| F1 − F0 (production before 5b B0) | **−0.155 [−0.263, −0.056]** | **−0.166 [−0.275, −0.066]** | 0.03 |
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
  −0.092 with parsed fields. It was production's behaviour; the default is now F0
  (decision below).
- **F2 (combine) is the only variant with a sizeable NDCG@10 gain**; its CI excludes 0 on
  all pairs only: +0.044 [+0.001, +0.087] on all pairs, +0.042 [−0.003, +0.087] on the
  ≤90-day subset. Under the brief's
  non-inferiority rule (CI lower bound above −0.01) it passes on both subsets. Against
  keyword, its CI is above 0 on all pairs, but not on the ≤90-day subset. MRR +0.138
  [+0.021, +0.264]; Recall@30 −0.042 [−0.094, +0.007], no clear difference.
- **The boosts (F3, F3b) change almost nothing**: +0.003 to +0.004, CIs at or barely above
  0 (F3 on the ≤90-day subset: +0.004 [+0.000, +0.009]); negligible.
- **Caveats**: one judge (Gemini) on the full lists; F2 is the **best of four variants
  tested**, and its "above 0" on all pairs is not Holm-corrected. The robustness check
  below cannot settle F2; a Groq judgment of the full lists is running.
- **Drift check**: F0 re-run today against Phase 4's stored `profile:rerank_10_128`
  ranking: top-10 overlap 0.94, ΔNDCG@10 +0.008 [−0.000, +0.020] (all pairs), so the
  code changes since Phase 4 barely move this baseline.

## Robustness (brief, step 7)

As Phase 4 ran it: profile mode, the 120 blind pairs only (`plan.json`), a grade counted
only if made from the same judge input as Gemini's final label (all 120 are, for both
judges), condensed lists. No new judging: Phase 4's Groq labels (`openai/gpt-oss-120b`)
cover the blind pairs. Raw: `field-variants-robustness-2026-12-10.json`
(`python -m app.eval.field_variants robustness`).

ΔNDCG@10 against F0, LLM-judged:

| Comparison | Groq, blind pairs | Gemini, same blind pairs | Gemini, all pairs (above) |
|---|---|---|---|
| F1 − F0 | −0.371 [−0.540, −0.195] | −0.377 [−0.526, −0.224] | −0.155 [−0.263, −0.056] |
| F2 − F0 | −0.106 [−0.193, −0.031] | −0.107 [−0.198, −0.031] | +0.044 [+0.001, +0.087] |

**The blind sample cannot judge variants that move away from the pooled jobs.** The blind
pairs were sampled from Phase 4's pool, which F0-like rankings built. With condensed
lists, a variant that brings in new jobs is scored only on the few blind jobs it keeps:

| Variant | Blind jobs in the top 10 (mean) | Profiles with no blind job in the top 30 |
|---|---|---|
| F0 | 1.40 | 2 of 25 |
| F1 | 0.20 | 13 of 25 |
| F2 | 1.12 | 4 of 25 |

Groq and Gemini agree on the blind pairs almost exactly, and Gemini's own F2 result
changes sign between the blind pairs and all pairs: the negative blind-pair number comes
from the sample, not from a judge disagreeing. What the check does show:
- **F1 is worse than F0 on NDCG@10 under both judges**, on the blind pairs and on all
  pairs (its MRR CIs touch or include 0).
- **F2 is not shown non-inferior** to F0 by a second judge.

## Decision (owner, 2026-12-10)

- **The production default is now `skills` (F0): the field stays out of the query.** The
  skills are what a profile-only search reads; the field's words are used only when a
  profile has no skills. `replace` (F1) is kept only so this experiment can be re-run.
- **F2 waits for Groq on the full lists**: every pair in the F0 and F2 profile-mode top
  10s that Groq had not judged (309 pairs, counted by
  `python -m app.eval.field_variants build-groq-pairs`; set `field-5b0-groq`), judged with
  `openai/gpt-oss-120b`, input v3, in a detached `until_done` run started 2026-12-10
  (about 4 days at Groq's free-tier daily tokens). If Groq finds F2 non-inferior to F0 on
  the full lists (CI lower bound above −0.01, both subsets), a follow-up PR switches the
  default to `combine`.
- **Profile mode stays under "claims we will not make"** (`docs/claims.md`). F2's result
  may be stated only as: better than keyword on all pairs (LLM-judged (Gemini)), not shown
  on postings from the last 90 days, the best of four variants tested, and not confirmed
  by a second judge.

## Reproduce

In the `ingest` image with the current code mounted (`make` EVAL_RUN):
- `python -m app.eval.field_variants search` (250 searches, ~4 min on the laptop);
- `python -m app.eval.field_variants pending`, `build-pairs`, then
  `python -m app.eval.until_done --log /eval/labels/field-5b0/judge.log -- --set field-5b0 --provider gemini --input-version 3 --out judge-v3.jsonl`;
- `python -m app.eval.field_variants report --out /docs/bench/field-variants-2026-12-10.json`.

Rankings: `eval/labels/field-5b0/runs.jsonl` (job ids only) and `posted.json`. Labels:
`eval/labels/field-5b0/export/` (pair index and Gemini labels, no posting text). The raw
pairs, judge file and log are gitignored, as in Phase 4.
