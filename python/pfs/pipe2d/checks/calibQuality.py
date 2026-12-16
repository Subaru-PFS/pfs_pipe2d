"""Calibration quality checks

These check the quality of the calibrations built by the test: the
detectorMap fit (from ``fitDetectorMap_metadata`` and ``detectorMapLines``),
the detectorMap adjustments in the science reductions, the fiberProfiles and
the fiberNorms.

All thresholds here are INITIAL VALUES, to be tuned after the first server run;
they can be overridden in the manifest's ``checks.thresholds``.

The bootstrap step records nothing in its task metadata; it is checked only
for completeness (and implicitly by the detectorMap fit, which starts from it).
"""

from typing import Any, Iterator

import numpy as np

from .core import Context, Result, Status, Threshold, isFinite, register
from .spectra import selectIlluminated, selectTargets

__all__ = ("KMS_PER_PIX", "getMetadataValue")

KMS_PER_PIX = {"b": 38.0, "r": 31.0, "m": 16.0, "n": 21.0}
"""Approximate velocity per pixel in the spectral direction (km/s/pix)

Derived from the approximate dispersion and central wavelength of each arm:
b 0.066 nm/pix at 515 nm; r 0.083 nm/pix at 800 nm; m 0.043 nm/pix at 800 nm;
n 0.078 nm/pix at 1100 nm. For reporting only.
"""

THRESHOLDS = {
    "detectorMapRmsX": Threshold(warn=0.1, fail=0.3, unit="pix"),
    "detectorMapRmsY": Threshold(warn=0.12, fail=0.15, unit="pix"),
    "detectorMapSoftenX": Threshold(warn=0.05, fail=0.15, unit="pix"),
    "detectorMapSoftenY": Threshold(warn=0.05, fail=0.15, unit="pix"),
    "detectorMapReducedChi2": Threshold(warn=3.0, fail=20.0),
    "detectorMapNumLines": Threshold(warn=5000, fail=1000, higherIsWorse=False),
    "detectorMapFiberFraction": Threshold(warn=0.95, fail=0.90, higherIsWorse=False),
    "adjustRmsX": Threshold(warn=0.1, fail=0.3, unit="pix"),
    "adjustRmsY": Threshold(warn=0.1, fail=0.3, unit="pix"),
    "adjustSoftenX": Threshold(warn=0.05, fail=0.15, unit="pix"),
    "adjustSoftenY": Threshold(warn=0.05, fail=0.15, unit="pix"),
    "fiberProfilesFraction": Threshold(warn=0.99, fail=0.95, higherIsWorse=False),
    "fiberNormsFiniteFraction": Threshold(warn=0.99, fail=0.95, higherIsWorse=False),
}
"""Thresholds for calibration quality. INITIAL VALUES, to be tuned."""

FIT_DETECTORMAP_SECTION = "fitDetectorMap:fitDetectorMap"
"""Section of ``fitDetectorMap_metadata`` with the fit statistics"""

ADJUST_DETECTORMAP_SECTION = "reduceExposure:adjustDetectorMap"
"""Section of ``reduceExposure_metadata`` with the adjustment statistics"""

DETECTORMAP_USED = 0x20
"""``ReferenceLineStatus.DETECTORMAP_USED``; used if drp_stella can't be
imported"""


def _detectorMapUsedBit() -> int:
    """Return the ``ReferenceLineStatus.DETECTORMAP_USED`` bit"""
    try:
        from pfs.drp.stella.referenceLine import ReferenceLineStatus
    except ImportError:  # pragma: no cover
        return DETECTORMAP_USED
    return int(ReferenceLineStatus.DETECTORMAP_USED)


def getMetadataValue(metadata: Any, section: str, key: str) -> float:
    """Return a scalar from a section of task metadata

    Parameters
    ----------
    metadata : `lsst.pipe.base.TaskMetadata` or `dict`
        Task metadata.
    section : `str`
        Name of the section (e.g., ``fitDetectorMap:fitDetectorMap``).
    key : `str`
        Key within the section.

    Returns
    -------
    value : `float`
        The value, or NaN if not present.
    """
    try:
        values = metadata[section]
    except KeyError:
        return float("nan")
    getter = getattr(values, "getScalar", None)
    try:
        value = getter(key) if getter is not None else values[key]
    except (KeyError, TypeError):
        return float("nan")
    if isinstance(value, (list, tuple, np.ndarray)):
        value = value[-1] if len(value) else float("nan")
    return float(value) if isFinite(value) else float("nan")


def _rmsResults(
    context: Context, prefix: str, label: str, metadata: Any, section: str, camera: str, thresholdPrefix: str
) -> Iterator[Result]:
    """Yield results for the reserved robust RMS and softening of a fit

    The softening is the systematic error that must be added in quadrature to
    the measurement errors of the reserved lines to bring their chi^2/dof to
    unity. Unlike the RMS, it isn't inflated by measurement noise, so it
    characterizes systematic problems with the model.

    ``thresholdPrefix`` is ``detectorMap`` or ``adjust``.
    """
    kmsPerPix = KMS_PER_PIX.get(camera[0], float("nan"))
    for quantity, description in (("RobustRms", "robust RMS"), ("Soften", "softening")):
        thresholdName = "Rms" if quantity == "RobustRms" else "Soften"
        for axis in ("X", "Y"):
            value = getMetadataValue(metadata, section, f"reserved{axis}{quantity}")
            if not isFinite(value):
                value = getMetadataValue(metadata, section, f"fit{axis}{quantity}")
            context.addMetric(f"{prefix}.reserved{axis}{quantity}", value)
            key = f"{thresholdPrefix}{thresholdName}{axis}"
            threshold = context.threshold(key, THRESHOLDS[key])
            message = threshold.describe(value, f"{label} reserved {axis.lower()} {description}")
            if axis == "Y" and isFinite(value):
                message += f"; approx {value * kmsPerPix:.2g} km/s"
            yield Result(threshold.status(value), message, name=f"{camera}.{thresholdName.lower()}{axis}")


@register("calibQuality", "detectorMap")
def checkDetectorMap(context: Context) -> Iterator[Result]:
    """Check the quality of the detectorMap fit for each camera"""
    if not context.hasStep("detectorMap"):
        yield Result(Status.SKIP, "No detectorMap step in manifest")
        return
    for camera in context.stepCameras("detectorMap"):
        arm, spectrograph = camera[0], int(camera[1:])
        refs = context.queryStep("fitDetectorMap_metadata", "detectorMap", arm=arm, spectrograph=spectrograph)
        if not refs:
            yield Result(Status.FAIL, f"No fitDetectorMap_metadata for {camera}", name=camera)
            continue
        metadata = context.get(refs[0])
        prefix = f"calibQuality.detectorMap.{camera}"
        section = FIT_DETECTORMAP_SECTION
        yield from _rmsResults(
            context, prefix, f"detectorMap {camera}", metadata, section, camera, "detectorMap"
        )

        chi2 = getMetadataValue(metadata, section, "finalChi2")
        dof = getMetadataValue(metadata, section, "finalDof")
        reduced = chi2 / dof if isFinite(chi2) and isFinite(dof) and dof > 0 else float("nan")
        context.addMetric(f"{prefix}.reducedChi2", reduced)
        threshold = context.threshold("detectorMapReducedChi2", THRESHOLDS["detectorMapReducedChi2"])
        yield Result(
            threshold.status(reduced),
            threshold.describe(reduced, f"detectorMap {camera} final chi2/dof"),
            name=f"{camera}.chi2",
        )

        numLines = getMetadataValue(metadata, section, "fitNumLines")
        context.addMetric(f"{prefix}.fitNumLines", numLines)
        threshold = context.threshold("detectorMapNumLines", THRESHOLDS["detectorMapNumLines"])
        yield Result(
            threshold.status(numLines),
            threshold.describe(numLines, f"detectorMap {camera} lines used in fit"),
            name=f"{camera}.numLines",
        )

        yield _fiberFraction(context, camera)


def _fiberFraction(context: Context, camera: str) -> Result:
    """Check the fraction of fibers used in the detectorMap fit"""
    arm, spectrograph = camera[0], int(camera[1:])
    name = f"{camera}.fibers"
    refs = context.queryStep("detectorMapLines", "detectorMap", arm=arm, spectrograph=spectrograph)
    if not refs:
        return Result(Status.FAIL, f"No detectorMapLines for {camera}", name=name)
    lines = context.get(refs[0])
    used = (np.asarray(lines.status) & _detectorMapUsedBit()) != 0
    fiberIds = set(int(ff) for ff in np.unique(np.asarray(lines.fiberId)[used]))
    pfsConfig = context.pfsConfig(context.visits("detectorMap")[0])
    # fitDetectorMap uses all lit fibers, including those masked for later processing
    select = selectIlluminated(pfsConfig, [spectrograph], includeMasked=True)
    wanted = set(int(ff) for ff in np.asarray(pfsConfig.fiberId)[select])
    fraction = len(wanted & fiberIds) / len(wanted) if wanted else float("nan")
    context.addMetric(f"calibQuality.detectorMap.{camera}.fiberFraction", fraction)
    threshold = context.threshold("detectorMapFiberFraction", THRESHOLDS["detectorMapFiberFraction"])
    return Result(
        threshold.status(fraction),
        threshold.describe(
            fraction, f"detectorMap {camera}: {len(wanted & fiberIds)}/{len(wanted)} fibers used"
        ),
        name=name,
    )


@register("calibQuality", "detectorMapAdjustment")
def checkAdjustment(context: Context) -> Iterator[Result]:
    """Check the detectorMap adjustments in the science reductions"""
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    refs = context.queryStep("reduceExposure_metadata", "science", visit=visits)
    if not refs:
        yield Result(Status.FAIL, "No reduceExposure_metadata for science visits")
        return
    for ref in sorted(refs, key=lambda ref: (int(ref.dataId["visit"]), str(ref.dataId["arm"]))):
        visit = int(ref.dataId["visit"])
        camera = f"{ref.dataId['arm']}{ref.dataId['spectrograph']}"
        metadata = context.get(ref)
        try:
            adjustment = metadata["reduceExposure"]["detectorMapAdjustment"]
        except (KeyError, TypeError):
            adjustment = "unknown"
        if adjustment == "failed":
            yield Result(
                Status.WARN, f"{visit} {camera}: detectorMap adjustment failed", name=f"{visit}.{camera}"
            )
            continue
        if adjustment != "applied":
            yield Result(
                Status.SKIP,
                f"{visit} {camera}: detectorMap adjustment {adjustment}",
                name=f"{visit}.{camera}",
            )
            continue
        prefix = f"calibQuality.adjustment.{visit}.{camera}"
        for result in _rmsResults(
            context,
            prefix,
            f"adjustment {visit} {camera}",
            metadata,
            ADJUST_DETECTORMAP_SECTION,
            camera,
            "adjust",
        ):
            result.name = f"{visit}.{result.name}"
            yield result


@register("calibQuality", "fiberProfiles")
def checkFiberProfiles(context: Context) -> Iterator[Result]:
    """Check that fiberProfiles cover the science fibers"""
    if not context.hasStep("fiberProfiles"):
        yield Result(Status.SKIP, "No fiberProfiles step in manifest")
        return
    visits = context.visits("science")
    pfsConfig = context.pfsConfig(visits[0]) if visits else None
    for camera in context.stepCameras("fiberProfiles"):
        arm, spectrograph = camera[0], int(camera[1:])
        refs = context.queryStep("fiberProfiles", "fiberProfiles", arm=arm, spectrograph=spectrograph)
        if not refs:
            yield Result(Status.FAIL, f"No fiberProfiles for {camera}", name=camera)
            continue
        profiles = context.get(refs[0])
        fiberIds = set(int(ff) for ff in profiles.fiberId)
        context.addMetric(f"calibQuality.fiberProfiles.{camera}.numProfiles", len(fiberIds))
        if pfsConfig is None:
            yield Result(Status.PASS, f"fiberProfiles {camera}: {len(fiberIds)} profiles", name=camera)
            continue
        select = selectTargets(pfsConfig, [spectrograph])
        wanted = set(int(ff) for ff in np.asarray(pfsConfig.fiberId)[select])
        found = len(wanted & fiberIds)
        fraction = found / len(wanted) if wanted else float("nan")
        context.addMetric(f"calibQuality.fiberProfiles.{camera}.scienceFraction", fraction)
        threshold = context.threshold("fiberProfilesFraction", THRESHOLDS["fiberProfilesFraction"])
        yield Result(
            threshold.status(fraction),
            threshold.describe(
                fraction, f"fiberProfiles {camera}: {found}/{len(wanted)} science-visit fibers have a profile"
            ),
            name=camera,
        )


@register("calibQuality", "fiberNorms")
def checkFiberNorms(context: Context) -> Iterator[Result]:
    """Check that the fiberNorms are finite and positive"""
    if not context.hasStep("fiberNorms"):
        yield Result(Status.SKIP, "No fiberNorms step in manifest")
        return
    cameras = context.stepCameras("fiberNorms")
    arms = sorted(set(camera[0] for camera in cameras))
    pfsConfig = context.pfsConfig(context.visits("fiberNorms")[0])
    for arm in arms:
        spectrographs = [int(camera[1:]) for camera in cameras if camera[0] == arm]
        wanted = np.asarray(pfsConfig.fiberId)[selectIlluminated(pfsConfig, spectrographs)]
        refs = context.queryStep("fiberNorms_calib", "fiberNorms", arm=arm)
        if not refs:
            yield Result(Status.FAIL, f"No fiberNorms_calib for arm {arm}", name=arm)
            continue
        norms = context.get(refs[0])
        values = np.asarray(norms.values, dtype=float)[np.isin(np.asarray(norms.fiberId), wanted)]
        good = np.isfinite(values) & (values > 0)
        fiberGood = np.mean(good, axis=1) > 0.5
        fraction = float(np.sum(fiberGood)) / len(wanted) if len(wanted) else float("nan")
        context.addMetric(f"calibQuality.fiberNorms.{arm}.goodFraction", fraction)
        if np.any(good):
            medians = np.array(
                [np.median(row[gg]) if np.any(gg) else np.nan for row, gg in zip(values, good)]
            )
            finite = medians[np.isfinite(medians)]
            if len(finite) > 1:
                quartiles = np.percentile(finite, [25, 75])
                context.addMetric(
                    f"calibQuality.fiberNorms.{arm}.robustScatter",
                    0.741 * (quartiles[1] - quartiles[0]) / np.median(finite),
                )
        threshold = context.threshold("fiberNormsFiniteFraction", THRESHOLDS["fiberNormsFiniteFraction"])
        yield Result(
            threshold.status(fraction),
            threshold.describe(
                fraction, f"fiberNorms {arm}: illuminated fibers with mostly finite, positive norms; fraction"
            ),
            name=arm,
        )
