"""Request and response shapes for search and match explanations."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.retrieval.rules import DealbreakerRule, require_supported_currencies
from app.retrieval.scoring import Components, Explanation, SearchProfile

# Rules sent with a request: a salary currency must be in today's rate table.
RequestRules = Annotated[list[DealbreakerRule], AfterValidator(require_supported_currencies)]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(
        default=None,
        max_length=300,
        description="What to look for. Optional when the profile has a field or skills.",
    )
    profile: SearchProfile | None = Field(
        default=None,
        description="Omitted: the signed-in user's stored profile (PUT /profile) is used, "
        "with its dealbreakers unless `rules` is given.",
    )
    rules: RequestRules = Field(default_factory=list, max_length=20)
    limit: int = Field(default=10, ge=1, le=30)

    @model_validator(mode="after")
    def _something_to_search(self) -> "SearchRequest":
        if self.query is not None:
            self.query = " ".join(self.query.split()) or None
        if self.profile is not None and self.query is None and not self.has_search_terms():
            raise ValueError("give a query, or a profile with a field or skills")
        return self

    def has_search_terms(self) -> bool:
        return bool(self.query_text())

    def query_text(self, field_mode: str = "skills") -> str:
        """The text both retrievers and the reranker read: the query; else, from the
        profile, by `field_mode` (Settings.search_field_mode):
        - "skills" (default): the skills, else the field's words;
        - "replace": the field's words if there is a field, else the skills;
        - "combine": the field's words, then the skills;
        - "boost", "boost_fused": the skills (the field boosts the score instead), else
          the field's words.
        """
        if self.query:
            return self.query
        if self.profile is None:
            return ""
        field = self.profile.field.search_text() if self.profile.field is not None else ""
        skills = " ".join(self.profile.canonical_skills().values())
        if field_mode == "combine":
            return " ".join(t for t in (field, skills) if t)
        if field_mode in ("skills", "boost", "boost_fused"):
            return skills or field
        return field or skills


# The card shows the description with "Show full description"; past this it is cut, and
# `description_truncated` says so.
DESCRIPTION_CHARS = 6000


class Salary(BaseModel):
    min: float | None
    max: float | None
    currency: str | None
    interval: str | None
    min_usd: int | None = Field(description="Annual, converted with the dated FX table")
    max_usd: int | None


class JobSummary(BaseModel):
    id: uuid.UUID
    title: str
    company: str
    location: str = Field(
        description="The location to show first: for a candidate country (a work_eligibility"
        " rule), a variant open to that country when the job was merged from several"
    )
    locations: list[str] = Field(
        description="Every location of the job and of the duplicates merged into it,"
        ' `location` first ("Openings in Baddi, Sikar, ...")'
    )
    remote_policy: str
    seniority: str
    employment_type: str
    salary: Salary
    skills: list[str]
    source: str
    source_url: str
    posted_at: datetime | None = Field(description="The date the posting gives")
    first_seen_at: datetime = Field(description="When our ingest first saw the posting")
    status: str
    stale_posting: bool = Field(
        default=False,
        description="The posting's own date is over a year old: likely closed. Ranked after "
        "every fresher result.",
    )
    age_note: str | None = Field(
        default=None, description='"posted over a year ago" for a stale posting, else null'
    )
    # Card fields (5c). Additive: every one has a default, so older clients are unaffected.
    description: str = Field(
        default="",
        description="The posting text without company boilerplate, plain text, at most "
        f"{DESCRIPTION_CHARS:,} characters (see `description_truncated`)",
    )
    description_truncated: bool = False
    description_quality: Literal["full", "snippet"] = Field(
        default="full", description="`snippet`: the source gives only a short excerpt"
    )
    eligibility_scope: Literal["worldwide", "listed", "unknown"] = "unknown"
    work_countries: list[str] = Field(
        default_factory=list,
        description="ISO codes the job (or a duplicate merged into it) can be done from",
    )
    poster_type: Literal["employer", "staffing_agency"] = "employer"
    engagement_type: Literal[
        "full_time", "part_time", "contract", "internship", "freelance_gig"
    ] = "full_time"
    source_count: int = Field(
        default=1, ge=1, description="Sources the same posting was seen at, this one included"
    )
    salary_refusal: str | None = Field(
        default=None,
        description="Why salary-looking text in the posting was not read as a salary",
    )


class StageRanks(BaseModel):
    bm25: int | None = Field(description="1-based rank in the BM25 list; null if not in it")
    vector: int | None
    fused: int


class Scores(BaseModel):
    final: float
    rerank_logit: float | None = Field(
        description="null below the reranked head (see `reranked`), or with no rerank"
    )
    rrf: float
    components: Components
    ranks: StageRanks


class SearchResult(BaseModel):
    rank: int
    job: JobSummary
    scores: Scores
    explanation: Explanation


class RuleBreach(BaseModel):
    kind: str
    rule: str
    outcome: Literal["violates", "unknown"]
    reason: str | None = Field(description="For `unknown` under a strict rule: what is missing")


class RuledOut(BaseModel):
    job: JobSummary
    rules: list[RuleBreach] = Field(min_length=1)


class PoolSummary(BaseModel):
    pool: int = Field(description="Current, non-duplicate postings")
    allowed: int = Field(description="Postings left after the dealbreakers")
    ruled_out_by_rule: dict[str, int]
    flagged_by_rule: dict[str, int]
    eligibility: dict[str, int] | None
    updated_at: datetime | None = Field(
        description="When the last successful ingest finished (for 'Updated 3 hours ago')"
    )


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]
    ruled_out: list[RuledOut] = Field(
        description="Postings that matched the query but a dealbreaker excluded, best first"
    )
    pool: PoolSummary
    bm25_version: str | None
    rerank_profile: str = Field(description="`interactive` for POST /search")
    reranked: int = Field(description="How many fused candidates the cross-encoder scored")
    degraded: list[str] = Field(description="Stages that were skipped, e.g. bm25_unavailable")
    timings_ms: dict[str, float]
    cached: bool = False


class ExplanationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    profile: SearchProfile | None = Field(
        default=None,
        description="Omitted: the stored profile, with its dealbreakers unless `rules` is given",
    )
    rules: RequestRules = Field(default_factory=list, max_length=20)


class ExplanationSentence(BaseModel):
    job_id: uuid.UUID
    explanation: Explanation
    sentence: str | None
    status: Literal["ok", "dropped", "unavailable"] = Field(
        description="dropped: the sentence named a skill not in the explanation"
    )
    detail: str | None = None
    quota_remaining: int
