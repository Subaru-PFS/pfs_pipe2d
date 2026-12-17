#!/usr/bin/env python
"""Summarize wall-clock profiles; see ``pfsProfileReport.py --help``"""

import sys

from pfs.pipe2d.sampler import main

if __name__ == "__main__":
    sys.exit(main())
