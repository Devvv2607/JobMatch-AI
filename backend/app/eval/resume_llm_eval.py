"""The Groq resume eval (phase 5c-3): the production parse path on the held-out
synthetic resumes, scored against answers known by construction.

    python -m app.eval.resume_llm_eval run [--limit N]     # resumable; stops at the cap
    python -m app.eval.resume_llm_eval report --out FILE  # summary of what is done

- **Documents:** the held-out seed's documents that reach the LLM (every group but the
  failure set, which is refused before any call): 59, plus 12 single-column renderings
  for the downstream check (group "downstream", not in the accuracy numbers).
- **Path:** exactly what users get under the Groq choice: redaction, the span check,
  `data_class="personal"`, no cache. The chain is Groq only (no Ollama fallback), so
  every reported number comes from one model (owner decision, 2026-12-05).
- **One model:** each line records the model; a run whose configured model differs
  from the file's refuses to start.
- **Resumable:** one fsynced JSON line per finished document; a document is skipped if
  its id is in the file. A document cut short by the daily quota is not written.
- **Quota:** on Groq's daily cap the run prints "STOPPED: groq daily quota" and exits,
  for `app.eval.until_done` to wait and start it again.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.core.llm.types import Completion, LLMProvider, Message, ProviderError
from app.eval import EVAL_DIR
from app.eval.profiles import load_profiles
from app.eval.resume_eval import HELD_OUT_SEED, DocResult, score, summarise
from app.eval.synthetic_resumes import AS_OF, Doc, build, single_column_set
from app.resume import files, pipeline
from app.resume import llm as resume_llm
from app.resume.errors import ResumeRejected

# Fictional resumes: kept with the generated files (gitignored), not in eval/private.
OUT = EVAL_DIR / "synthetic_resumes" / "groq" / f"heldout-{HELD_OUT_SEED}.jsonl"
GROQ_TIMEOUT = 60.0
# Seconds between documents: one resume is ~4k tokens, and Groq's free tier allows a few
# thousand tokens a minute per model, so pacing avoids per-minute refusals.
PACE_SECONDS = 30.0
MAX_UNAVAILABLE = 3


class Recording:
    """Wraps the Groq provider: counts answers (for JSON validity) and tokens, and
    notes a daily-quota refusal, which the client otherwise turns into "unavailable"."""

    def __init__(self, inner: LLMProvider) -> None:
        self.inner = inner
        self.name, self.model = inner.name, inner.model
        self.answers = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.daily_cap = False

    async def complete(
        self, messages: list[Message], *, temperature: float, max_tokens: int, json_mode: bool
    ) -> Completion:
        try:
            done = await self.inner.complete(
                messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode
            )
        except ProviderError as exc:
            self.daily_cap = self.daily_cap or exc.daily_cap
            raise
        self.answers += 1
        self.prompt_tokens += done.prompt_tokens or 0
        self.completion_tokens += done.completion_tokens or 0
        return done


def documents() -> list[Doc]:
    """The held-out documents that reach the LLM, then the single-column renderings the
    downstream check needs that the main set doesn't already have (group "downstream":
    parsed for the matching check, left out of the field accuracy)."""
    docs = [d for d in build(seed=HELD_OUT_SEED) if d.truth.group != "failure"]
    have = {d.truth.doc_id for d in docs}
    extra = single_column_set(load_profiles(), seed=HELD_OUT_SEED)
    return docs + [d for d in extra if d.truth.doc_id not in have]


def done_lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
        f.flush()
        os.fsync(f.fileno())


def groq_provider(settings: Settings, http: httpx.AsyncClient) -> LLMProvider:
    chain = resume_llm.providers_for("groq", settings, http, GROQ_TIMEOUT)
    groq = [p for p in chain if p.name == "groq"]
    if not groq:
        raise SystemExit("GROQ_API_KEY is not set: the Groq eval needs it (.env).")
    return groq[0]


async def parse_one(doc: Doc, provider: Recording, settings: Settings) -> dict[str, Any]:
    """One document through the production path. Returns its line for the file."""
    client = resume_llm.build_client([provider], settings)
    started = time.perf_counter()
    needs_choice = None
    try:
        kind = files.sniff(doc.data)
        outcome = await pipeline.run(kind, doc.data, today=AS_OF, llm=client)
        if outcome.needs_choice:
            # What a user who clicks "Read it anyway" gets (name still unknown).
            needs_choice = outcome.needs_choice
            outcome = await pipeline.run(
                kind, doc.data, today=AS_OF, llm=client, name_choice="continue"
            )
    except ResumeRejected as exc:
        result = DocResult(doc.truth.doc_id, doc.truth.group, doc.truth.layout, reason=exc.reason)
        return {"result": asdict(result), "needs_choice": None, "llm": None, "items": []}
    seconds = time.perf_counter() - started
    result = score(doc, outcome, seconds, llm=True)
    invalid = "llm_invalid_output" in outcome.result.notes
    unavailable = "llm_unavailable" in outcome.result.notes
    return {
        "result": asdict(result),
        "needs_choice": needs_choice,
        "llm": {
            "answers": provider.answers,
            # Valid on the first answer; valid only after the client's repair; never.
            "json": "invalid"
            if invalid
            else (
                "unavailable" if unavailable else ("first" if provider.answers == 1 else "repaired")
            ),
            "prompt_tokens": provider.prompt_tokens,
            "completion_tokens": provider.completion_tokens,
            "provider": outcome.llm_provider,
            "model": outcome.llm_model,
        },
        "items": [i.model_dump(mode="json") for i in outcome.result.items],
    }


async def run(path: Path, limit: int | None, pace: float = PACE_SECONDS) -> int:
    settings = get_settings()
    rows = done_lines(path)
    models = {r["model"] for r in rows}
    if models and models != {settings.groq_model}:
        print(
            f"REFUSED: the file has model(s) {sorted(models)}, GROQ_MODEL is {settings.groq_model}"
        )
        return 2
    done = {r["doc_id"] for r in rows}
    todo = [d for d in documents() if d.truth.doc_id not in done]
    if limit is not None:
        todo = todo[:limit]
    print(
        f"{len(done)} done, {len(todo)} to run this round, model {settings.groq_model}", flush=True
    )
    async with httpx.AsyncClient() as http:
        inner = groq_provider(settings, http)
        unavailable = 0
        for n, doc in enumerate(todo):
            if n:
                await asyncio.sleep(pace)
            provider = Recording(inner)
            line = await parse_one(doc, provider, settings)
            if provider.daily_cap:
                print("STOPPED: groq daily quota", flush=True)
                break
            if line["llm"] and line["llm"]["json"] == "unavailable":
                # Not the daily cap: an outage or a per-minute refusal. Not written, so
                # it is tried again; several in a row end the round.
                print(f"{doc.truth.doc_id}: groq unavailable, not recorded", flush=True)
                unavailable += 1
                if unavailable >= MAX_UNAVAILABLE:
                    print("STOPPED after consecutive failures", flush=True)
                    break
                continue
            unavailable = 0
            _append(
                path,
                {
                    "doc_id": doc.truth.doc_id,
                    "model": settings.groq_model,
                    "seed": HELD_OUT_SEED,
                    **line,
                },
            )
            llm = line["llm"]
            if llm is None:  # refused before any call (reason recorded in the result)
                print(f"{doc.truth.doc_id}: refused, {line['result']['reason']}", flush=True)
                continue
            print(
                f"{doc.truth.doc_id}: json {llm['json']}, tokens "
                f"{llm['prompt_tokens']}+{llm['completion_tokens']}",
                flush=True,
            )
    left = len({d.truth.doc_id for d in documents()} - {r["doc_id"] for r in done_lines(path)})
    print(f"{left} documents left", flush=True)
    return 0


def report(path: Path) -> dict[str, Any]:
    rows = done_lines(path)
    # Field accuracy on the held-out set only; the downstream renderings are counted.
    results = [DocResult(**r["result"]) for r in rows if r["result"]["group"] != "downstream"]
    summary = summarise(results)
    llm = [r["llm"] for r in rows if r.get("llm")]
    json_counts = {
        k: sum(1 for x in llm if x["json"] == k) for k in ("first", "repaired", "invalid")
    }
    by_json: dict[str, Any] = {}
    for status in ("first", "repaired", "invalid"):
        held = [
            DocResult(**r["result"])
            for r in rows
            if r["result"]["group"] != "downstream" and (r["llm"] or {}).get("json") == status
        ]
        by_json[status] = summarise(held)["overall"] if held else None
    return {
        **summary,
        # After **summary, whose own "mode" says how the documents were scored.
        "mode": "groq",
        "by_json": by_json,
        "seed": HELD_OUT_SEED,
        "models": sorted({r["model"] for r in rows}),
        "documents_done": len(rows),
        "documents_total": len(documents()),
        "downstream_documents": sum(1 for r in rows if r["result"]["group"] == "downstream"),
        "json": json_counts,
        "tokens": {
            "prompt": sum(x["prompt_tokens"] for x in llm),
            "completion": sum(x["completion_tokens"] for x in llm),
        },
        "needs_choice": sum(1 for r in rows if r.get("needs_choice")),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.eval.resume_llm_eval")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int)
    r.add_argument("--out", type=Path, default=OUT)
    r.add_argument("--pace", type=float, default=PACE_SECONDS)
    rep = sub.add_parser("report")
    rep.add_argument("--file", type=Path, default=OUT)
    rep.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.command == "run":
        return asyncio.run(run(args.out, args.limit, args.pace))
    summary = report(args.file)
    text = json.dumps(summary, indent=2) + "\n"
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
