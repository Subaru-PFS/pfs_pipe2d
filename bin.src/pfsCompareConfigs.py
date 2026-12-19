#!/usr/bin/env python
"""Check that tasks in a butler run used a pipeline's configs; see ``pfsCompareConfigs.py --help``"""

import sys

from pfs.pipe2d.compareConfigs import main

if __name__ == "__main__":
    sys.exit(main())
