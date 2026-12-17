"""Start the pfs.pipe2d wall-clock sampler, if requested

Python imports ``usercustomize`` at startup, so putting this directory on the
``PYTHONPATH`` starts the sampler in every Python process (including those
that ``pipetask`` spawns for each quantum) when the ``PFS_PIPE2D_PROFILE``
environment variable is set; see `pfs.pipe2d.sampler`.
"""

import os

if os.environ.get("PFS_PIPE2D_PROFILE"):
    try:
        from pfs.pipe2d.sampler import startFromEnvironment

        startFromEnvironment()
    except Exception as exc:  # Never break the program being profiled
        import sys

        print(f"usercustomize: unable to start pfs.pipe2d sampler: {exc}", file=sys.stderr)
