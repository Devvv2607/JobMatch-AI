"""Why a resume can't be read, as a code and the plain message the user sees
(docs/briefs/phase-5c.md §8). Messages never include document text."""

from app.core.errors import AppError

MESSAGES: dict[str, str] = {
    "wrong_type": "We couldn't open this file. Export it again as PDF or Word (.docx).",
    "corrupt": "We couldn't open this file. Export it again as PDF or Word (.docx).",
    "macros": "We couldn't open this file. Export it again as PDF or Word (.docx).",
    "too_big": "This file is over 5 MB. Export a smaller PDF or Word file.",
    "too_many_pages": "This resume has {pages} pages; we read up to {limit}.",
    "too_long": "This resume has more text than we read (60,000 characters).",
    "zip_limits": "We couldn't open this file. Export it again as PDF or Word (.docx).",
    "encrypted": "This PDF is password-protected. Remove the password and upload it again.",
    "scanned": (
        "This PDF looks like a scan, so we can't read its text. Upload a PDF exported from "
        "your editor, or a Word file. You can also fill in your profile by hand."
    ),
    "empty": (
        "We couldn't find text in this file. Upload a PDF or Word file with selectable "
        "text, or fill in your profile by hand."
    ),
    "not_english": "Only English resumes can be read for now.",
    "timeout": "Reading your resume took too long.",
    "worker_restart": "Something interrupted the parse.",
    "name_not_found": (
        "We couldn't find your name to hide it. Continue, or parse on this server only?"
    ),
    "internal": "Something went wrong reading your resume. Try again.",
}


def message(code: str, **values: object) -> str:
    text = MESSAGES.get(code, MESSAGES["internal"])
    try:
        return text.format(**values)
    except (KeyError, IndexError):
        # A message whose numbers weren't given (a stored reason code, re-shown later).
        return (
            "This resume is longer than we read (up to 10 pages)."
            if code == "too_many_pages"
            else text
        )


class ResumeRejected(AppError):
    """A file refused before or while reading it. `reason` is a code from MESSAGES."""

    status_code = 422
    code = "resume_rejected"

    def __init__(self, reason: str, **values: object) -> None:
        self.reason = reason
        self.values = values
        self.details = [{"reason": reason}]
        super().__init__(message(reason, **values))
