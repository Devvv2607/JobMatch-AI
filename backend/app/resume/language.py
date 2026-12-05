"""Is this resume in English? (docs/briefs/phase-5c.md §8; thresholds logged in
docs/decisions/log.md).

Resumes are terse: bullets like "Built Spark ETL pipelines; cut cost 30%" have few
stopwords, so a stopword share alone would flag English resumes. Three signals:

1. Letters mostly outside the Latin alphabet (> 30%): not English.
2. More stopwords of another common language than English ones: not English.
3. English stopwords under 5% of words AND no English section heading: not English.

The owner's bar: 0 English synthetic resumes flagged (tests/test_resume_language.py and
the extraction eval check every generated resume).
"""

import re

from app.resume.rules import heading_kind

MIN_ENGLISH_STOPWORD_SHARE = 0.05
MAX_NON_LATIN_SHARE = 0.30


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_EN = _words(
    """
    a an the and or but of to in on at for with from by as is are was were be been being
    this that these those it its i my me we our you your he she they them their his her
    which who whom what when where while how not no all any each more most other some
    such than then too very can will would should could may might must have has had do
    does did into over under about after before during between through up down out off
    again also using used across within per via
    """
)
# Spanish, Portuguese, French, German, Italian, Dutch: frequent words that are not
# English words too.
_OTHER = (
    _words(
        """
    el la los las del y en con por para una uno que es se su sus al como más o pero de
    da do dos das em um uma não com por para os ao à são foi le les des et du une est
    dans pour avec sur au aux ce cette qui pas ne sont été der die das und mit für von
    zu im ist ein eine nicht auf bei sich auch als wir ich il lo gli della delle degli e
    per con non che sono nel nella alla het een van en op met voor niet ook zijn
    """
    )
    - _EN
)


def is_english(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return False
    non_latin = sum(1 for ch in letters if ord(ch) > 0x024F)
    if non_latin / len(letters) > MAX_NON_LATIN_SHARE:
        return False
    words = [w.lower() for w in re.findall(r"[^\W\d_]+", text)]
    if not words:
        return False
    en = sum(1 for w in words if w in _EN)
    other = sum(1 for w in words if w in _OTHER)
    if other > en:
        return False
    if en / len(words) >= MIN_ENGLISH_STOPWORD_SHARE:
        return True
    return any(heading_kind(line) for line in text.splitlines() if line.strip())
