"""Board discovery helpers: reading board links, token guesses, the same-company check,
writing companies_discovered.yaml, and the Common Crawl
index query (mocked HTTP). No network."""

import argparse
import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.ingest import discover
from app.ingest.companies import load_companies
from app.ingest.discover import (
    Candidate,
    Verified,
    _domain_root,
    _token_variants,
    boards_in,
    commoncrawl_candidates,
    interleave,
    merge_discovered,
    parse_ats,
    rejected_boards,
    same_company,
)


def test_board_links_are_read_from_html() -> None:
    html = """
      <a href="https://boards.greenhouse.io/acme/jobs/123">Jobs</a>
      <a href="https://job-boards.greenhouse.io/acme">Jobs</a>
      <a href="https://jobs.lever.co/initech?team=eng">Lever</a>
      <a href="https://jobs.ashbyhq.com/Hooli">Ashby</a>
      <a href="https://apply.workable.com/piedpiper/">Workable</a>
      <a href="https://globex.recruitee.com/o/designer">Recruitee</a>
      <a href="https://jobs.smartrecruiters.com/Umbrella1/7434">SR</a>
      <a href="https://boards.greenhouse.io/embed/job_board?for=x">embed</a>
    """
    assert boards_in(html) == [
        ("greenhouse", "acme"),
        ("lever", "initech"),
        ("ashby", "Hooli"),  # Ashby tokens are case-sensitive
        ("smartrecruiters", "umbrella1"),
        ("workable", "piedpiper"),
        ("recruitee", "globex"),
    ]


def test_token_guesses_from_slug_name_and_domain() -> None:
    assert _token_variants("bolna", "Bolna AI", _domain_root("https://bolna.ai")) == [
        "bolna",
        "bolna-ai",
        "bolnaai",
    ]
    assert _domain_root("https://www.careers.acme.io/jobs") == "acme"


def verified(board_name: str | None, text: str = "") -> Verified:
    return Verified("X", "ashby", "x", 3, 1, 0, board_name, text=text)


def test_guessed_board_must_be_the_same_company() -> None:
    apollo = Candidate("Apollo", website="https://www.apollofirst.xyz/")
    # Lever / Ashby name nobody: the company's domain must appear in the postings.
    assert not same_company(verified(None, "apollo.io is the leading sales platform"), apollo)
    ok = verified(None, "apply at apollofirst.xyz/careers")
    assert same_company(ok, apollo) and ok.name_check == "domain_in_postings"
    assert not same_company(verified(None, "anything"), Candidate("Apollo"))  # no website
    # Boards that name their company: names must match.
    assert same_company(verified("Bolna"), Candidate("Bolna AI", website="https://bolna.ai"))
    assert not same_company(verified("Apollo.io"), apollo)


def test_merge_writes_a_loadable_file_and_skips_known_boards(tmp_path: Path) -> None:
    path = tmp_path / "companies_discovered.yaml"
    accepted = [
        (
            Candidate(
                "Bolna AI",
                website="https://bolna.ai",
                yc_batch="Fall 2025",
                industries=["b2b"],
                discovered_via="yc-oss",
            ),
            Verified("Bolna AI", "ashby", "bolna", 5, 5, 0, None, "domain_in_postings"),
        ),
        (  # already in companies.yaml: skipped
            Candidate("Anthropic", discovered_via="yc-oss"),
            Verified("Anthropic", "greenhouse", "anthropic", 9, 1, 1, "Anthropic", "matched"),
        ),
    ]
    assert merge_discovered(accepted, path) == 1
    entry = yaml.safe_load(path.read_text(encoding="utf-8"))["companies"][0]
    assert entry["yc_batch"] == "Fall 2025" and entry["verified"]["india_eligible"] == 5
    loaded = {e.name: e for e in load_companies(discovered_path=path)}
    assert loaded["Bolna AI"].ats == "ashby" and loaded["Bolna AI"].discovered_via == "yc-oss"
    assert merge_discovered(accepted, path) == 0  # idempotent


def cc(ats: str, token: str) -> Candidate:
    return Candidate(name=token, board=(ats, token), discovered_via="commoncrawl")


def test_interleave_shares_the_limit_between_ats() -> None:
    order = [cc("workable", "a"), cc("workable", "b"), cc("workable", "c"), cc("recruitee", "x")]
    assert [c.name for c in interleave(order)] == ["a", "x", "b", "c"]
    assert interleave([]) == []


def test_ats_option_takes_known_names_only() -> None:
    assert parse_ats("Workable, recruitee") == ["workable", "recruitee"]
    for bad in ("workday", "", ","):
        with pytest.raises(argparse.ArgumentTypeError):
            parse_ats(bad)
    with pytest.raises(SystemExit):
        discover.main(["yc", "--ats", "workable"])  # --ats is for commoncrawl only


async def test_commoncrawl_asks_only_the_chosen_ats_and_retries_5xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discover, "CC_DELAY_SECONDS", 0)
    seen: list[dict[str, str]] = []
    failed_once: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        if params["page"] != "0":
            return httpx.Response(400)  # past the last page
        if params["url"] == "recruitee.com" and "recruitee" not in failed_once:
            failed_once.add("recruitee")
            return httpx.Response(504)
        lines = {
            "apply.workable.com/*": [
                "https://apply.workable.com/acme/j/1",
                "https://apply.workable.com/api/x",
            ],
            "recruitee.com": ["https://initech.recruitee.com/o/dev", "https://www.recruitee.com/"],
        }[params["url"]]
        return httpx.Response(200, text="\n".join(json.dumps({"url": u}) for u in lines))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        found = await commoncrawl_candidates(http, 2, ["workable", "recruitee"])

    assert [c.board for c in found] == [("workable", "acme"), ("recruitee", "initech")]
    assert {p["url"] for p in seen} == {"apply.workable.com/*", "recruitee.com"}
    assert all(p.get("matchType") == "domain" for p in seen if p["url"] == "recruitee.com")
    assert all("matchType" not in p for p in seen if p["url"] != "recruitee.com")
    recruitee_page0 = [p for p in seen if p["url"] == "recruitee.com" and p["page"] == "0"]
    assert len(recruitee_page0) == 2  # the 504 was retried


async def test_a_commoncrawl_page_that_keeps_failing_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discover, "CC_DELAY_SECONDS", 0)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(502)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await commoncrawl_candidates(http, 2, ["workable"]) == []
    assert calls == discover.CC_ATTEMPTS  # page 0 failed: no later pages asked


def test_rejected_boards_count_as_known(tmp_path: Path) -> None:
    rejected = tmp_path / "rejected.yaml"
    rejected.write_text(
        "rejected:\n- {ats: workable, token: acme, reason: test, date: 2026-12-03}\n",
        encoding="utf-8",
    )
    assert rejected_boards(rejected) == {("workable", "acme")}
    assert rejected_boards(tmp_path / "missing.yaml") == set()
    _, boards = discover._known_boards(tmp_path / "none.yaml", rejected)
    assert ("workable", "acme") in boards


def test_the_shipped_rejected_file_loads() -> None:
    assert rejected_boards()  # the file exists and every entry has ats and token
