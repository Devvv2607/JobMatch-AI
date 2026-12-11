"""The JSON log line never carries an email, a phone number or a token, whatever a
caller or a library passes, and stays valid JSON (phase 5c §5.3)."""

import json
import logging
from collections.abc import Iterator

import httpx
import pytest

from app.core.logging import JsonFormatter, configure_logging, redact


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("write to a.b+c@example.co.in now", "write to [email] now"),
        ("call +91 98765 43210", "call [phone]"),
        ("call (555) 010-1234", "call [phone]"),
        ("Authorization: Bearer abc.def-ghi12345", "Authorization: Bearer [token]"),
        ("key gsk_ABCDEFGHIJKLMNOPQRSTUV", "key [token]"),
        ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "jwt [token]"),
    ],
)
def test_personal_values_are_replaced(text: str, expected: str) -> None:
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-04",
        "run 82644463 bytes 117755747",
        "2026-12-04T07:01:02.123+00:00",
        "975c24bb-aa9d-47b2-98a4-c32f1bbff9bb",
        "took 1790.4 s",
        "00000000-0000-0000-0000-000000000001",
    ],
)
def test_ids_numbers_and_times_are_kept(text: str) -> None:
    assert redact(text) == text


def test_the_line_stays_json_and_numbers_stay_numbers() -> None:
    record = logging.makeLogRecord({"msg": "parse for %s", "args": ("a@example.com",)})
    record.bytes = 117755747
    record.contact = "+1 (555) 010-1234"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == "parse for [email]"
    assert payload["bytes"] == 117755747
    assert payload["contact"] == "[phone]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "GET https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=abc123&app_key=s3cr3t&what=x",
            "GET https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=[redacted]"
            "&app_key=[redacted]&what=x",
        ),
        ("https://x.test/v1/models?key=s3cr3t", "https://x.test/v1/models?key=[redacted]"),
        ("u?API_KEY=a1&page=2&token=t0k", "u?API_KEY=[redacted]&page=2&token=[redacted]"),
        # Not a credential: other parameters, and "key" inside a longer name.
        ("u?country=IN&page=2&monkey=1", "u?country=IN&page=2&monkey=1"),
    ],
)
def test_credentials_in_query_strings_are_replaced(text: str, expected: str) -> None:
    assert redact(text) == expected


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    libs = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    yield
    root.handlers, root.level = saved[0], saved[1]
    for name, level in libs.items():
        logging.getLogger(name).setLevel(level)


def test_httpx_and_httpcore_log_warnings_only(restore_logging: None) -> None:
    configure_logging("DEBUG")
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_a_request_url_with_a_key_never_reaches_the_log(
    restore_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")
    logging.getLogger("httpx").setLevel(logging.INFO)  # as if someone turned it back on
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
    with httpx.Client(transport=transport) as http:
        http.get(
            "https://api.adzuna.com/v1/api/jobs/in/search/1",
            params={"app_id": "SECRETID", "app_key": "SECRET", "what": "python"},
        )
    logging.getLogger("app.test").warning(
        "failed: https://x.test/a?app_key=SECRET", extra={"url": "https://x.test/?key=SECRET"}
    )
    out = capsys.readouterr().out
    assert "HTTP Request: GET https://api.adzuna.com" in out  # the httpx line was written
    assert "app_key=[redacted]" in out
    assert "SECRET" not in out
