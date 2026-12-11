"""Structured JSON logging. One JSON object per line, always carrying the request id.

Log calls pass structured data through `extra={...}`; message bodies, resume text and
prompt text are never logged.
"""

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes every LogRecord has; anything else was supplied via `extra`.
_STANDARD_ATTRS = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}

# What may never reach a log line, whatever a caller or a library passes (phase 5c §5.3):
# emails, phone numbers and bearer/API tokens. Applied to the rendered JSON line, inside
# string values only, so the line stays valid JSON.
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[\w.~+/=-]{8,}")
_API_KEY = re.compile(r"\b(?:gsk|sk|pk|AIza)[_-]?[A-Za-z0-9_-]{16,}")
_JWT = re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}")
# +91 98765 43210, (555) 010-1234, 555-010-1234: a leading + or at least one separator,
# and 9+ digits. A bare integer (a byte count, an id) is not a phone.
_PHONE = re.compile(r"(?<![\w.:/-])\+?\(?\d[\d ()-]{7,}\d(?![\w.:/-])")
_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


# Names of credential parameters: app_key, app-id, x-api-key, refresh_token, private_key...
_CREDENTIAL_NAMES = (
    r"(?:app[-_]?(?:key|id)|x[-_]?api[-_]?key|api[-_]?key|apikey|key|"
    r"(?:access|refresh|id|auth)?[-_]?token|auth|(?:client[-_]?)?secret|private[-_]?key|"
    r"password|signature|sig)"
)
# Credentials in a URL's query string (Adzuna sends app_id and app_key there; httpx logs
# every request URL at INFO): the value is replaced, the parameter name kept. Separators
# also HTML- or percent-encoded ("&amp;", "%26", "%3F") and ";".
_QUERY_SECRET = re.compile(
    r"(?i)((?:[?&;]|&amp;|%3F|%26)"
    + _CREDENTIAL_NAMES
    # The value, with %XX escapes inside it (a nested encoded URL is cut at its end:
    # erring on the side of redacting more).
    + r"(?:=|%3D))[^&;#\s\"'\\%]+(?:%[0-9A-F]{2}[^&;#\s\"'\\%]*)*"
)
# The same names as dict or JSON keys: {'app_key': 'x'}, "api_key": "x".
_KEY_SECRET = re.compile(r"(?i)(['\"]" + _CREDENTIAL_NAMES + r"['\"]\s*:\s*['\"])[^'\"\\]+")
_SECRET_KEY_NAME = re.compile(r"(?i)^" + _CREDENTIAL_NAMES + r"$")


def _phone(match: re.Match[str]) -> str:
    text = match.group()
    digits = sum(ch.isdigit() for ch in text)
    separated = text.startswith("+") or any(ch in text for ch in " ()-")
    # E.164 numbers have at most 15 digits; an all-digit UUID has 32.
    return "[phone]" if 9 <= digits <= 15 and separated else text


def redact(text: str) -> str:
    """Emails, tokens and phone numbers in `text` replaced by placeholders."""
    text = _QUERY_SECRET.sub(r"\1[redacted]", text)
    text = _KEY_SECRET.sub(r"\1[redacted]", text)
    text = _EMAIL.sub("[email]", text)
    text = _BEARER.sub(r"\1[token]", text)
    text = _API_KEY.sub("[token]", text)
    text = _JWT.sub("[token]", text)
    return _PHONE.sub(_phone, text)


def _redact_strings(line: str) -> str:
    return _STRING.sub(lambda m: redact(m.group()), line)


class RedactingFilter(logging.Filter):
    """Redacts the rendered message of every record it sees, before any formatter (also
    one that is not ours). Defence in depth: JsonFormatter redacts the whole line too."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Filters run outside the handler's error handling: a malformed call ("%s %s"
        # with one argument) must not raise into the caller. The record is left as it is
        # for emit(), which reports the error; the formatter redacts what it renders.
        try:
            message = record.getMessage()
            cleaned = redact(message)
        except Exception:
            return True
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS:
                # An extra named like a credential never shows its value.
                payload[key] = "[redacted]" if _SECRET_KEY_NAME.match(key) else value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return _redact_strings(json.dumps(payload, default=str))


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # uvicorn's own access log is replaced by the request middleware's JSON line.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error", "arq"):
        lib_logger = logging.getLogger(name)
        lib_logger.handlers = []
        lib_logger.propagate = True
    # httpx and httpcore log every request URL at INFO, query string included (an Adzuna
    # URL carries app_id and app_key): only their warnings and errors are kept.
    # (httpx2/httpcore2 come with fastapi[standard]; same request lines.)
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
