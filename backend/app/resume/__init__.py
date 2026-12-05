"""Resume parsing (Phase 5c-2): docs/briefs/phase-5c.md.

upload (files.py checks) -> encrypted file (storage.py) -> arq job (jobs.py):
text with offsets and hidden-text scan (extract.py) -> rules (rules.py) -> redaction
(redact.py) -> LLM, if the user allows (llm.py) -> span checks (spans.py) -> review
-> confirm (store.py) -> profile.

Light on purpose: the worker imports this package at startup, the parsing code only when
a job runs.
"""

# arq's own limit for a parse job, above the longest per-consent limit (the job enforces
# its own: Groq 60 s, this server 180 s).
ARQ_TIMEOUT_SECONDS = 240
