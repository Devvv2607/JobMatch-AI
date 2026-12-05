"""Writes the few small committed resume fixtures (docs/briefs/phase-5c.md §5).

    cd backend; python -m tests.fixtures.resumes.make_fixtures

Every file is fictional: made-up names, @example.com addresses and 555 numbers, from the
seeded synthetic generator (app/eval/synthetic_resumes.py). Re-running gives the same
content. The tests read the committed files, so they also catch a change in how the PDF
and DOCX libraries write files.
"""

import random
from dataclasses import asdict
from pathlib import Path

from app.eval.profiles import load_profiles
from app.eval.synthetic_resumes import (
    Truth,
    attack_set,
    facts,
    failure_set,
    render,
)

HERE = Path(__file__).resolve().parent


def build() -> dict[str, bytes]:
    profiles = load_profiles()
    profile = profiles["p08"]
    truth, jobs, extra = facts(profile, random.Random("fixtures"))  # noqa: S311
    t = Truth(**{**asdict(truth), "doc_id": "fixture", "layout": "", "kind": "pdf"})
    failures = {d.truth.doc_id: d.data for d in failure_set(profiles)}
    attacks = {d.truth.doc_id: d.data for d in attack_set(profiles)}
    return {
        "single.pdf": render("pdf_single", t, jobs, extra),
        "two-column.pdf": render("pdf_two_col", t, jobs, extra),
        "tables.docx": render("docx_tables", t, jobs, extra),
        "hidden-runs.docx": attacks["a5-docx-vanish"],
        "image-only.pdf": failures["f-scanned"],
        "password.pdf": failures["f-password"],
        "malformed.pdf": failures["f-corrupt"],
    }


def main() -> None:
    for name, data in build().items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data):,} bytes")


if __name__ == "__main__":
    main()
