"""Where a job can legally be done from. Rules only; no LLM.

Order:
1. On-site and hybrid jobs: structured ATS countries (Lever `country`, Ashby addresses).
2. Location fields (the ATS location strings, Remotive's candidate_required_location):
   worldwide phrases, regions, countries, cities, US states.
3. Remote jobs with a structured country but no usable location text: that country.
4. Description rules that name a country ("must be based in India").
5. Places named in the title ("(EMEA)"): a title can restrict, never widen.
6. The worldwide description rule ("work from anywhere"), unless a location names a
   place we cannot read.
7. Otherwise unknown.

The result is stored per job (scope, countries, source). Eligibility for a candidate is
computed from it: worldwide -> eligible; listed -> eligible only if the candidate's
country is listed; unknown -> unknown.
"""

import re
from dataclasses import dataclass
from functools import cache
from typing import Literal

from app.ingest.countries import gazetteer
from app.ingest.types import RawPosting

Scope = Literal["worldwide", "listed", "unknown"]
Eligibility = Literal["eligible", "ineligible", "unknown"]


@dataclass(frozen=True)
class WorkLocation:
    scope: Scope
    countries: tuple[str, ...]
    source: str  # which field or rule decided

    def eligibility_for(self, country: str) -> Eligibility:
        if self.scope == "worldwide":
            return "eligible"
        if self.scope == "listed":
            return "eligible" if country.upper() in self.countries else "ineligible"
        return "unknown"


UNKNOWN = WorkLocation("unknown", (), "none")

# What `RawPosting.location_restriction` holds for each source, for the source label.
_RESTRICTION_FIELD = {
    "greenhouse": "greenhouse.offices",
    "remotive": "remotive.candidate_required_location",
}

_SPLIT = re.compile(r"\s*(?:[|;/,()\[\]&]|\s-\s|\s–\s|\s—\s|\bor\b|\band\b|\+(?!\d))\s*", re.I)
_NOISE = re.compile(
    r"^(?:remote|remotely|hybrid|on-?site|in-?office|office|fully remote|remote-first|"
    r"flexible|multiple locations|various|distributed|based|hq|headquarters|only|"
    r"timezones?|time zones?|preferred|friendly|first|n/?a|"
    # Placeholders seen in the live pool: they name no place.
    r"location|no location|in-?person)$",
    re.I,
)
_REMOTE_PREFIX = re.compile(r"^(?:remote|hybrid|on-?site)\s*[:\-–]?\s*", re.I)
# "California Remote", "Singapore Office", "Berlin only": a place followed by a qualifier.
_QUALIFIER_SUFFIX = re.compile(
    r"\s+(?:only|timezones?|time zones?|based|preferred|remote|office|hq)$", re.I
)
# "IN-Bengaluru", "CA-Toronto", "MX- Mexico City": a country code glued to a place.
_CODE_PREFIX = re.compile(r"^([a-z]{2})-\s*(.+)$")


# Separators between places listed in one string ("London, UK; Berlin | Remote").
_GROUP = re.compile(r"\s*[|;/]\s*")
# "Anywhere" means worldwide only on its own: "Anywhere in, Ohio, United States" is the US.
_ANYWHERE = frozenset({"anywhere", "remote anywhere", "anywhere in"})
_AND = "_and_"  # protects " and " inside country names from _SPLIT
_WORLD = frozenset({"world", "the world"})
_TITLE_SKIP = frozenset({"america"})
# Words that are not places, so they never count as an unrecognised place either.
_FILLER = re.compile(
    r"^(?:any|anyplace|async|asynchronous|home|home[- ]based|work from home|wfh|team|"
    r"distributed team|remote team|world ?wide|the world|"
    r"(?:est|edt|pst|pdt|cst|cdt|mst|cet|cest|gmt|utc|bst)(?:\s*[+-]\s*\d{1,2}(?::\d{2})?)?)$",
    re.I,
)
# "Anywhere in North America" is North America.
_ANYWHERE_IN = re.compile(r"^anywhere in (?:the )?", re.I)


@dataclass(frozen=True)
class _Scan:
    worldwide: bool
    places: tuple[tuple[str, frozenset[str]], ...]  # (kind, codes)
    unrecognised: bool  # some token was neither a known place nor noise


@cache
def _and_countries() -> tuple[str, ...]:
    return tuple(a for a in gazetteer().countries if " and " in a)


def _scan_group(group: str, *, codes: bool) -> _Scan:
    g = gazetteer()
    places: list[tuple[str, frozenset[str]]] = []
    worldwide = anywhere = unrecognised = False
    for part in _SPLIT.split(group):
        if not part or not part.strip():
            continue
        token = _REMOTE_PREFIX.sub("", part.strip()).strip(" .")
        token = _QUALIFIER_SUFFIX.sub("", token).replace(f" {_AND} ", " and ")
        token = _ANYWHERE_IN.sub("", token) if token not in _ANYWHERE else token
        known = token in g.cities or token in g.countries or token in g.regions
        if (
            not known
            and (glued := _CODE_PREFIX.match(token))
            and glued.group(1).upper() in g.text_codes
        ):
            token = glued.group(2).strip()
        if not token or _NOISE.match(token):
            continue
        if not codes and token in _TITLE_SKIP:
            continue  # titles: "Account Executive, America" names no country
        if token in _ANYWHERE:
            anywhere = True
        elif token in g.worldwide or token in _WORLD:  # "Anywhere in the world"
            worldwide = True
        elif token in g.regions:
            places.append(("region", g.regions[token]))
        elif (code := g.countries.get(token)) is not None:
            places.append(("country", frozenset({code})))
        elif (
            codes
            and token.upper() in g.text_codes
            and len(token) == 2
            and token not in g.us_state_abbreviations
        ):
            places.append(("country", frozenset({token.upper()})))
        elif token in g.cities:
            places.append(("city", frozenset({g.cities[token]})))
        elif token in g.us_state_names:
            places.append(("us_state", frozenset({"US"})))
        elif re.search(r"[a-z]{3}", token) and not _FILLER.match(token):
            unrecognised = True
    segments = [s.strip(" .") for s in group.split(",")]
    # "Any, Punjab, Pakistan" is Pakistan, though India has a Punjab too; "San Jose, San
    # José, Costa Rica" is Costa Rica. Only the ATS "place, state, country" form, with the
    # country written as a name: "Gurgaon, HR" (Haryana) and the list "Bengaluru,
    # Singapore" keep their Indian city.
    if len(segments) == 3 and len(segments[2]) > 2 and segments[2] in g.countries:
        country = frozenset({g.countries[segments[2]]})
        places = [p for p in places if p[0] not in ("city", "us_state") or p[1] <= country]
    # "Austin, TX": a state abbreviation as the last comma-separated part.
    if codes and not places and len(segments) >= 2 and segments[-1] in g.us_state_abbreviations:
        places.append(("us_state", frozenset({"US"})))
    if anywhere and not places:
        worldwide = True
    return _Scan(worldwide, tuple(places), unrecognised)


def _scan(text: str, *, codes: bool = True) -> list[_Scan]:
    lowered = " ".join(text.lower().split())
    for name in _and_countries():
        protected = name.replace(" and ", f" {_AND} ")
        lowered = lowered.replace(name, protected).replace(name.replace(" and ", " & "), protected)
    return [_scan_group(group, codes=codes) for group in _GROUP.split(lowered) if group.strip()]


def parse_location(text: str) -> tuple[Scope, frozenset[str], str] | None:
    """Parses one location string. Returns None if nothing in it names a place."""
    g = gazetteer()
    lowered = " ".join(text.lower().split())
    if lowered in g.worldwide:
        return "worldwide", frozenset(), "worldwide"
    scans = _scan(text)
    if any(s.worldwide for s in scans):
        return "worldwide", frozenset(), "worldwide"
    places = [p for s in scans for p in s.places]
    if not places:
        return None
    countries = frozenset(c for _, cs in places for c in cs)
    kinds = {kind for kind, _ in places}
    kind = "region" if "region" in kinds else sorted(kinds)[0]
    return "listed", countries, kind


def names_unrecognised_place(text: str) -> bool:
    """True if the string names something that may be a place the gazetteer lacks."""
    return any(s.unrecognised for s in _scan(text))


def from_title(title: str) -> WorkLocation | None:
    """Places named in a title ("Support Specialist (EMEA) - Remote"). A title can only
    restrict: worldwide words and two-letter codes in titles are ignored ("Analyst - IT")."""
    places = [p for s in _scan(title, codes=False) for p in s.places]
    if not places:
        return None
    kinds = {kind for kind, _ in places}
    kind = "region" if "region" in kinds else sorted(kinds)[0]
    countries = tuple(sorted({c for _, cs in places for c in cs}))
    return WorkLocation("listed", countries, f"title:{kind}")


def from_locations(texts: list[str], field: str) -> WorkLocation | None:
    """Union over a job's location strings. Any worldwide entry makes the job worldwide."""
    found: set[str] = set()
    kinds: list[str] = []
    for text in texts:
        parsed = parse_location(text)
        if parsed is None:
            continue
        scope, countries, kind = parsed
        if scope == "worldwide":
            return WorkLocation("worldwide", (), f"location:{field}:worldwide")
        found |= countries
        kinds.append(kind)
    if not found:
        return None
    kind = "region" if "region" in kinds else kinds[0]
    return WorkLocation("listed", tuple(sorted(found)), f"location:{field}:{kind}")


# Description rules: (name, pattern, scope, countries). First match wins, in order.
_TEXT_RULES: list[tuple[str, re.Pattern[str], Scope, tuple[str, ...]]] = [
    (
        "worldwide",
        re.compile(
            r"\b(?:work from anywhere|anywhere in the world|from any country|"
            r"(?:hire|hiring|open to (?:candidates|applicants|people)) (?:from )?"
            r"(?:anywhere|globally|worldwide|around the world))\b",
            re.I,
        ),
        "worldwide",
        (),
    ),
    (
        "india",
        re.compile(
            r"\b(?:(?:must|should|need to) be (?:based|located|residing) in india|"
            r"(?:candidates|applicants) (?:based )?in india|"
            r"remote(?:ly)?,? (?:from |within |in )?india|"
            r"india[- ]based (?:candidates|applicants|role))\b",
            re.I,
        ),
        "listed",
        ("IN",),
    ),
    (
        "us_only",
        re.compile(
            r"\b(?:(?:must|should|need to) (?:be|reside|live) (?:based |located |residing )?in "
            r"the (?:us|u\.s\.|united states)|"
            r"(?:legally )?authori[sz]ed to work in the (?:us|u\.s\.|united states)|"
            r"(?:us|u\.s\.)[- ]based (?:candidates|applicants) only|"
            r"open (?:only )?to (?:us|u\.s\.|united states) (?:residents|citizens|candidates)|"
            r"remote (?:within|in) the (?:us|u\.s\.|united states))\b",
            re.I,
        ),
        "listed",
        ("US",),
    ),
]


def from_description(text: str) -> WorkLocation | None:
    for name, pattern, scope, countries in _TEXT_RULES:
        if pattern.search(text):
            return WorkLocation(scope, countries, f"description:{name}")
    return None


def work_location(posting: RawPosting, description_text: str) -> WorkLocation:
    structured = (
        WorkLocation(
            "listed",
            tuple(sorted(set(posting.structured_countries))),
            posting.structured_country_field or "structured",
        )
        if posting.structured_countries
        else None
    )
    if structured is not None and posting.workplace in ("onsite", "hybrid"):
        return structured

    located = from_locations(list(posting.locations), f"{posting.source}.location")
    if located is None and posting.location_restriction:
        located = from_locations(
            [posting.location_restriction], _RESTRICTION_FIELD.get(posting.source, "restriction")
        )
    if located is not None:
        return located
    if structured is not None:
        return structured
    described = from_description(description_text)
    if described is not None and described.scope == "listed":
        return described  # "must be based in India" outranks a place in the title
    titled = from_title(posting.title)
    if titled is not None:
        return titled
    if described is not None and described.scope == "worldwide":
        # "Work from anywhere" in the description of a job whose location names a place
        # the gazetteer does not know ("Ecuador", a locale-specific translator) is not
        # evidence the job is open worldwide.
        texts = [*posting.locations, posting.location_restriction or ""]
        if any(names_unrecognised_place(t) for t in texts if t):
            return WorkLocation("unknown", (), "description:worldwide_vs_location")
    return described or UNKNOWN
