#!/usr/bin/env python
"""Checks on the outputs of the integration test; see ``pfsPipe2dChecks.py --help``"""

import sys

from pfs.pipe2d.checks.cli import main

if __name__ == "__main__":
    sys.exit(main())
