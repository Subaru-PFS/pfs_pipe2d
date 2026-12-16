"""Reduce the number of fibers processed by a pipeline test

Most of the cost of the science reduction after extraction (merging, flux
calibration, coaddition, export) scales with the number of fibers. To keep the
integration test fast, we write modified copies of the pfsConfig files of the
science visits, in which fibers we don't want are labelled
``TargetType.SCIENCE_MASKED``. ``reduceExposure`` still extracts these fibers
(so they are modeled when extracting their neighbours) but drops them from the
``pfsArm``, so nothing downstream sees them.

Two kinds of fibers are masked in the modified pfsConfigs:

- fibers that have no fiberProfile, because the test builds fiberProfiles from
  only some of the fiber groups (these can't be extracted anyway); and
- a fraction of the ``SCIENCE`` fibers, chosen deterministically from the
  ``catId,objId`` so that the same targets are kept in every visit.

``SKY`` and ``FLUXSTD`` fibers are never masked unless they have no profile,
and we fail if fewer than a minimum number of them remain.

The selection is configured in the ``fibers`` section of the manifest::

    fibers:
      steps: [observing, science]  # steps whose visits are modified
      scienceFraction: 0.25        # fraction of SCIENCE fibers kept
      minSky: 20                   # minimum number of SKY fibers kept
      minFluxStd: 10               # minimum number of FLUXSTD fibers kept
"""

import argparse
import hashlib
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import numpy as np

from .manifest import Manifest, parseCamera

__all__ = (
    "FiberSelection",
    "TrimSummary",
    "keepTarget",
    "profiledFibers",
    "trimPfsConfig",
    "trimPfsConfigs",
    "main",
)

DEFAULT_STEPS = ("observing", "science")
"""Default steps whose visits have their pfsConfig modified"""


@dataclass
class FiberSelection:
    """Configuration for the selection of fibers

    Parameters
    ----------
    steps : `list` of `str`
        Steps whose visits have their pfsConfig modified.
    scienceFraction : `float`
        Fraction of ``SCIENCE`` fibers to keep.
    minSky : `int`
        Minimum number of ``SKY`` fibers to keep (per pfsConfig).
    minFluxStd : `int`
        Minimum number of ``FLUXSTD`` fibers to keep (per pfsConfig).
    """

    steps: list[str] = field(default_factory=lambda: list(DEFAULT_STEPS))
    scienceFraction: float = 1.0
    minSky: int = 0
    minFluxStd: int = 0

    @classmethod
    def fromManifest(cls, manifest: Manifest, scienceFraction: float | None = None) -> "FiberSelection":
        """Construct from the ``fibers`` section of a manifest

        Parameters
        ----------
        manifest : `Manifest`
            Manifest of the test data.
        scienceFraction : `float`, optional
            Override for the fraction of ``SCIENCE`` fibers to keep.

        Returns
        -------
        selection : `FiberSelection`
            Selection configuration.

        Raises
        ------
        ValueError
            If the configuration is not valid.
        """
        data = manifest.data.get("fibers") or {}
        if not isinstance(data, dict):
            raise ValueError(f"fibers must be a mapping; got {data!r}")
        unknown = set(data) - {"steps", "scienceFraction", "minSky", "minFluxStd"}
        if unknown:
            raise ValueError(f"Unknown keys in fibers: {sorted(unknown)}")
        steps = data.get("steps", list(DEFAULT_STEPS))
        if not isinstance(steps, list) or not all(isinstance(ss, str) for ss in steps):
            raise ValueError(f"fibers.steps must be a list of step names; got {steps!r}")
        if scienceFraction is None:
            scienceFraction = data.get("scienceFraction", 1.0)
        selection = cls(
            steps=steps,
            scienceFraction=float(scienceFraction),
            minSky=int(data.get("minSky", 0)),
            minFluxStd=int(data.get("minFluxStd", 0)),
        )
        if not 0.0 < selection.scienceFraction <= 1.0:
            raise ValueError(f"scienceFraction must be in (0, 1]; got {selection.scienceFraction}")
        if selection.minSky < 0 or selection.minFluxStd < 0:
            raise ValueError("fibers.minSky and fibers.minFluxStd must not be negative")
        return selection


@dataclass
class TrimSummary:
    """Summary of the modification of a pfsConfig

    Parameters
    ----------
    visit : `int`
        Visit number.
    counts : `dict` [`str`, `tuple` [`int`, `int`]]
        Number of good fibers of each target type on the processed
        spectrographs, before and after modification.
    numUnprofiled : `int`
        Number of fibers masked because they have no fiberProfile.
    numScienceMasked : `int`
        Number of ``SCIENCE`` fibers masked to meet the ``scienceFraction``.
    """

    visit: int
    counts: dict[str, tuple[int, int]]
    numUnprofiled: int
    numScienceMasked: int

    def __str__(self) -> str:
        counts = ", ".join(f"{name} {before}->{after}" for name, (before, after) in self.counts.items())
        return (
            f"visit {self.visit}: masked {self.numUnprofiled} fibers without a profile and "
            f"{self.numScienceMasked} SCIENCE fibers; good fibers {counts}"
        )


def keepTarget(catId: int, objId: int, fraction: float) -> bool:
    """Return whether to keep a target

    The decision is deterministic in ``catId,objId``, so the same targets are
    kept in every visit (as required for coaddition), and is independent of
    the platform and python version.

    Parameters
    ----------
    catId, objId : `int`
        Catalog and object identifiers of the target.
    fraction : `float`
        Fraction of targets to keep.

    Returns
    -------
    keep : `bool`
        Whether to keep the target.
    """
    if fraction >= 1.0:
        return True
    digest = hashlib.sha256(f"{int(catId)}:{int(objId)}".encode()).digest()
    value = int.from_bytes(digest[:8], "big") / 2**64
    return value < fraction


def profiledFibers(manifest: Manifest, spectrographs: Iterable[int]) -> set[int] | None:
    """Return the fibers that will have a fiberProfile

    These are the good, non-engineering fibers in the bright exposures of the
    fiberProfiles groups.

    Parameters
    ----------
    manifest : `Manifest`
        Manifest of the test data.
    spectrographs : iterable of `int`
        Spectrographs to consider.

    Returns
    -------
    fiberId : `set` of `int`, or `None`
        Fibers that will have a profile, or `None` if there is no
        fiberProfiles step.
    """
    from pfs.datamodel import FiberStatus, PfsConfig, TargetType

    if "fiberProfiles" not in manifest.steps:
        return None
    spectrographs = list(spectrographs)
    fiberId: set[int] = set()
    for group in manifest.profileGroups("fiberProfiles"):
        for visit in group["bright"]:
            pfsConfig = PfsConfig.readFits(_pfsConfigFile(manifest, visit))
            select = pfsConfig.getSelection(fiberStatus=FiberStatus.GOOD, spectrograph=spectrographs)
            select &= pfsConfig.targetType != TargetType.ENGINEERING
            fiberId.update(int(ff) for ff in pfsConfig.fiberId[select])
    return fiberId


def _pfsConfigFile(manifest: Manifest, visit: int) -> str:
    """Return the pfsConfig file for a visit"""
    paths = manifest.pfsConfigFiles(visit)
    if len(paths) != 1:
        raise RuntimeError(f"Expected one pfsConfig file for visit {visit}; found {paths}")
    return paths[0]


def trimPfsConfig(
    pfsConfig: Any,
    selection: FiberSelection,
    spectrographs: Iterable[int],
    profiled: set[int] | None,
) -> tuple[Any, TrimSummary]:
    """Mask unwanted fibers in a pfsConfig

    Parameters
    ----------
    pfsConfig : `pfs.datamodel.PfsConfig`
        Fiber configuration to modify.
    selection : `FiberSelection`
        Selection configuration.
    spectrographs : iterable of `int`
        Spectrographs being processed. Fibers on other spectrographs are not
        modified.
    profiled : `set` of `int`, or `None`
        Fibers that have a fiberProfile; `None` means all of them.

    Returns
    -------
    pfsConfig : `pfs.datamodel.PfsConfig`
        Modified copy of the fiber configuration.
    summary : `TrimSummary`
        Summary of the modification.

    Raises
    ------
    RuntimeError
        If too few ``SKY`` or ``FLUXSTD`` fibers would remain.
    """
    from pfs.datamodel import FiberStatus, TargetType

    targetType = np.array(pfsConfig.targetType, dtype=int)
    onDetector = np.isin(pfsConfig.spectrograph, list(spectrographs))
    good = onDetector & (np.asarray(pfsConfig.fiberStatus) == FiberStatus.GOOD)
    # Fiber types that reduceExposure extracts and passes downstream
    candidate = onDetector & (targetType != TargetType.ENGINEERING)
    candidate &= targetType != TargetType.SCIENCE_MASKED

    unprofiled = np.zeros(len(pfsConfig), dtype=bool)
    if profiled is not None:
        unprofiled = candidate & ~np.isin(pfsConfig.fiberId, list(profiled))

    science = candidate & ~unprofiled & (targetType == TargetType.SCIENCE)
    dropScience = science & np.array(
        [
            not keepTarget(cc, oo, selection.scienceFraction)
            for cc, oo in zip(pfsConfig.catId, pfsConfig.objId)
        ],
        dtype=bool,
    )

    newTargetType = targetType.copy()
    newTargetType[unprofiled | dropScience] = TargetType.SCIENCE_MASKED

    counts = {}
    for tt in (TargetType.SCIENCE, TargetType.SKY, TargetType.FLUXSTD, TargetType.SCIENCE_MASKED):
        before = int(np.sum(good & (targetType == tt)))
        after = int(np.sum(good & (newTargetType == tt)))
        counts[tt.name] = (before, after)
    summary = TrimSummary(
        visit=int(pfsConfig.visit),
        counts=counts,
        numUnprofiled=int(np.sum(unprofiled)),
        numScienceMasked=int(np.sum(dropScience)),
    )

    for tt, minimum in ((TargetType.SKY, selection.minSky), (TargetType.FLUXSTD, selection.minFluxStd)):
        before, after = counts[tt.name]
        if before > 0 and after < minimum:
            raise RuntimeError(
                f"Only {after} good {tt.name} fibers (of {before}) would remain in visit {pfsConfig.visit} "
                f"(minimum {minimum}); use more fiberProfiles groups or lower the minimum"
            )

    return pfsConfig.copy(targetType=newTargetType), summary


def trimPfsConfigs(
    manifest: Manifest, outputDir: str, scienceFraction: float | None = None
) -> list[TrimSummary]:
    """Write pfsConfig files for a test, masking unwanted fibers

    The pfsConfig files of the visits of the steps listed in the manifest's
    ``fibers.steps`` are modified (see `trimPfsConfig`); those of all other
    visits are linked.

    Parameters
    ----------
    manifest : `Manifest`
        Manifest of the test data.
    outputDir : `str`
        Directory in which to write the pfsConfig files. It is created if
        necessary; pfsConfig files already in it are replaced.
    scienceFraction : `float`, optional
        Override for the manifest's ``fibers.scienceFraction``.

    Returns
    -------
    summaries : `list` of `TrimSummary`
        Summary of the modification of each modified pfsConfig.
    """
    from pfs.datamodel import PfsConfig

    selection = FiberSelection.fromManifest(manifest, scienceFraction)
    for step in selection.steps:
        if step not in manifest.steps:
            raise ValueError(f"fibers.steps includes {step}, which isn't in the manifest")
    spectrographs = sorted(set(parseCamera(camera)[1] for camera in manifest.cameras))
    profiled = profiledFibers(manifest, spectrographs)
    modify = set(visit for step in selection.steps for visit in manifest.visits(step))

    os.makedirs(outputDir, exist_ok=True)
    summaries = []
    for visit in manifest.allVisits():
        source = _pfsConfigFile(manifest, visit)
        target = os.path.join(outputDir, os.path.basename(source))
        if os.path.lexists(target):
            os.unlink(target)
        if visit not in modify:
            os.symlink(os.path.abspath(source), target)
            continue
        pfsConfig, summary = trimPfsConfig(PfsConfig.readFits(source), selection, spectrographs, profiled)
        pfsConfig.writeFits(target)
        summaries.append(summary)
    return summaries


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line interface: ``pfsTrimFibers.py``"""
    parser = argparse.ArgumentParser(
        description="Write pfsConfig files for a pipeline test, masking fibers that aren't wanted"
    )
    parser.add_argument("manifest", help="Manifest of the test data")
    parser.add_argument("outputDir", help="Directory for the pfsConfig files")
    parser.add_argument(
        "--fraction",
        type=float,
        default=None,
        help="Fraction of SCIENCE fibers to keep (default from the manifest's fibers.scienceFraction, or 1)",
    )
    args = parser.parse_args(argv)
    try:
        manifest = Manifest.read(args.manifest)
        summaries = trimPfsConfigs(manifest, args.outputDir, args.fraction)
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for summary in summaries:
        print(summary)
    return 0
