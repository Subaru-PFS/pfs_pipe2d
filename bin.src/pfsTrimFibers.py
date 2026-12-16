#!/usr/bin/env python
"""Write pfsConfigs for a pipeline test, masking unwanted fibers; see ``pfsTrimFibers.py --help``"""

import sys

from pfs.pipe2d.fibers import main

if __name__ == "__main__":
    sys.exit(main())
