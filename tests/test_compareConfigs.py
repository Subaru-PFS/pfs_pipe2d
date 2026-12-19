"""Tests for pfs.pipe2d.compareConfigs"""

import pytest
from lsst.pex.config import ChoiceField, Config, ConfigField, Field

from pfs.pipe2d.compareConfigs import compareConfig, parseIgnore


class SubConfig(Config):
    maskCR = Field(dtype=bool, default=False, doc="Mask CRs?")
    threshold = Field(dtype=float, default=5.0, doc="Threshold")


class TopConfig(Config):
    grouping = ChoiceField(
        dtype=str, default="auto", allowed=dict(auto="auto", separate="separate"), doc="Grouping"
    )
    h4 = ConfigField(dtype=SubConfig, doc="H4 config")
    doThing = Field(dtype=bool, default=True, doc="Do the thing?")


def testCompareConfigSame():
    assert compareConfig(TopConfig(), TopConfig()) == []


def testCompareConfigDifferent():
    expected = TopConfig()
    actual = TopConfig()
    actual.h4.maskCR = True
    actual.doThing = False
    differences = compareConfig(expected, actual)
    assert len(differences) == 2
    assert any("maskCR" in diff for diff in differences)
    assert any("doThing" in diff for diff in differences)


def testCompareConfigIgnore():
    expected = TopConfig()
    actual = TopConfig()
    actual.grouping = "separate"
    actual.h4.threshold = 3.0
    assert len(compareConfig(expected, actual)) == 2
    assert compareConfig(expected, actual, ignore=["grouping", "h4.threshold"]) == []
    differences = compareConfig(expected, actual, ignore=["grouping"])
    assert len(differences) == 1 and "threshold" in differences[0]
    # The expected config isn't modified
    assert expected.grouping == "auto"
    assert expected.h4.threshold == 5.0


def testParseIgnore():
    assert parseIgnore([]) == {}
    assert parseIgnore(["cosmicray:grouping", "isr:h4.maskCR", "isr:doCrosstalk"]) == {
        "cosmicray": ["grouping"],
        "isr": ["h4.maskCR", "doCrosstalk"],
    }
    for bad in ("grouping", ":grouping", "cosmicray:"):
        with pytest.raises(ValueError):
            parseIgnore([bad])
