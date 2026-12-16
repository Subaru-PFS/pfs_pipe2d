#!/usr/bin/env python
"""Query a PFS test-data manifest; see ``pfsManifest.py --help``"""

import sys

from pfs.pipe2d.manifest import main

if __name__ == "__main__":
    sys.exit(main())
