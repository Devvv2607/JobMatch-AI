"""Rule text: people read `describe` (country names, words for enum values); the eval
judge reads `judge_text`, which must not change, because stored judge labels are keyed by
a hash of the judge input (app/eval/judge.py, `input_sha256`)."""

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.eval.profiles import load_profiles
from app.ingest.countries import country_name
from app.retrieval.rules import (
    DealbreakerRule,
    EmploymentTypeRule,
    MinSalaryNative,
    SeniorityRule,
    WorkEligibility,
    WorkplaceRule,
)

SNAPSHOT = Path(__file__).parent / "fixtures" / "eval_dealbreaker_text.json"


def test_the_judge_reads_the_same_dealbreaker_text_as_before() -> None:
    """The 25 eval profiles' dealbreakers, as the judge reads them, equal the text
    captured from main before 5c changed `describe` (commit 08be43a)."""
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    profiles = load_profiles()
    assert {pid: p.dealbreakers() for pid, p in profiles.items()} == expected


def test_people_read_country_names_and_words() -> None:
    assert WorkEligibility(country="IN").describe() == "Open to candidates in India"
    assert WorkEligibility(country="TT").describe() == "Open to candidates in Trinidad and Tobago"
    assert WorkplaceRule(allowed=["onsite", "hybrid"]).describe() == "Workplace: on-site or hybrid"
    assert SeniorityRule(allowed=["junior", "mid", "senior"]).describe() == (
        "Level: junior, mid or senior"
    )
    assert EmploymentTypeRule(allowed=["full_time", "contract"]).describe() == (
        "Employment: full-time or contract"
    )


def test_no_rule_text_shows_an_enum_value() -> None:
    rules = [
        WorkplaceRule(allowed=["remote", "hybrid", "onsite"]),
        EmploymentTypeRule(allowed=["full_time", "part_time", "contract", "internship"]),
    ]
    for rule in rules:
        assert "_" not in rule.describe()
        assert "onsite" not in rule.describe()


def test_country_name_falls_back_to_the_code() -> None:
    assert country_name("in") == "India"
    assert country_name("ZZ") == "ZZ"


def test_min_salary_in_rupees_a_year() -> None:
    rule = TypeAdapter(DealbreakerRule).validate_python(
        {"kind": "min_salary", "amount": 1_200_000, "currency": "inr", "interval": "year"}
    )
    assert isinstance(rule, MinSalaryNative)
    assert rule.currency == "INR"
    # 1,200,000 INR at 103.4520 INR and 1.1014 USD per EUR (fx_rates.yaml, 2026-11-16).
    assert rule.usd_per_year() == round(1_200_000 * 1.1014 / 103.4520)
    assert rule.describe() == (
        f"Salary at least INR 1,200,000 a year (about USD {rule.usd_per_year():,} a year)"
    )


def test_min_salary_per_month_is_annualised() -> None:
    rule = MinSalaryNative(amount=5000, currency="USD", interval="month")
    assert rule.usd_per_year() == 60_000
    assert rule.describe() == "Salary at least USD 5,000 a month (about USD 60,000 a year)"
    assert MinSalaryNative(amount=90_000, currency="USD").describe() == (
        "Salary at least USD 90,000 a year"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "min_salary", "amount": 100, "currency": "X1Z"},
        {"kind": "min_salary", "amount": 0, "currency": "USD"},
        {"kind": "min_salary", "amount": 100, "currency": "USD", "interval": "week"},
    ],
)
def test_min_salary_refuses_what_the_table_cannot_convert(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TypeAdapter(DealbreakerRule).validate_python(bad)


def test_an_unknown_currency_is_read_but_refused_in_requests() -> None:
    """Stored profiles stay readable after a currency leaves the rate table; requests
    that save or search refuse it."""
    from app.retrieval.rules import unsupported_rules
    from app.retrieval.schemas import SearchRequest

    rule = TypeAdapter(DealbreakerRule).validate_python(
        {"kind": "min_salary", "amount": 100, "currency": "xyz"}
    )
    assert rule.currency == "XYZ"  # type: ignore[union-attr]
    assert unsupported_rules([rule]) == [rule]
    with pytest.raises(ValueError):
        rule.usd_per_year()  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="rate table"):
        SearchRequest(query="python", rules=[rule])
