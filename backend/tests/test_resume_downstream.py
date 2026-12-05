"""The downstream check's logic (app/eval/resume_downstream.py), without a database: the
parsed profile keeps the true query, rules and preferences; the comparison is paired by
profile and scores condensed lists; pending counts unjudged jobs in true and parsed
top 10s once."""

from typing import Any

import pytest

from app.eval import resume_downstream as d
from app.eval.profiles import load_profiles
from app.resume.schemas import Item


def item(i: str, field: str, value: str) -> Item:
    return Item(id=i, field=field, value=value, source="rule", confidence="high")


def test_the_parsed_profile_replaces_only_what_a_resume_fills() -> None:
    true = load_profiles()["p08"]
    parsed = d.parsed_profile(
        true,
        [item("s1", "skill", "Python"), item("s2", "skill", "Kafka"), item("y", "years", "3")],
    )
    assert parsed.skills == ["Python", "Kafka"]
    assert parsed.years_experience == 3.0
    assert parsed.field is None
    p, t = parsed.preferences, true.profile.preferences
    assert (p.workplace, p.countries) == (t.workplace, t.countries)


def fake_rows(monkeypatch: pytest.MonkeyPatch, data: dict[str, list[dict[str, Any]]]) -> None:
    monkeypatch.setattr(d, "rows", lambda parser: data.get(parser, []))


def test_compare_is_paired_by_profile_and_condensed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_rows(
        monkeypatch,
        {
            "groq": [
                # parsed ranks the relevant job second; "x" is unjudged and dropped.
                {
                    "profile_id": "p01",
                    "mode": "profile",
                    "true": ["a", "b"],
                    "parsed": ["x", "b", "a"],
                },
                {"profile_id": "p02", "mode": "profile", "true": ["c"], "parsed": ["c"]},
            ],
        },
    )
    monkeypatch.setattr(d, "grades", lambda: {"p01:a": 3, "p01:b": 0, "p02:c": 2})
    out = d.compare("groq", "true", "profile")
    assert out["profiles"] == 2
    assert out["ndcg10_b_mean"] == 1.0
    assert out["ndcg10_a_minus_b"]["mean"] < 0
    assert out["top10_overlap_mean"] == pytest.approx((0.2 + 0.1) / 2)


def test_pending_counts_true_and_parsed_top_tens_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_rows(
        monkeypatch,
        {
            "rules": [
                {"profile_id": "p01", "mode": "profile", "true": ["a", "n1"], "parsed": ["n2"]}
            ],
            "groq": [{"profile_id": "p01", "mode": "query", "true": ["a"], "parsed": ["n1", "n3"]}],
        },
    )
    monkeypatch.setattr(d, "grades", lambda: {"p01:a": 2})
    assert d.pending()["ids"] == ["p01:n1", "p01:n2", "p01:n3"]
