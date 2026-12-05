"""The JSON log line never carries an email, a phone number or a token, whatever a
caller or a library passes, and stays valid JSON (phase 5c §5.3)."""

import json
import logging

import pytest

from app.core.logging import JsonFormatter, redact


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
