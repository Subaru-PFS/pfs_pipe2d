"""Tests for pfs.pipe2d.fibers"""

import dataclasses
import textwrap

import numpy as np
import pytest

from pfs.datamodel import FiberStatus, TargetType
from pfs.pipe2d.fibers import FiberSelection, keepTarget, trimPfsConfig
from pfs.pipe2d.manifest import Manifest


@dataclasses.dataclass
class FakePfsConfig:
    """Just enough of a PfsConfig for trimPfsConfig"""

    visit: int
    fiberId: np.ndarray
    spectrograph: np.ndarray
    targetType: np.ndarray
    fiberStatus: np.ndarray
    catId: np.ndarray
    objId: np.ndarray

    def __len__(self):
        return len(self.fiberId)

    def copy(self, **kwargs):
        return dataclasses.replace(self, **kwargs)


def makePfsConfig(numPerSpectrograph=100, visit=123):
    """Make a fake pfsConfig for two spectrographs

    In each spectrograph, the first 2 fibers are ENGINEERING, then fibers
    cycle through SCIENCE, SCIENCE, SKY, FLUXSTD; every 10th fiber is broken.
    """
    numFibers = 2 * numPerSpectrograph
    fiberId = np.arange(1, numFibers + 1, dtype=int)
    spectrograph = np.repeat([1, 2], numPerSpectrograph)
    cycle = [TargetType.SCIENCE, TargetType.SCIENCE, TargetType.SKY, TargetType.FLUXSTD]
    targetType = np.array([int(cycle[ii % len(cycle)]) for ii in range(numFibers)], dtype=int)
    targetType[[0, 1, numPerSpectrograph, numPerSpectrograph + 1]] = TargetType.ENGINEERING
    fiberStatus = np.full(numFibers, int(FiberStatus.GOOD), dtype=int)
    fiberStatus[::10] = FiberStatus.BROKENFIBER
    return FakePfsConfig(
        visit=visit,
        fiberId=fiberId,
        spectrograph=spectrograph,
        targetType=targetType,
        fiberStatus=fiberStatus,
        catId=np.full(numFibers, 1, dtype=int),
        objId=1000 + fiberId,
    )


def testKeepTarget():
    """keepTarget is deterministic and keeps about the right fraction"""
    kept = [keepTarget(1, objId, 0.25) for objId in range(10000)]
    assert kept == [keepTarget(1, objId, 0.25) for objId in range(10000)]
    assert 0.22 < np.mean(kept) < 0.28
    assert all(keepTarget(1, objId, 1.0) for objId in range(100))
    # Nested: everything kept at 0.25 is kept at 0.5
    assert all(keepTarget(1, objId, 0.5) for objId in range(10000) if keepTarget(1, objId, 0.25))


def testTrimScience():
    """A fraction of SCIENCE fibers is masked; others are untouched"""
    pfsConfig = makePfsConfig()
    selection = FiberSelection(scienceFraction=0.25)
    trimmed, summary = trimPfsConfig(pfsConfig, selection, [1], None)
    original = pfsConfig.targetType
    changed = trimmed.targetType != original
    assert np.all(original[changed] == TargetType.SCIENCE)
    assert np.all(trimmed.targetType[changed] == TargetType.SCIENCE_MASKED)
    assert np.all(pfsConfig.spectrograph[changed] == 1)  # spectrograph 2 isn't processed
    assert summary.numUnprofiled == 0
    assert summary.numScienceMasked == np.sum(changed)
    before, after = summary.counts["SCIENCE"]
    assert 0 < after < before
    assert summary.counts["SKY"][0] == summary.counts["SKY"][1]
    assert summary.counts["FLUXSTD"][0] == summary.counts["FLUXSTD"][1]
    # The same targets are kept in another visit of the same design
    again, _ = trimPfsConfig(makePfsConfig(visit=124), selection, [1], None)
    np.testing.assert_array_equal(again.targetType, trimmed.targetType)


def testTrimUnprofiled():
    """Fibers without a profile are masked, whatever their type"""
    pfsConfig = makePfsConfig()
    profiled = set(range(1, 51)) | set(range(101, 201))
    selection = FiberSelection(scienceFraction=1.0)
    trimmed, summary = trimPfsConfig(pfsConfig, selection, [1], profiled)
    masked = trimmed.targetType == TargetType.SCIENCE_MASKED
    np.testing.assert_array_equal(pfsConfig.fiberId[masked], np.arange(51, 101))
    assert summary.numUnprofiled == 50
    assert summary.numScienceMasked == 0
    # ENGINEERING fibers are never masked
    assert np.all(
        trimmed.targetType[pfsConfig.targetType == TargetType.ENGINEERING] == TargetType.ENGINEERING
    )


def testTrimMinimum():
    """Too few SKY or FLUXSTD fibers is an error"""
    pfsConfig = makePfsConfig()
    profiled = set(range(1, 21))  # 4 or 5 good SKY and FLUXSTD
    trimPfsConfig(pfsConfig, FiberSelection(minSky=4, minFluxStd=4), [1], profiled)
    with pytest.raises(RuntimeError, match="SKY"):
        trimPfsConfig(pfsConfig, FiberSelection(minSky=10), [1], profiled)
    with pytest.raises(RuntimeError, match="FLUXSTD"):
        trimPfsConfig(pfsConfig, FiberSelection(minFluxStd=10), [1], profiled)
    # No minimum applies to a pfsConfig without that target type (e.g., a quartz)
    quartz = makePfsConfig()
    quartz.targetType[quartz.targetType != TargetType.ENGINEERING] = TargetType.HOME
    trimPfsConfig(quartz, FiberSelection(minSky=10, minFluxStd=10), [1], profiled)


MANIFEST = """
name: test
instrument: lsst.obs.pfs.PrimeFocusSpectrograph
instrumentName: PFS
validity:
  begin: "2026-10-15T00:00:00"
  end: "2026-12-01T00:00:00"
cameras: [b1, r1]
raw:
  sps: raw/sps
  pfsConfig: raw/pfsConfig
steps:
  observing:
    visits: [10]
  science:
    visits: [20, 21]
"""


@pytest.mark.parametrize(
    "fibers, override, expected",
    [
        ("", None, FiberSelection()),
        (
            "fibers:\n  scienceFraction: 0.25\n  minSky: 20\n  minFluxStd: 10\n",
            None,
            FiberSelection(scienceFraction=0.25, minSky=20, minFluxStd=10),
        ),
        ("fibers:\n  scienceFraction: 0.25\n  steps: [science]\n", 0.5, FiberSelection(["science"], 0.5)),
    ],
)
def testSelectionFromManifest(tmp_path, fibers, override, expected):
    """The fiber selection is read from the manifest"""
    path = tmp_path / "manifest.yaml"
    path.write_text(MANIFEST + fibers)
    assert FiberSelection.fromManifest(Manifest.read(str(path)), override) == expected


@pytest.mark.parametrize(
    "fibers",
    [
        "fibers:\n  scienceFraction: 0\n",
        "fibers:\n  scienceFraction: 1.5\n",
        "fibers:\n  minSky: -1\n",
        "fibers:\n  steps: science\n",
        "fibers:\n  unknown: 1\n",
        "fibers: [1]\n",
    ],
)
def testSelectionBad(tmp_path, fibers):
    """Bad fiber selections are rejected"""
    path = tmp_path / "manifest.yaml"
    path.write_text(MANIFEST + textwrap.dedent(fibers))
    with pytest.raises(ValueError):
        FiberSelection.fromManifest(Manifest.read(str(path)))
