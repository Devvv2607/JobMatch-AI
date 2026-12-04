"""Peak memory of this process, for the logs (ingest stages, resume parse jobs)."""

import resource
import sys


def peak_rss_mib() -> int:
    """This process's peak resident memory so far, in MiB."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024))
