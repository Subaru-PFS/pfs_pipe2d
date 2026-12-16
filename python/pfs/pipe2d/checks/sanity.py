"""Sanity checks on the science products

These are ported from the Gen2 weekly test (``pfs.pipe2d.weekly.test_weekly``)
and kept cheap: they read the merged and flux-calibrated spectra of the
science visits, the coadds, and the pfsArm of one science visit.

Thresholds are INITIAL VALUES, to be tuned after the first server run; they
can be overridden in the manifest's ``checks.thresholds``.
"""

from typing import Any, Iterator

import numpy as np

from .core import Context, Result, Status, Threshold, register
from .spectra import maskBits, selectTargets, spectrumStats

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
        select = selectTargets(pfsConfig, context.spectrographs)
        wanted = np.asarray(pfsConfig.fiberId)[select]
        fiberId = np.asarray(merged.fiberId)
        indices = np.flatnonzero(np.isin(fiberId, wanted))
        badMask = maskBits(merged.flags, MERGED_BAD_MASK)
        stats = spectrumStats(
            merged.wavelength[indices],
            merged.flux[indices],
            merged.mask[indices],
            merged.variance[indices],
            merged.sky[indices],
            badMask,
            context.arms,
        )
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
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    visit = visits[0]
    for camera in context.stepCameras("science"):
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


def _targetStats(context: Context, spectra: Any) -> Any:
    """Measure pixel statistics for a `PfsTargetSpectra`"""
    targets = list(spectra.values())
    if not targets:
        return spectrumStats(
            np.zeros((0, 1)),
            np.zeros((0, 1)),
            np.zeros((0, 1), dtype=int),
            np.zeros((0, 1)),
            None,
            0,
            context.arms,
        )
    badMask = maskBits(targets[0].flags, TARGET_BAD_MASK)
    hasSky = all(getattr(target, "sky", None) is not None for target in targets)
    return spectrumStats(
        np.array([target.wavelength for target in targets]),
        np.array([target.flux for target in targets]),
        np.array([target.mask for target in targets]),
        np.array([target.variance for target in targets]),
        np.array([target.sky for target in targets]) if hasSky else None,
        badMask,
        context.arms,
    )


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
        stats = _targetStats(context, context.get(refs[0]))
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
