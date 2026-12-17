"""Sanity checks on the science products

These are ported from the Gen2 weekly test (``pfs.pipe2d.weekly.test_weekly``)
and kept cheap: they read the merged and flux-calibrated spectra of the
science visits, the coadds, and the pfsArm of one science visit.

Thresholds are INITIAL VALUES, to be tuned after the first server run; they
can be overridden in the manifest's ``checks.thresholds``.
"""

import dataclasses
from typing import Any, Callable, Iterator

import numpy as np

from .core import Context, Result, Status, Threshold, register
from .spectra import ARM_RANGES, SpectrumStats, maskBits, selectTargets, spectrumStats

__all__ = ()

MERGED_BAD_MASK = ("NO_DATA", "BAD_FLAT", "INTRP")
"""Mask planes excluded when counting good pixels in pfsMerged (as Gen2)"""

TARGET_BAD_MASK = ("NO_DATA",)
"""Mask planes excluded when counting good pixels in pfsCalibrated/pfsCoadd"""

MIN_GOOD_FRACTION = 0.75
"""Minimum fraction of unmasked pixels for a spectrum to be considered good"""

GOOD_SPECTRA_THRESHOLD = Threshold(warn=0.95, fail=0.90, higherIsWorse=False)
"""Fraction of spectra with more than `MIN_GOOD_FRACTION` unmasked pixels

INITIAL VALUE: to be tuned after the first server run.
"""

BAD_PIXEL_THRESHOLD = Threshold(warn=0.0, fail=1.0e-3)
"""Fraction of unmasked pixels with bad (non-finite/non-positive) variance or
non-finite flux. INITIAL VALUE."""

ZERO_SPECTRA_THRESHOLD = Threshold(warn=0.0, fail=0.01)
"""Fraction of spectra whose flux (or sky) is all zero. INITIAL VALUE."""

SKY_RESIDUAL_THRESHOLD = Threshold(warn=0.05, fail=0.2)
"""Median over sky fibers of |median residual flux| / median sky, after sky
subtraction. INITIAL VALUE."""

FLUXSTD_THRESHOLD = Threshold(warn=10, fail=3, higherIsWorse=False)
"""Number of flux standards fitted successfully by fitFluxReference
(``fitFlag == 0`` in ``pfsFluxReference``). fitFluxCal may reject more (by
radial velocity error and reduced chi^2), but doesn't write its flags back.
INITIAL VALUE."""

SKY_TARGET_TYPE = 2
"""`TargetType.SKY`"""


def _visitArms(context: Context, visit: int) -> dict[int, list[str]]:
    """Return the arms of each spectrograph with a science visit

    Cameras may have different visits (e.g., some visits only have the r arm
    and others the m arm, or one spectrograph's exposure is missing), so the
    products merged over cameras cover only the wavelengths of the cameras
    that have the visit, which may differ between spectrographs.

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    visit : `int`
        Science visit.

    Returns
    -------
    arms : `dict` [`int`, `list` of `str`]
        Arms with the visit, indexed by spectrograph (only spectrographs
        with the visit are included).
    """
    arms: dict[int, set[str]] = {}
    for camera in context.visitCameras("science", visit):
        arms.setdefault(int(camera[1:]), set()).add(camera[0])
    return {spectrograph: sorted(arms[spectrograph]) for spectrograph in sorted(arms)}


def _concatenateStats(parts: list[SpectrumStats], indices: list[np.ndarray]) -> SpectrumStats:
    """Concatenate statistics measured for subsets of spectra

    Parameters
    ----------
    parts : `list` of `SpectrumStats`
        Statistics for each subset.
    indices : `list` of `numpy.ndarray`
        Indices of the spectra in each subset.

    Returns
    -------
    stats : `SpectrumStats`
        Statistics, in the order of the indices.
    """
    if len(parts) == 1:
        return parts[0]
    order = np.argsort(np.concatenate(indices))
    return SpectrumStats(
        *(
            np.concatenate([getattr(part, field.name) for part in parts])[order]
            for field in dataclasses.fields(SpectrumStats)
        )
    )


def _pixelResults(context: Context, prefix: str, label: str, stats: Any, checkSky: bool) -> Iterator[Result]:
    """Yield results for pixel statistics of a set of spectra

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    prefix : `str`
        Prefix for result and metric names.
    label : `str`
        Label for messages.
    stats : `SpectrumStats`
        Pixel statistics.
    checkSky : `bool`
        Check that the sky is not all zero?
    """
    numSpectra = len(stats.goodFraction)
    if numSpectra == 0:
        yield Result(Status.FAIL, f"{label}: no spectra", name=prefix)
        return

    goodThreshold = context.threshold("goodSpectra", GOOD_SPECTRA_THRESHOLD)
    numGood = int(np.sum(stats.goodFraction > MIN_GOOD_FRACTION))
    fraction = numGood / numSpectra
    context.addMetric(f"sanity.{prefix}.goodSpectraFraction", fraction)
    context.addMetric(f"sanity.{prefix}.medianGoodPixelFraction", np.median(stats.goodFraction))
    yield Result(
        goodThreshold.status(fraction),
        goodThreshold.describe(
            fraction, f"{label}: {numGood}/{numSpectra} spectra >{MIN_GOOD_FRACTION:.0%} unmasked; fraction"
        ),
        name=f"{prefix}.goodPixels",
    )

    numPixels = max(int(np.sum(stats.numGood)), 1)
    pixelThreshold = context.threshold("badPixels", BAD_PIXEL_THRESHOLD)
    for attribute, what in (("badVariance", "bad variance"), ("badFlux", "non-finite flux")):
        badFraction = float(np.sum(getattr(stats, attribute))) / numPixels
        yield Result(
            pixelThreshold.status(badFraction),
            pixelThreshold.describe(badFraction, f"{label}: unmasked pixels with {what}; fraction"),
            name=f"{prefix}.{attribute}",
        )

    zeroThreshold = context.threshold("zeroSpectra", ZERO_SPECTRA_THRESHOLD)
    checks = [("fluxAllZero", "flux all zero")]
    if checkSky:
        checks.append(("skyAllZero", "sky all zero"))
    for attribute, what in checks:
        zeroFraction = float(np.sum(getattr(stats, attribute))) / numSpectra
        yield Result(
            zeroThreshold.status(zeroFraction),
            zeroThreshold.describe(zeroFraction, f"{label}: spectra with {what}; fraction"),
            name=f"{prefix}.{attribute}",
        )


@register("sanity", "pfsMerged")
def checkMerged(context: Context) -> Iterator[Result]:
    """Check merged spectra of the science visits

    For GOOD fibers on SCIENCE, SKY and FLUXSTD targets: fraction of unmasked
    pixels, variance positive and finite, flux finite, sky and flux not all
    zero, LSF present; and the sky residual in the SKY fibers.
    """
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    for visit in visits:
        refs = context.queryStep("pfsMerged", "science", visit=visit)
        if not refs:
            yield Result(Status.FAIL, f"No pfsMerged for visit {visit}", name=str(visit))
            continue
        merged = context.get(refs[0])
        pfsConfig = context.pfsConfig(visit)
        spectrographArms = _visitArms(context, visit)
        select = selectTargets(pfsConfig, list(spectrographArms))
        fiberId = np.asarray(merged.fiberId)
        badMask = maskBits(merged.flags, MERGED_BAD_MASK)
        # Each spectrograph's fibers are measured over the wavelengths of its arms with the visit
        parts = []
        partIndices = []
        for spectrograph, arms in spectrographArms.items():
            inSpectrograph = select & (np.asarray(pfsConfig.spectrograph) == spectrograph)
            subset = np.flatnonzero(np.isin(fiberId, np.asarray(pfsConfig.fiberId)[inSpectrograph]))
            partIndices.append(subset)
            parts.append(
                spectrumStats(
                    merged.wavelength[subset],
                    merged.flux[subset],
                    merged.mask[subset],
                    merged.variance[subset],
                    merged.sky[subset],
                    badMask,
                    arms,
                )
            )
        indices = np.sort(np.concatenate(partIndices))
        stats = _concatenateStats(parts, partIndices)
        yield from _pixelResults(context, f"pfsMerged.{visit}", f"pfsMerged {visit}", stats, True)

        # LSF
        lsfRefs = context.queryStep("pfsMergedLsf", "science", visit=visit)
        if not lsfRefs:
            yield Result(Status.FAIL, f"No pfsMergedLsf for visit {visit}", name=f"pfsMerged.{visit}.lsf")
        else:
            lsf = context.get(lsfRefs[0])
            missing = [int(ff) for ff in fiberId[indices] if int(ff) not in lsf or lsf[int(ff)] is None]
            status = Status.FAIL if missing else Status.PASS
            message = f"pfsMergedLsf {visit}: {len(missing)}/{len(indices)} fibers missing an LSF"
            yield Result(status, message, name=f"pfsMerged.{visit}.lsf", details=dict(missing=missing[:20]))

        # Sky residuals
        skyFibers = np.asarray(pfsConfig.fiberId)[
            select & (np.asarray(pfsConfig.targetType) == SKY_TARGET_TYPE)
        ]
        skyIndices = np.flatnonzero(np.isin(fiberId, skyFibers))
        yield _skyResidual(context, visit, merged, skyIndices, badMask)


def _skyResidual(context: Context, visit: int, merged: Any, indices: np.ndarray, badMask: int) -> Result:
    """Measure the sky subtraction residuals in the SKY fibers"""
    name = f"pfsMerged.{visit}.skyResidual"
    if len(indices) == 0:
        return Result(Status.WARN, f"pfsMerged {visit}: no SKY fibers", name=name)
    ratios = []
    for index in indices:
        good = ((merged.mask[index] & badMask) == 0) & np.isfinite(merged.flux[index])
        good &= np.isfinite(merged.sky[index])
        if not np.any(good):
            continue
        skyLevel = np.median(merged.sky[index][good])
        if skyLevel <= 0:
            continue
        ratios.append(abs(np.median(merged.flux[index][good])) / skyLevel)
    if not ratios:
        return Result(Status.FAIL, f"pfsMerged {visit}: no SKY fiber with usable sky", name=name)
    value = float(np.median(ratios))
    threshold = context.threshold("skyResidual", SKY_RESIDUAL_THRESHOLD)
    context.addMetric(f"sanity.{name}", value)
    return Result(
        threshold.status(value),
        threshold.describe(value, f"pfsMerged {visit}: median |sky residual|/sky over {len(ratios)} fibers"),
        name=name,
    )


@register("sanity", "pfsArm")
def checkArm(context: Context) -> Iterator[Result]:
    """Check the pfsArm of the first science visit for each camera

    The wavelength must be monotonic increasing for every fiber, and the flux
    must not be all zero.
    """
    if not context.visits("science"):
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    for camera in context.stepCameras("science"):
        visits = context.visits("science", camera)
        if not visits:
            yield Result(Status.SKIP, f"No science visits for {camera}", name=camera)
            continue
        visit = visits[0]
        name = f"{visit}.{camera}"
        refs = context.queryStep(
            "pfsArm", "science", visit=visit, arm=camera[0], spectrograph=int(camera[1:])
        )
        if not refs:
            yield Result(Status.FAIL, f"No pfsArm for {visit} {camera}", name=name)
            continue
        spectra = context.get(refs[0])
        wavelength = np.asarray(spectra.wavelength, dtype=float)
        nonMonotonic = []
        for index, wl in enumerate(wavelength):
            finite = wl[np.isfinite(wl)]
            if len(finite) < 2 or np.any(np.diff(finite) <= 0):
                nonMonotonic.append(int(spectra.fiberId[index]))
        yield Result(
            Status.FAIL if nonMonotonic else Status.PASS,
            f"pfsArm {visit} {camera}: {len(nonMonotonic)}/{len(wavelength)} fibers with non-monotonic "
            "wavelength",
            name=f"{name}.wavelength",
            details=dict(fiberId=nonMonotonic[:20]),
        )
        flux = np.asarray(spectra.flux, dtype=float)
        allZero = ~np.any(np.isfinite(flux) & (flux != 0), axis=1)
        numZero = int(np.sum(allZero))
        threshold = context.threshold("zeroSpectra", ZERO_SPECTRA_THRESHOLD)
        fraction = numZero / max(len(flux), 1)
        yield Result(
            threshold.status(fraction),
            threshold.describe(fraction, f"pfsArm {visit} {camera}: fibers with flux all zero/NaN; fraction"),
            name=f"{name}.flux",
        )


def _observedArms(target: Any, default: list[str]) -> list[str]:
    """Return the arms in which a target was observed

    Parameters
    ----------
    target : `pfs.datamodel.PfsFiberArray`
        Spectrum of a target, with its ``observations``.
    default : `list` of `str`
        Arms to use if the observations don't say.

    Returns
    -------
    arms : `list` of `str`
        Arms.
    """
    observations = getattr(target, "observations", None)
    armList = getattr(observations, "arm", None)
    if armList is None:
        return default
    arms = sorted({arm for value in armList for arm in str(value) if arm in ARM_RANGES})
    return arms or default


def _targetFiberId(target: Any) -> int | None:
    """Return the fiberId of a single-visit target spectrum

    Parameters
    ----------
    target : `pfs.datamodel.PfsFiberArray`
        Spectrum of a target, with its ``observations``.

    Returns
    -------
    fiberId : `int` or `None`
        Fiber identifier, or `None` if the observations don't say.
    """
    observations = getattr(target, "observations", None)
    fiberId = getattr(observations, "fiberId", None)
    if fiberId is None or len(fiberId) == 0:
        return None
    return int(fiberId[0])


def _targetStats(
    context: Context, spectra: Any, arms: list[str] | Callable[[Any], list[str]] | None = None
) -> Any:
    """Measure pixel statistics for a `PfsTargetSpectra`

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    spectra : `pfs.datamodel.PfsTargetSpectra`
        Spectra of targets.
    arms : `list` of `str` or callable, optional
        Arms covered by the spectra, or a function returning the arms
        covered by a target's spectrum. If `None`, the arms are those in
        which each target was observed (from its ``observations``; default:
        the arms of the science cameras).

    Returns
    -------
    stats : `SpectrumStats`
        Statistics, one value per target.
    """
    targets = list(spectra.values())
    default = sorted({camera[0] for camera in context.stepCameras("science")})
    if not targets:
        return spectrumStats(
            np.zeros((0, 1)),
            np.zeros((0, 1)),
            np.zeros((0, 1), dtype=int),
            np.zeros((0, 1)),
            None,
            0,
            arms if isinstance(arms, list) else default,
        )
    badMask = maskBits(targets[0].flags, TARGET_BAD_MASK)
    hasSky = all(getattr(target, "sky", None) is not None for target in targets)
    # Targets may have been observed with different arms (e.g., coadds of visits with different arms),
    # so measure the targets with the same arms together.
    byArms: dict[tuple[str, ...], list[int]] = {}
    for index, target in enumerate(targets):
        if arms is None:
            targetArms = _observedArms(target, default)
        else:
            targetArms = arms(target) if callable(arms) else arms
        byArms.setdefault(tuple(targetArms), []).append(index)
    parts = []
    for targetArms, indices in byArms.items():
        subset = [targets[index] for index in indices]
        parts.append(
            spectrumStats(
                np.array([target.wavelength for target in subset]),
                np.array([target.flux for target in subset]),
                np.array([target.mask for target in subset]),
                np.array([target.variance for target in subset]),
                np.array([target.sky for target in subset]) if hasSky else None,
                badMask,
                list(targetArms),
            )
        )
    return _concatenateStats(parts, [np.array(indices) for indices in byArms.values()])


@register("sanity", "pfsCalibrated")
def checkCalibrated(context: Context) -> Iterator[Result]:
    """Check the flux-calibrated spectra of the science visits"""
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    for visit in visits:
        refs = context.queryStep("pfsCalibrated", "science", visit=visit)
        if not refs:
            yield Result(Status.FAIL, f"No pfsCalibrated for visit {visit}", name=str(visit))
            continue
        # Each target is measured over the wavelengths of the arms of its spectrograph with the visit
        spectrographArms = _visitArms(context, visit)
        allArms = sorted({arm for arms in spectrographArms.values() for arm in arms})
        pfsConfig = context.pfsConfig(visit)
        fiberSpectrograph = {
            int(fiberId): int(spectrograph)
            for fiberId, spectrograph in zip(pfsConfig.fiberId, pfsConfig.spectrograph)
        }

        def targetArms(target: Any) -> list[str]:
            spectrograph = fiberSpectrograph.get(_targetFiberId(target))
            return spectrographArms.get(spectrograph, allArms)

        stats = _targetStats(context, context.get(refs[0]), targetArms)
        yield from _pixelResults(context, f"pfsCalibrated.{visit}", f"pfsCalibrated {visit}", stats, False)


@register("sanity", "pfsCoadd")
def checkCoadd(context: Context) -> Iterator[Result]:
    """Check the coadded spectra"""
    refs = context.queryStep("pfsCoadd", "science")
    if not refs:
        yield Result(Status.FAIL, "No pfsCoadd")
        return
    for ref in refs:
        name = f"pfsCoadd.{ref.dataId['cat_id']}.{ref.dataId['obj_group']}"
        stats = _targetStats(context, context.get(ref))
        yield from _pixelResults(context, name, name, stats, True)


@register("sanity", "fluxCalibration")
def checkFluxCalibration(context: Context) -> Iterator[Result]:
    """Check the number of flux standards fitted by fitFluxReference

    This is an upper limit on the number used by fitFluxCal, which applies
    further cuts but doesn't record them in ``pfsFluxReference``.
    """
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    threshold = context.threshold("fluxStandards", FLUXSTD_THRESHOLD)
    for visit in visits:
        refs = context.queryStep("pfsFluxReference", "science", visit=visit)
        if not refs:
            yield Result(Status.FAIL, f"No pfsFluxReference for visit {visit}", name=str(visit))
            continue
        reference = context.get(refs[0])
        numFitted = int(np.sum(np.asarray(reference.fitFlag) == 0))
        context.addMetric(f"sanity.fluxCalibration.{visit}.numFluxStdFitted", numFitted)
        yield Result(
            threshold.status(numFitted),
            threshold.describe(
                numFitted,
                f"{visit}: flux standards fitted by fitFluxReference (fitFlag == 0; of "
                f"{len(reference.fitFlag)})",
            ),
            name=str(visit),
        )
