"""5b B0, first experiment (owner 2026-12-08): how a profile's field shapes profile mode.

5c-3 measured that a parsed field lowers profile-mode NDCG@10 by -0.092 [-0.171, -0.018]
(docs/bench/resume-downstream-2026-12-08.md). Before 5b, a profile with a field searched
with the field's words *instead of* its skills (`SearchRequest.query_text`). The eval
profiles have no `profile.field`; each has its own field in `EvalProfile.field`, which is
what these variants set.

Variants, each eval profile with its own field, on the frozen snapshot, with production's
interactive rerank (10@128):
- F0: no field (the Phase 4 profile-mode request: the skills are the query);
- F1: field, `search_field_mode="replace"` (production before 5b);
- F2: field, "combine" (field words plus skills);
- F3: field, "boost" (skills are the query; +`search_field_boost` for a field word in the
  job title). The boost can only reorder the reranked head (the fused top 10);
- F3b: field, "boost_fused" (as F3, and the same boost on the fused list, scaled to [0, 1],
  before the head is cut, so field-titled jobs can enter the top 10). Owner, 2026-12-10.
Both modes run. Query mode (the profile's typed query) must rank the same under every
variant: the field never enters it. Profile mode is the experiment.

    python -m app.eval.field_variants search      # rankings -> eval/labels/field-5b0/runs.jsonl
    python -m app.eval.field_variants pending     # unjudged pairs in any top 10
    python -m app.eval.field_variants build-pairs # then the Gemini fill (until_done)
    python -m app.eval.field_variants report --out FILE

Relevance is LLM-judged (Gemini gemini-3.5-flash-lite, `eval_judge` rubric, input v3:
Phase 4's final labels, 5c-3's fill and this fill); nothing here is human-labelled.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from app.eval import EVAL_DIR
from app.eval.metrics import ndcg_at_k, paired_bootstrap, recall_at_k, reciprocal_rank
from app.eval.pairs import pair_id
from app.eval.profiles import load_profiles
from app.eval.report import subset_drops
from app.retrieval.scoring import FieldChoice

SET = "eval-2026-11-25"
LABELS = EVAL_DIR / "labels" / SET
OTHER_FILLS = (EVAL_DIR / "labels" / "resume-5c3",)
FILL = EVAL_DIR / "labels" / "field-5b0"
RUNS = FILL / "runs.jsonl"
POSTED = FILL / "posted.json"
JUDGE_OUT = "judge-v3.jsonl"
# Groq on the full F0 and F2 lists (owner 2026-12-10): its own set, judged with Groq.
GROQ_FILL = EVAL_DIR / "labels" / "field-5b0-groq"
GROQ_OUT = "judge-groq-v3.jsonl"
GROQ_VARIANTS = ("F0", "F2")
K = 10
LIMIT = 30
RERANK = ("rerank_10_128", 10, 128)  # production's interactive setting (ADR 0003)
MODES = ("query", "profile")
# name -> (set the profile's field, Settings.search_field_mode)
VARIANTS: dict[str, tuple[bool, str]] = {
    "F0": (False, "replace"),
    "F1": (True, "replace"),
    "F2": (True, "combine"),
    "F3": (True, "boost"),
    "F3b": (True, "boost_fused"),
}
BASE = "F0"
# Phase 4's keyword ranking in profile mode (BM25 over the skills), already judged@10:
# the reference for B0's success test (profile-mode pipeline vs keyword, CI above 0).
KEYWORD = "profile:bm25"
SUBSETS = ("all pairs", "posted within 90 days")


def rows() -> list[dict[str, Any]]:
    if not RUNS.exists():
        return []
    return [json.loads(x) for x in RUNS.read_text(encoding="utf-8").splitlines()]


def phase4_runs() -> dict[tuple[str, str], list[str]]:
    """(profile id, variant) -> job ids, from Phase 4's runs.jsonl."""
    out: dict[tuple[str, str], list[str]] = {}
    for line in (LABELS / "runs.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        out[(r["profile_id"], r["variant"])] = r["job_ids"]
    return out


async def cmd_search(only: list[str]) -> int:
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.core.config import get_settings
    from app.core.redis import redis
    from app.eval.pooling import FixedBm25
    from app.eval.snapshot import load_snapshot, snapshot_engine
    from app.models import Job
    from app.retrieval.service import RerankProfile, build_engine, search

    settings = get_settings()
    profiles = load_profiles()
    wanted = only or sorted(profiles)
    pool = json.loads((LABELS / "pool.json").read_text(encoding="utf-8"))
    snapshot = load_snapshot(pool["snapshot"])
    engine = build_engine(settings, redis)
    engine.bm25 = FixedBm25(snapshot.bm25_dir)
    db = snapshot_engine(snapshot, settings.database_url)
    rerank = RerankProfile(*RERANK)
    FILL.mkdir(parents=True, exist_ok=True)
    done = {(r["profile_id"], r["mode"], r["variant"]) for r in rows()}
    async with async_sessionmaker(db)() as session:
        for pid in wanted:
            ep = profiles[pid]
            for mode in MODES:
                for name, (with_field, field_mode) in VARIANTS.items():
                    if (pid, mode, name) in done:
                        continue
                    profile = ep.profile.model_copy(
                        update={"field": FieldChoice(id=ep.field) if with_field else None}
                    )
                    request = ep.model_copy(update={"profile": profile}).search_request(
                        with_query=mode == "query", limit=LIMIT
                    )
                    variant_settings = settings.model_copy(update={"search_field_mode": field_mode})
                    response = await search(session, engine, request, variant_settings, rerank)
                    row = {
                        "profile_id": pid,
                        "mode": mode,
                        "variant": name,
                        "field": ep.field if with_field else None,
                        "field_mode": field_mode,
                        "query": response.query,
                        "job_ids": [str(r.job.id) for r in response.results],
                    }
                    with RUNS.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row) + "\n")
                print(f"{pid} {mode}: done", flush=True)
        # posted_at of every ranked job (the 90-day subset), from the snapshot.
        p4 = phase4_runs()
        ids = {j for r in rows() for j in r["job_ids"]}
        ids |= {
            j for (_, v), js in p4.items() if v in (KEYWORD, f"profile:{RERANK[0]}") for j in js
        }
        found = (
            await session.execute(
                select(Job.id, Job.posted_at).where(Job.id.in_([uuid.UUID(i) for i in ids]))
            )
        ).all()
    POSTED.write_text(
        json.dumps(
            {str(i): (p.isoformat() if p else "") for i, p in found}, indent=0, sort_keys=True
        ),
        encoding="utf-8",
    )
    await db.dispose()
    engine.close()
    await redis.aclose()
    return 0


def grades() -> dict[str, int]:
    """Phase 4's final Gemini labels, 5c-3's fill and this fill (same judge, rubric and
    input v3), each fill in its own set so Phase 4's committed set stays as it was."""
    from app.eval.pairs import load_judge, read_jsonl
    from app.eval.report import grades_of, label_sets

    out = grades_of(label_sets(LABELS)["final"]["gemini"])
    for folder in (*OTHER_FILLS, FILL):
        judge, export = folder / JUDGE_OUT, folder / "export" / "judge_labels-v3.jsonl"
        if judge.exists():
            out.update(grades_of(load_judge(judge)))
        elif export.exists():  # a fresh checkout: the judge file is gitignored
            out.update({str(r["pair_id"]): int(str(r["grade"])) for r in read_jsonl(export)})
        elif folder != FILL or (FILL / "pairs.jsonl").exists():
            # Never score with a fill's labels silently missing (before this fill is
            # built, `pending` runs without its labels, as it must).
            raise FileNotFoundError(f"no labels in {folder}: {JUDGE_OUT} or its export")
    return out


def rankings(mode: str) -> dict[str, dict[str, list[str]]]:
    """variant -> profile id -> job ids, plus "keyword" and "phase4" (profile mode)."""
    out: dict[str, dict[str, list[str]]] = {}
    for r in rows():
        if r["mode"] == mode:
            out.setdefault(r["variant"], {})[r["profile_id"]] = r["job_ids"]
    if mode == "profile":
        for (pid, v), ids in phase4_runs().items():
            if v == KEYWORD:
                out.setdefault("keyword", {})[pid] = ids
            elif v == f"profile:{RERANK[0]}":
                out.setdefault("phase4-F0", {})[pid] = ids
    return out


def pending() -> dict[str, Any]:
    """Pairs in any variant's top 10 (either mode) that have no Gemini label yet."""
    graded = grades()
    missing: set[str] = set()
    per: dict[str, int] = {}
    for r in rows():
        new = {pair_id(r["profile_id"], j) for j in r["job_ids"][:K]} - set(graded)
        per[f"{r['mode']}:{r['variant']}"] = per.get(f"{r['mode']}:{r['variant']}", 0) + len(new)
        missing |= new
    return {"unjudged_pairs": len(missing), "per_variant": per, "ids": sorted(missing)}


def groq_wanted() -> list[str]:
    """The Groq check on the full lists (owner 2026-12-10, option b): every pair in the
    F0 and F2 profile-mode top 10s that Groq has not judged yet (Phase 4's Groq labels
    cover the blind pairs only)."""
    from app.eval.report import grades_of, label_sets

    have = set(grades_of(label_sets(LABELS)["final"]["groq"]))
    prof = rankings("profile")
    wanted = {pair_id(p, j) for v in GROQ_VARIANTS for p, ids in prof[v].items() for j in ids[:K]}
    return sorted(wanted - have)


async def cmd_build_pairs(groq: bool = False) -> int:
    """Writes eval/labels/field-5b0/pairs.jsonl: every unjudged job in a top 10, built from
    the snapshot exactly as Phase 4's fill built its pairs. Then the Gemini fill:
    `python -m app.eval.until_done --log ... -- --set field-5b0 --provider gemini
    --input-version 3 --out judge-v3.jsonl`."""
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.core.config import get_settings
    from app.eval.cards import job_card
    from app.eval.pairs import EvalPair, write_jsonl
    from app.eval.pooling import job_facts
    from app.eval.snapshot import load_snapshot, snapshot_engine
    from app.models import Company, Job

    folder, tag = (GROQ_FILL, "field-5b0-groq") if groq else (FILL, "field-5b0")
    if (folder / "pairs.jsonl").exists():
        print(f"{folder}/pairs.jsonl exists; not rewritten", file=sys.stderr)
        return 1
    wanted = groq_wanted() if groq else pending()["ids"]
    if not wanted:
        print("nothing to judge")
        return 0
    split = [w.split(":", 1) for w in wanted]
    ids = {job for _, job in split}
    pool = json.loads((LABELS / "pool.json").read_text(encoding="utf-8"))
    db = snapshot_engine(load_snapshot(pool["snapshot"]), get_settings().database_url)
    async with async_sessionmaker(db)() as session:
        facts = await job_facts(session, ids)
        found = (
            await session.execute(
                select(Job, Company)
                .join(Company, Company.id == Job.company_id)
                .where(Job.id.in_([uuid.UUID(i) for i in ids]))
            )
        ).all()
    await db.dispose()
    cards = {str(job.id): job_card(job, company) for job, company in found}
    missing = sorted(ids - (set(cards) & set(facts)))
    if missing:
        print(f"{len(missing)} jobs not in the snapshot: {missing[:3]}", file=sys.stderr)
        return 1
    pairs = [
        EvalPair(
            pair_id=pair_id(pid, job),
            profile_id=pid,
            job=cards[job],
            variants={},
            strata={
                "source": facts[job].source,
                "employment": facts[job].engagement,
                "poster": facts[job].poster,
                "pool": tag,
            },
        )
        for pid, job in split
    ]
    folder.mkdir(parents=True, exist_ok=True)
    write_jsonl(folder / "pairs.jsonl", pairs)
    print(f"wrote {len(pairs)} pairs to {folder}/pairs.jsonl")
    return 0


def of_profile(graded: dict[str, int], pid: str, drop: set[str]) -> dict[str, int]:
    """Every judged job for the profile (minus the subset's dropped jobs): the ideal
    ranking NDCG divides by, as Phase 4 scores it."""
    prefix = f"{pid}:"
    return {
        k[len(prefix) :]: v
        for k, v in graded.items()
        if k.startswith(prefix) and k[len(prefix) :] not in drop
    }


def scores(ranked: list[str], g: dict[str, int]) -> dict[str, float | None]:
    """Condensed list (Phase 4 convention: unjudged jobs dropped before scoring)."""
    kept = [j for j in ranked if j in g]
    return {
        "ndcg10": ndcg_at_k(kept, g, K),
        "mrr": reciprocal_rank(kept, g),
        "recall30": recall_at_k(kept, g, LIMIT),
    }


def compare(
    a: dict[str, list[str]], b: dict[str, list[str]], graded: dict[str, int], drop: set[str]
) -> dict[str, Any]:
    """a minus b, paired by profile, per metric (95% paired bootstrap, 10,000 resamples)."""
    out: dict[str, Any] = {}
    for metric in ("ndcg10", "mrr", "recall30"):
        xs, ys = [], []
        for pid in sorted(set(a) & set(b)):
            g = of_profile(graded, pid, drop)
            x, y = scores(a[pid], g)[metric], scores(b[pid], g)[metric]
            if x is not None and y is not None:
                xs.append(x)
                ys.append(y)
        diff = paired_bootstrap(xs, ys) if xs else None
        out[metric] = {
            "profiles": len(xs),
            "a_mean": sum(xs) / len(xs) if xs else None,
            "b_mean": sum(ys) / len(ys) if ys else None,
            "a_minus_b": diff.as_dict() if diff else None,
        }
    overlaps = [len(set(a[p][:K]) & set(b[p][:K])) / K for p in sorted(set(a) & set(b))]
    out["top10_overlap_mean"] = sum(overlaps) / len(overlaps) if overlaps else None
    return out


def judged_at_10(ranked: dict[str, list[str]], graded: dict[str, int]) -> float | None:
    vals = [
        sum(1 for j in ids[:K] if pair_id(pid, j) in graded) / min(K, len(ids))
        for pid, ids in ranked.items()
        if ids
    ]
    return sum(vals) / len(vals) if vals else None


def report() -> dict[str, Any]:
    graded = grades()
    posted = json.loads(POSTED.read_text(encoding="utf-8")) if POSTED.exists() else {}
    snapshot_day = json.loads((LABELS / "pool.json").read_text(encoding="utf-8"))["snapshot"]
    facts = {j: {"posted_at": p, "quality": "", "source": ""} for j, p in posted.items()}
    drops = {name: d for name, d in subset_drops(facts, snapshot_day).items() if name in SUBSETS}
    prof, query = rankings("profile"), rankings("query")
    out: dict[str, Any] = {
        "judge": "gemini-3.5-flash-lite, eval_judge v1, input v3 (LLM-judged)",
        "snapshot": snapshot_day,
        "rerank": RERANK[0],
        "variants": {k: {"field": v[0], "field_mode": v[1]} for k, v in VARIANTS.items()},
        "judged_at_10": {
            f"{mode}:{v}": judged_at_10(r, graded)
            for mode, rs in (("profile", prof), ("query", query))
            for v, r in rs.items()
        },
        "query_mode_same_top30_as_F0": {
            v: sum(1 for p, ids in r.items() if ids == query[BASE].get(p)) for v, r in query.items()
        },
        "profiles": len(prof.get(BASE, {})),
    }
    pairs = [(v, BASE) for v in VARIANTS if v != BASE]
    pairs += [(v, "keyword") for v in VARIANTS]
    pairs += [(BASE, "phase4-F0")]
    out["profile_mode"] = {
        subset: {f"{a} - {b}": compare(prof[a], prof[b], graded, drop) for a, b in pairs}
        for subset, drop in drops.items()
    }
    out["profile_mode_dropped_jobs"] = {s: len(d) for s, d in drops.items()}
    return out


def robustness(variants: tuple[str, ...] = ("F1", "F2")) -> dict[str, Any]:
    """Brief step 7, as Phase 4 ran it: each variant minus F0 in profile mode, on the
    120 blind pairs only (plan.json), under Groq and under Gemini, a grade counting only
    if it was made from the same judge input as Gemini's final label (equal sha256).
    Condensed lists, so a list is scored on the blind jobs it happens to contain:
    coverage per variant is reported beside the numbers."""
    from app.eval.report import label_sets

    plan = json.loads((LABELS / "plan.json").read_text(encoding="utf-8"))
    blind = set(plan["blind"])
    final = label_sets(LABELS)["final"]
    ref = final["gemini"]
    judges = {
        name: {
            pid: r.label
            for pid, r in final[name].items()
            if pid in blind
            and r.input_sha256 is not None
            and pid in ref
            and r.input_sha256 == ref[pid].input_sha256
        }
        for name in ("gemini", "groq")
    }
    prof = rankings("profile")
    coverage = {
        v: {
            "blind_in_top10_mean": sum(
                sum(1 for j in ids[:K] if pair_id(p, j) in blind) for p, ids in prof[v].items()
            )
            / len(prof[v]),
            "profiles_with_no_blind_job_in_top30": sum(
                1 for p, ids in prof[v].items() if not any(pair_id(p, j) in blind for j in ids)
            ),
        }
        for v in (BASE, *variants)
    }
    return {
        "blind_pairs": len(blind),
        "hash_matched": {n: len(g) for n, g in judges.items()},
        "coverage": coverage,
        "comparisons": {
            f"{name} (blind pairs)": {
                f"{v} - {BASE}": compare(prof[v], prof[BASE], g, set()) for v in variants
            }
            for name, g in judges.items()
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.eval.field_variants")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("--profiles", nargs="*", default=[])
    sub.add_parser("pending")
    sub.add_parser("build-pairs")
    sub.add_parser("build-groq-pairs")
    r = sub.add_parser("report")
    r.add_argument("--out", type=Path)
    rb = sub.add_parser("robustness")
    rb.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "search":
        return asyncio.run(cmd_search(args.profiles))
    if args.cmd == "pending":
        p = pending()
        print(json.dumps({k: v for k, v in p.items() if k != "ids"}, indent=1))
        return 0
    if args.cmd == "build-pairs":
        return asyncio.run(cmd_build_pairs())
    if args.cmd == "build-groq-pairs":
        return asyncio.run(cmd_build_pairs(groq=True))
    result = robustness() if args.cmd == "robustness" else report()
    text = json.dumps(result, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
