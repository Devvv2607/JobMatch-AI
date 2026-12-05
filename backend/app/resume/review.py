"""Turning a reviewed parse into profile facts (docs/briefs/phase-5c.md §3).

- Every suggestion must be handled: kept (as is or edited) or removed. Nothing is
  confirmed by omission. The screen's "Confirm all" sends the high-confidence ones; the
  low-confidence ones are confirmed, edited or removed one by one.
- An edited item keeps its original span, and its source becomes `user`.
- An item added by hand has no span.
- The profile takes field, skills, years and level from what was confirmed; a kind of
  fact the user confirmed none of leaves the profile's current value. Preferences
  (workplace, countries) and dealbreakers are never touched.
"""

from datetime import UTC, datetime
from typing import get_args

from app.ingest.skills import canonical_skill
from app.profile.schemas import StoredProfile
from app.resume.schemas import ConfirmRequest, Item, ParseResult
from app.retrieval.rules import Seniority
from app.retrieval.scoring import FieldChoice, SearchProfile

_LEVELS = set(get_args(Seniority))
_FIELDS = {"ml_ai", "data", "backend", "full_stack", "product_analyst"}


class ReviewError(ValueError):
    """The confirmation can't be applied; the message says why, in plain words."""


def _number(value: str, what: str) -> float:
    try:
        n = float(value)
    except ValueError as exc:
        raise ReviewError(f"{what} must be a number of years.") from exc
    if not 0 <= n <= 60:
        raise ReviewError(f"{what} must be between 0 and 60 years.")
    return n


def _validate(item: Item) -> Item:
    value = " ".join(item.value.split())
    if item.field == "level" and value not in _LEVELS:
        raise ReviewError("Choose a level from the list.")
    if item.field == "field" and value not in _FIELDS and not value.startswith("other"):
        raise ReviewError("Choose a field from the list.")
    if item.field in ("years", "internship_years"):
        value = f"{_number(value, 'Experience'):g}"
    if item.field == "skill" and len(value) > 64:
        raise ReviewError("A skill can be at most 64 characters.")
    return item.model_copy(update={"value": value})


def apply_confirmation(
    result: ParseResult, body: ConfirmRequest, current: StoredProfile | None
) -> tuple[list[Item], StoredProfile]:
    by_id = {i.id: i for i in result.items}
    listed = [c.id for c in body.items if c.id is not None]
    unknown = (set(listed) | set(body.removed)) - set(by_id)
    if unknown:
        raise ReviewError("Some fields don't belong to this resume. Reload the page.")
    if set(listed) & set(body.removed):
        raise ReviewError("A field can't be both kept and removed.")
    missing = set(by_id) - set(listed) - set(body.removed)
    if missing:
        raise ReviewError(
            f"{len(missing)} field(s) still need checking: confirm, edit or remove each one."
        )
    kept: list[Item] = []
    added = 0
    for choice in body.items:
        if choice.id is None:
            added += 1
            item = Item(
                id=f"u{added}",
                field=choice.field,
                value=choice.value,
                source="user",
                confidence="high",
            )
        else:
            original = by_id[choice.id]
            if choice.field != original.field:
                raise ReviewError("A field's kind can't change; remove it and add a new one.")
            edited = " ".join(choice.value.split()) != original.value
            item = original.model_copy(
                update={
                    "value": choice.value,
                    "source": "user" if edited else original.source,
                    "confidence": "high",
                    "note": None,
                }
            )
        kept.append(_validate(item))
    return kept, _profile(kept, body.include_internships, current)


def _profile(
    kept: list[Item], include_internships: bool, current: StoredProfile | None
) -> StoredProfile:
    base = current or StoredProfile(profile=SearchProfile(), updated_at=datetime.now(UTC))
    profile = base.profile.model_copy(deep=True)

    skills: list[str] = []
    seen: set[str] = set()
    for item in kept:
        if item.field == "skill":
            name = canonical_skill(item.value) or item.value
            if name.lower() not in seen:
                seen.add(name.lower())
                skills.append(name)
    if skills:
        profile.skills = skills[:100]

    years = next((float(i.value) for i in kept if i.field == "years"), None)
    interns = next((float(i.value) for i in kept if i.field == "internship_years"), None)
    if years is not None or (interns is not None and include_internships):
        total = (years or 0.0) + (interns or 0.0 if include_internships else 0.0)
        profile.years_experience = round(min(total, 60.0), 1)

    level = next((i.value for i in kept if i.field == "level"), None)
    if level is not None and level not in profile.preferences.seniority:
        # Added to the levels the user picked, never replacing them (preferences stay).
        profile.preferences.seniority = [*profile.preferences.seniority, level]  # type: ignore[list-item]

    field = next((i.value for i in kept if i.field == "field"), None)
    if field is not None:
        if field.startswith("other"):
            text = field.partition(":")[2].strip()
            if not text:
                raise ReviewError("Describe the field when choosing Other.")
            profile.field = FieldChoice(id="other", other=text)
        else:
            profile.field = FieldChoice(id=field)
    return StoredProfile(profile=profile, rules=base.rules, updated_at=datetime.now(UTC))
