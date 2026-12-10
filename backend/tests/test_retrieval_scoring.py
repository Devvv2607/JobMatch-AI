"""Fusion, re-score and explanation: pure functions."""

import uuid

import pytest
from pydantic import ValidationError

from app.retrieval.schemas import SearchRequest
from app.retrieval.scoring import (
    FIELD_SEARCH_TEXT,
    Components,
    FieldChoice,
    JobFacts,
    Preferences,
    SearchProfile,
    Weights,
    experience_fit,
    explain,
    field_in_title,
    final_score,
    preference_matches,
    preference_score,
    rrf,
    sigmoid,
    skill_match,
)

A, B, C, D = (uuid.uuid4() for _ in range(4))
W = Weights(rerank=0.6, skills=0.25, experience=0.1, preferences=0.05)


def facts(**overrides: object) -> JobFacts:
    values: dict[str, object] = {
        "skills": ["Python", "PostgreSQL", "Kubernetes"],
        "seniority": "senior",
        "remote_policy": "remote",
        "work_countries": [],
        "eligibility_scope": "worldwide",
    }
    values.update(overrides)
    return JobFacts(**values)  # type: ignore[arg-type]


def test_rrf_sums_reciprocal_ranks_and_rewards_agreement() -> None:
    fused = dict(rrf([[A, B, C], [B, D]], k=60))
    assert fused[B] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[A] == pytest.approx(1 / 61)
    assert fused[D] == pytest.approx(1 / 62)
    assert [job for job, _ in rrf([[A, B, C], [B, D]], k=60)][:1] == [B]


def test_rrf_ties_keep_first_seen_order_and_empty_lists_are_fine() -> None:
    assert [job for job, _ in rrf([[A], [B]], k=60)] == [A, B]
    assert rrf([[], []], k=60) == []


def test_sigmoid_is_stable_for_large_logits() -> None:
    assert sigmoid(0) == 0.5
    assert sigmoid(800) == 1.0
    assert sigmoid(-800) == 0.0


def test_skills_are_compared_by_canonical_name() -> None:
    profile = SearchProfile(skills=["postgres", "python", "Rust"])
    match = skill_match(profile, ["Python", "PostgreSQL", "Kubernetes"])
    assert match.matched == ["Python", "PostgreSQL"]
    assert match.missing == ["Kubernetes"]
    assert match.coverage == pytest.approx(2 / 3)


def test_skill_coverage_is_unknown_without_profile_skills_or_posting_skills() -> None:
    assert skill_match(None, ["Python"]).coverage is None
    assert skill_match(SearchProfile(skills=["Python"]), []).coverage is None


@pytest.mark.parametrize(
    ("years", "fit", "score"),
    [(7, "within", 1.0), (3, "below", 0.5), (12, "above", 0.5), (0, "below", 0.0)],
)
def test_experience_fit_against_the_level_band(years: float, fit: str, score: float) -> None:
    result, value = experience_fit(SearchProfile(years_experience=years), "senior")
    assert result.expected_years == (5, 10)
    assert result.fit == fit
    assert value == pytest.approx(score)


def test_experience_is_unknown_without_years() -> None:
    result, value = experience_fit(SearchProfile(), "senior")
    assert (result.fit, value) == ("unknown", None)


def test_preferences_score_one_zero_or_half_when_the_posting_is_silent() -> None:
    profile = SearchProfile(
        preferences=Preferences(workplace=["remote"], countries=["India"], seniority=["mid"])
    )
    matches = preference_matches(
        profile, facts(remote_policy="unknown", eligibility_scope="listed", work_countries=["IN"])
    )
    assert [(m.name, m.match) for m in matches] == [
        ("workplace", None),
        ("countries", True),
        ("seniority", False),
    ]
    assert preference_score(matches) == pytest.approx((0.5 + 1 + 0) / 3)
    assert preference_score([]) is None


def test_final_score_is_the_weighted_mean_of_available_components_only() -> None:
    only_rerank = Components(rerank=0.8, skills=None, experience=None, preferences=None)
    assert final_score(only_rerank, W) == pytest.approx(0.8)
    nothing = Components(rerank=None, skills=None, experience=None, preferences=None)
    assert final_score(nothing, W) == 0.0
    no_rerank = Components(rerank=None, skills=0.5, experience=None, preferences=None)
    assert final_score(no_rerank, W) == pytest.approx(0.5)
    full = Components(rerank=0.8, skills=0.5, experience=1.0, preferences=0.0)
    assert final_score(full, W) == pytest.approx(0.6 * 0.8 + 0.25 * 0.5 + 0.1 * 1.0)


def test_explain_builds_the_object_from_structured_fields() -> None:
    profile = SearchProfile(skills=["Python"], years_experience=6)
    explanation, components = explain(profile, facts(), 0.0, flags=[])
    assert explanation.skills.matched == ["Python"]
    assert explanation.skills.missing == ["PostgreSQL", "Kubernetes"]
    assert explanation.experience.fit == "within"
    assert components.rerank == 0.5


def test_a_request_needs_a_query_or_profile_skills() -> None:
    # No profile at all is valid: the API then uses the user's stored profile
    # (app/api/search.py), and refuses if that has nothing to search with either.
    assert not SearchRequest().has_search_terms()
    with pytest.raises(ValidationError):
        SearchRequest(query="   ", profile=SearchProfile(years_experience=3))
    request = SearchRequest(profile=SearchProfile(skills=["postgres", "Python", "python"]))
    assert request.query_text() == "PostgreSQL Python"
    assert SearchRequest(query="  data   engineer ").query_text() == "data engineer"


def test_unknown_rule_kinds_and_countries_are_rejected() -> None:
    with pytest.raises(ValidationError):
        SearchRequest.model_validate({"query": "x", "rules": [{"kind": "astrology"}]})
    with pytest.raises(ValidationError):
        SearchRequest.model_validate(
            {"query": "x", "rules": [{"kind": "work_eligibility", "country": "Atlantis"}]}
        )


def test_field_mode_decides_what_a_profile_only_search_reads() -> None:
    # 5b B0: "skills" (the default since B0) keeps the field out of the query; "replace"
    # (before 5b) searched the field's words instead of the skills.
    profile = SearchProfile(field=FieldChoice(id="backend"), skills=["postgres", "Python"])
    request = SearchRequest(profile=profile)
    assert request.query_text() == "PostgreSQL Python"
    assert request.query_text("skills") == "PostgreSQL Python"
    assert request.query_text("replace") == "backend engineer"
    assert request.query_text("combine") == "backend engineer PostgreSQL Python"
    assert request.query_text("boost") == "PostgreSQL Python"
    # Without skills, "boost" still has the field's words to search with.
    field_only = SearchRequest(profile=SearchProfile(field=FieldChoice(id="data")))
    assert field_only.query_text("boost") == FIELD_SEARCH_TEXT["data"]
    assert field_only.query_text() == FIELD_SEARCH_TEXT["data"]
    assert field_only.query_text("combine") == FIELD_SEARCH_TEXT["data"]
    # Without a field every mode reads the skills.
    skills_only = SearchRequest(profile=SearchProfile(skills=["Python"]))
    modes = ("skills", "replace", "combine", "boost", "boost_fused")
    assert {skills_only.query_text(m) for m in modes} == {"Python"}
    # A typed query is never changed by the field.
    typed = SearchRequest(query="rust developer", profile=profile)
    assert {typed.query_text(m) for m in ("replace", "combine", "boost")} == {"rust developer"}


@pytest.mark.parametrize(
    ("field", "title", "hit"),
    [
        ("ml_ai", "Senior ML Engineer", True),
        ("ml_ai", "Machine Learning Scientist", True),
        ("ml_ai", "AI/ML Platform Lead", True),
        ("ml_ai", "Email Marketing Manager", False),  # "ai" only as a whole word
        ("data", "Big Data Engineer", True),
        ("data", "Database Administrator", False),
        ("backend", "Back-end Developer (Go)", True),
        ("backend", "Backend Engineer", True),
        ("backend", "Frontend Engineer", False),
        ("full_stack", "Full Stack Developer", True),
        ("full_stack", "Fullstack Engineer", True),
        ("product_analyst", "Senior Product Analyst", True),
        ("product_analyst", "Product Manager", False),
    ],
)
def test_field_word_in_the_title(field: str, title: str, hit: bool) -> None:
    assert field_in_title(FieldChoice.model_validate({"id": field}), title) is hit


def test_other_or_no_field_never_matches_a_title() -> None:
    assert not field_in_title(None, "Backend Engineer")
    assert not field_in_title(FieldChoice(id="other", other="backend"), "Backend Engineer")


def test_boost_fused_reads_the_skills_like_boost() -> None:
    profile = SearchProfile(field=FieldChoice(id="backend"), skills=["Python"])
    assert SearchRequest(profile=profile).query_text("boost_fused") == "Python"
