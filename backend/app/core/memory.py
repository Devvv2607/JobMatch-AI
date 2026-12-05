"""Peak memory of this process, for the logs (ingest stages, resume parse jobs)."""

import sys


def peak_rss_mib() -> int | None:
    """This process's peak resident memory so far, in MiB; None where the platform has
    no `resource` module (Windows hosts: the app itself runs on Linux)."""
    if sys.platform == "win32":
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024))
