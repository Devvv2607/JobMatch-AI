"""Downstream check (docs/briefs/phase-5c.md §7.3): what parsing errors cost in matches.

For each of the 25 eval profiles, rendered as a single-column PDF from the held-out
seed's facts, two searches run on the frozen 2026-11-25 snapshot:
- **true:** the profile as the eval yaml has it;
- **parsed:** what the user would have if they accepted every suggestion (the real
  `apply_confirmation`), on top of the profile's true query and dealbreakers, with the
  fields a resume fills (skills, years, level, field) cleared first, so only what
  parsing produced differs.
Both modes, as Phase 4 reports them (query: the profile's query plus the profile;
profile: the profile alone, the retrievers reading its skills), with the production
interactive rerank (10@128). The pilot (2026-12-05) found query mode's top 10 barely
depends on the profile, so profile mode is where parsing errors can show.

    python -m app.eval.resume_downstream search --parser rules|groq|groq-nofield [--profiles ..]
    python -m app.eval.resume_downstream pending   # unjudged pairs in parsed top 10s
    python -m app.eval.resume_downstream report --out FILE

Relevance is LLM-judged (Gemini, Phase 4's final labels, `eval_judge` rubric, input v3);
nothing here is human-labelled.
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.eval import EVAL_DIR
from app.eval.metrics import ndcg_at_k, paired_bootstrap
from app.eval.pairs import pair_id
from app.eval.profiles import EvalProfile, load_profiles
from app.eval.resume_eval import HELD_OUT_SEED
from app.eval.resume_llm_eval import OUT as GROQ_FILE
from app.eval.resume_llm_eval import done_lines
from app.eval.synthetic_resumes import AS_OF, Doc, single_column_set
from app.profile.schemas import StoredProfile
from app.resume import files, pipeline
from app.resume.review import apply_confirmation
from app.resume.schemas import ConfirmedItem, ConfirmRequest, Item, ParseResult
from app.retrieval.scoring import Preferences, SearchProfile

SET = "eval-2026-11-25"
LABELS = EVAL_DIR / "labels" / SET
OUT_DIR = EVAL_DIR / "synthetic_resumes" / "downstream"
FILL = EVAL_DIR / "labels" / "resume-5c3"
JUDGE_OUT = "judge-v3.jsonl"
K = 10
VARIANT = "rerank_10_128"  # production's interactive setting (ADR 0003)
MODES = ("query", "profile")
# Owner, 2026-12-05: the Groq-parsed profile with `field` removed, to separate the field
# effect from the rest (single level, skills).
ABLATION = "groq-nofield"
PARSERS = ("rules", "groq", ABLATION)


def runs_file(parser: str) -> Path:
    return OUT_DIR / f"runs-{parser}.jsonl"


def docs() -> dict[str, Doc]:
    return {d.truth.profile_id or "": d for d in single_column_set(load_profiles(), HELD_OUT_SEED)}


async def parsed_items(doc: Doc, parser: str) -> list[Item] | None:
    """Every suggestion the parse made (rules: run now; groq: from the Groq eval file).
    None if the Groq parse isn't done yet."""
    if parser == "rules":
        outcome = await pipeline.run(files.sniff(doc.data), doc.data, today=AS_OF, llm=None)
        return list(outcome.result.items)
    for row in done_lines(GROQ_FILE):
        if row["doc_id"] == doc.truth.doc_id:
            return [Item.model_validate(i) for i in row["items"]]
    return None


def parsed_profile(true: EvalProfile, items: list[Item]) -> SearchProfile:
    """The true profile with skills, years, level and field replaced by what accepting
    every suggestion gives."""
    base = true.profile.model_copy(deep=True)
    prefs = base.preferences.model_copy(update={"seniority": []})
    cleared = SearchProfile(field=None, skills=[], years_experience=None, preferences=prefs)
    current = StoredProfile(profile=cleared, rules=list(true.rules), updated_at=datetime.now(UTC))
    body = ConfirmRequest(
        items=[ConfirmedItem(id=i.id, field=i.field, value=i.value) for i in items],
        removed=[],
        include_internships=False,
    )
    _, stored = apply_confirmation(ParseResult(items=items), body, current)
    return stored.profile


def _preferences_kept(true: SearchProfile, parsed: SearchProfile) -> bool:
    a, b = true.preferences, parsed.preferences
    return isinstance(b, Preferences) and (a.workplace, a.countries) == (b.workplace, b.countries)


async def cmd_search(parser: str, only: list[str]) -> int:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.core.config import get_settings
    from app.core.redis import redis
    from app.eval.pooling import FixedBm25
    from app.eval.snapshot import load_snapshot, snapshot_engine
    from app.retrieval.service import RerankProfile, build_engine, search

    settings = get_settings()
    profiles = load_profiles()
    by_profile = docs()
    wanted = only or sorted(by_profile)
    pool = json.loads((LABELS / "pool.json").read_text(encoding="utf-8"))
    snapshot = load_snapshot(pool["snapshot"])
    engine = build_engine(settings, redis)
    engine.bm25 = FixedBm25(snapshot.bm25_dir)
    db = snapshot_engine(snapshot, settings.database_url)
    rerank = RerankProfile(VARIANT, 10, 128)
    out = runs_file(parser)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = (
        {(r["profile_id"], r["mode"]) for r in map(json.loads, out.read_text().splitlines())}
        if out.exists()
        else set()
    )
    async with async_sessionmaker(db)() as session:
        for pid in wanted:
            if all((pid, m) in done for m in MODES):
                continue
            true = profiles[pid]
            items = await parsed_items(by_profile[pid], parser)
            if items is None:
                print(f"{pid}: no {parser} parse yet, skipped", flush=True)
                continue
            parsed = parsed_profile(true, items)
            if parser == ABLATION:
                parsed = parsed.model_copy(update={"field": None})
            if not _preferences_kept(true.profile, parsed):
                raise RuntimeError(f"{pid}: the parsed profile lost the true preferences")
            for mode in MODES:
                if (pid, mode) in done:
                    continue
                ranked: dict[str, list[str]] = {}
                for name, profile in (("true", true.profile), ("parsed", parsed)):
                    request = true.model_copy(update={"profile": profile}).search_request(
                        with_query=mode == "query", limit=30
                    )
                    response = await search(session, engine, request, settings, rerank)
                    ranked[name] = [str(r.job.id) for r in response.results]
                row = {
                    "profile_id": pid,
                    "mode": mode,
                    "parser": parser,
                    "doc_id": by_profile[pid].truth.doc_id,
                    "true": ranked["true"],
                    "parsed": ranked["parsed"],
                    "parsed_profile": parsed.model_dump(mode="json"),
                }
                with out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                t10, p10 = ranked["true"][:K], ranked["parsed"][:K]
                print(
                    f"{pid} {mode}: top-10 overlap {len(set(t10) & set(p10))}/10, "
                    f"same order {t10 == p10}",
                    flush=True,
                )
    await db.dispose()
    engine.close()
    await redis.aclose()
    return 0


def grades() -> dict[str, int]:
    """Phase 4's final Gemini labels, plus this check's own fill (same judge, rubric and
    input v3) in its separate set, so Phase 4's committed set stays as it was."""
    from app.eval.pairs import load_judge
    from app.eval.report import grades_of, label_sets

    own = load_judge(FILL / JUDGE_OUT) if (FILL / JUDGE_OUT).exists() else {}
    return {**grades_of(label_sets(LABELS)["final"]["gemini"]), **grades_of(own)}


async def cmd_build_pairs() -> int:
    """Writes eval/labels/resume-5c3/pairs.jsonl: every unjudged job in a true or parsed
    top 10, as a pair built from the snapshot exactly as Phase 4's fill built its pairs.
    Then: `python -m app.eval.cli judge --set resume-5c3 --provider gemini
    --input-version 3 --out judge-v3.jsonl`."""
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.core.config import get_settings
    from app.eval.cards import job_card
    from app.eval.pairs import EvalPair, load_pairs, write_jsonl
    from app.eval.pooling import job_facts
    from app.eval.snapshot import load_snapshot, snapshot_engine
    from app.models import Company, Job

    wanted = pending()["ids"]
    have = (
        {p.pair_id for p in load_pairs(FILL / "pairs.jsonl")}
        if (FILL / "pairs.jsonl").exists()
        else set()
    )
    if have:
        print(f"{FILL}/pairs.jsonl exists ({len(have)} pairs); not rewritten", file=sys.stderr)
        return 1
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
                "pool": "resume-5c3",
            },
        )
        for pid, job in split
    ]
    FILL.mkdir(parents=True, exist_ok=True)
    write_jsonl(FILL / "pairs.jsonl", pairs)
    print(f"wrote {len(pairs)} pairs to {FILL}/pairs.jsonl")
    return 0


def of_profile(graded: dict[str, int], pid: str) -> dict[str, int]:
    """Every judged job for the profile (Phase 4's pool, its fill and this check's fill):
    the ideal ranking NDCG divides by, as Phase 4 scores it, so a list's score doesn't
    depend on which other list it is compared with."""
    prefix = f"{pid}:"
    return {k[len(prefix) :]: v for k, v in graded.items() if k.startswith(prefix)}


def rows(parser: str) -> list[dict[str, Any]]:
    path = runs_file(parser)
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def pending(parsers: tuple[str, ...] = PARSERS) -> dict[str, Any]:
    """Pairs in any top 10 (true or parsed) that have no Gemini label yet."""
    graded = grades()
    missing: set[str] = set()
    per: dict[str, int] = {}
    for parser in parsers:
        for row in rows(parser):
            new = {
                pair_id(row["profile_id"], j)
                for j in row["parsed"][:K] + row["true"][:K]
                if pair_id(row["profile_id"], j) not in graded
            }
            per[f"{parser}:{row['mode']}:{row['profile_id']}"] = len(new)
            missing |= new
    return {"unjudged_pairs": len(missing), "per_profile": per, "ids": sorted(missing)}


def report(parser: str) -> dict[str, Any]:
    return {"parser": parser, **{mode: report_mode(parser, mode) for mode in MODES}}


def report_mode(parser: str, mode: str) -> dict[str, Any]:
    graded = grades()
    data = [r for r in rows(parser) if r["mode"] == mode]
    true_scores, parsed_scores, overlaps, coverage = [], [], [], []
    per = []
    for row in data:
        pid = row["profile_id"]
        g = of_profile(graded, pid)
        # Condensed lists (Phase 4 convention): unjudged jobs are dropped before scoring.
        t = ndcg_at_k([j for j in row["true"] if j in g], g, K)
        p = ndcg_at_k([j for j in row["parsed"] if j in g], g, K)
        overlap = len(set(row["true"][:K]) & set(row["parsed"][:K])) / K
        judged = sum(1 for j in row["parsed"][:K] if j in g) / K
        per.append(
            {
                "profile_id": pid,
                "true": t,
                "parsed": p,
                "overlap": overlap,
                "same_order": row["true"][:K] == row["parsed"][:K],
                "judged": judged,
            }
        )
        if t is not None and p is not None:
            true_scores.append(t)
            parsed_scores.append(p)
        overlaps.append(overlap)
        coverage.append(judged)
    diff = paired_bootstrap(parsed_scores, true_scores) if true_scores else None
    return {
        "pairs": len(true_scores),
        "variant": f"{mode}:{VARIANT}",
        "top10_same_order": sum(1 for x in per if x["same_order"]),
        "judge": "gemini-3.5-flash-lite (Phase 4 final labels, input v3), LLM-judged",
        "ndcg10_true_mean": sum(true_scores) / len(true_scores) if true_scores else None,
        "ndcg10_parsed_mean": sum(parsed_scores) / len(parsed_scores) if parsed_scores else None,
        "ndcg10_parsed_minus_true": diff.as_dict() if diff else None,
        "top10_overlap_mean": sum(overlaps) / len(overlaps) if overlaps else None,
        "top10_overlap_distribution": {
            str(k / K): sum(1 for o in overlaps if o == k / K) for k in range(K + 1)
        },
        "parsed_top10_judged_mean": sum(coverage) / len(coverage) if coverage else None,
        "per_profile": per,
    }


def ranking(side: str, mode: str) -> dict[str, list[str]]:
    """profile id -> ranked job ids, for "true" or a parser's parsed profile. The true
    ranking is taken from the groq rows (any parser's rows carry the same one)."""
    source = "groq" if side == "true" else side
    key = "true" if side == "true" else "parsed"
    return {r["profile_id"]: r[key] for r in rows(source) if r["mode"] == mode}


def compare(a: str, b: str, mode: str) -> dict[str, Any]:
    """NDCG@10 of a minus b, paired by profile (condensed lists), with top-10 overlap."""
    graded = grades()
    ra, rb = ranking(a, mode), ranking(b, mode)
    xs, ys, overlaps = [], [], []
    for pid in sorted(set(ra) & set(rb)):
        g = of_profile(graded, pid)
        x = ndcg_at_k([j for j in ra[pid] if j in g], g, K)
        y = ndcg_at_k([j for j in rb[pid] if j in g], g, K)
        overlaps.append(len(set(ra[pid][:K]) & set(rb[pid][:K])) / K)
        if x is not None and y is not None:
            xs.append(x)
            ys.append(y)
    diff = paired_bootstrap(xs, ys) if xs else None
    return {
        "a": a,
        "b": b,
        "mode": mode,
        "profiles": len(xs),
        "ndcg10_a_mean": sum(xs) / len(xs) if xs else None,
        "ndcg10_b_mean": sum(ys) / len(ys) if ys else None,
        "ndcg10_a_minus_b": diff.as_dict() if diff else None,
        "top10_overlap_mean": sum(overlaps) / len(overlaps) if overlaps else None,
    }


COMPARISONS = (
    ("groq", "true"),
    (ABLATION, "true"),
    ("groq", ABLATION),
    ("rules", "true"),
)


def full_report() -> dict[str, Any]:
    return {
        "judge": "gemini-3.5-flash-lite, eval_judge rubric, input v3 (LLM-judged)",
        "label_set": SET,
        "variant": VARIANT,
        "main_mode": "profile",
        "note": "query mode's top 10 barely depends on the profile: it can't show parsing effects",
        "comparisons": {
            mode: {f"{a} - {b}": compare(a, b, mode) for a, b in COMPARISONS} for mode in MODES
        },
        "per_parser": {parser: report(parser) for parser in PARSERS},
        "causes": causes(),
        "true_top10_differs_from_phase4_runs": drift(),
        "fill": fill_summary(),
    }


def causes() -> dict[str, Any]:
    """How each parsed profile differs from the true one (profile-mode rows): the field
    set, the levels, the skill set. Counts over the 25 profiles."""
    from collections import Counter

    profiles = load_profiles()
    out: dict[str, Any] = {
        "true_profiles_with_a_field": sum(1 for p in profiles.values() if p.profile.field),
        "true_levels_per_profile": dict(
            sorted(Counter(len(p.profile.preferences.seniority) for p in profiles.values()).items())
        ),
    }
    for parser in ("rules", "groq"):
        fields: Counter[str] = Counter()
        extra: Counter[str] = Counter()
        missing: Counter[str] = Counter()
        level = skills = 0
        for row in (r for r in rows(parser) if r["mode"] == "profile"):
            true = profiles[row["profile_id"]].profile
            parsed = SearchProfile.model_validate(row["parsed_profile"])
            fields[parsed.field.id if parsed.field else "none"] += 1
            level += sorted(true.preferences.seniority) != sorted(parsed.preferences.seniority)
            t = {s.lower(): s for s in true.skills}
            p = {s.lower(): s for s in parsed.skills}
            skills += set(t) != set(p)
            extra.update(p[k] for k in set(p) - set(t))
            missing.update(t[k] for k in set(t) - set(p))
        out[parser] = {
            "field": dict(fields.most_common()),
            "level_differs": level,
            "skill_set_differs": skills,
            "extra_skills": dict(extra.most_common()),
            "missing_skills": dict(missing.most_common()),
        }
    return out


def drift() -> dict[str, list[str]]:
    """Profiles whose true top-10 set today differs from Phase 4's committed rankings
    (runs.jsonl, same variant): the code has moved since Phase 4's labels were made."""
    phase4: dict[tuple[str, str], list[str]] = {}
    for line in (LABELS / "runs.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        mode, variant = r["variant"].split(":", 1)
        if variant == VARIANT:
            phase4[(r["profile_id"], mode)] = r["job_ids"]
    return {
        mode: sorted(
            pid
            for pid, ranked in ranking("true", mode).items()
            if set(ranked[:K]) != set(phase4.get((pid, mode), [])[:K])
        )
        for mode in MODES
    }


def fill_summary() -> dict[str, Any]:
    """This check's own judge fill (committed export under eval/labels/resume-5c3/export)."""
    from app.eval.pairs import load_judge, load_pairs

    pairs = load_pairs(FILL / "pairs.jsonl") if (FILL / "pairs.jsonl").exists() else []
    labels = load_judge(FILL / JUDGE_OUT) if (FILL / JUDGE_OUT).exists() else {}
    return {
        "set": FILL.name,
        "pairs": len(pairs),
        "labels": len(labels),
        "models": sorted({r.model for r in labels.values()}),
        "prompts": sorted({r.prompt for r in labels.values()}),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.eval.resume_downstream")
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("search")
    s.add_argument("--parser", choices=PARSERS, required=True)
    s.add_argument("--profiles", default="")
    sub.add_parser("pending")
    sub.add_parser("build-pairs")
    r = sub.add_parser("report")
    r.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.command == "build-pairs":
        return asyncio.run(cmd_build_pairs())
    if args.command == "search":
        only = [p for p in args.profiles.split(",") if p]
        return asyncio.run(cmd_search(args.parser, only))
    result = pending() if args.command == "pending" else full_report()
    text = json.dumps({k: v for k, v in result.items() if k != "ids"}, indent=2) + "\n"
    print(text)
    if args.command == "report" and args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
