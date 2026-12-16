"""Checks on the outputs of the PFS 2D DRP integration test

The checks are organised in tiers (see `core.TIERS`): completeness, sanity,
calibration quality, drp_qa verdicts, performance and regression. Run them
with ``pfsPipe2dChecks.py run``; see `cli`.
"""

from .core import *  # noqa: F401,F403
from . import calibQuality, completeness, drpQa, performance, regression, sanity  # noqa: F401,E402
