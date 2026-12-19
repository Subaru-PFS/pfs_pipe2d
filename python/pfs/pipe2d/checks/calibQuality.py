"""Calibration quality checks

These check the quality of the calibrations built by the test: the
detectorMap fit (from ``fitDetectorMap_metadata`` and ``detectorMapLines``),
the detectorMap adjustments in the science reductions, the fiberProfiles and
the fiberNorms.

The detectorMap adjustment thresholds were tuned on the first full weekly
run (weekly-test2); the others are initial values. All can be overridden in
the manifest's ``checks.thresholds``.

The bootstrap step records nothing in its task metadata; it is checked only
for completeness (and implicitly by the detectorMap fit, which starts from it).
"""

from typing import Any, Iterator

import numpy as np

from .core import Context, Result, Status, Threshold, isFinite, register, worstStatus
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
    # Science adjustments, weekly-test2 (Run 30): reserved robust RMS <= 0.074 (x), 0.095 (y; b);
    # softening <= 0.060 (n)
    "adjustRmsX": Threshold(warn=0.1, fail=0.3, unit="pix"),
    "adjustRmsY": Threshold(warn=0.13, fail=0.3, unit="pix"),
    "adjustSoftenX": Threshold(warn=0.08, fail=0.15, unit="pix"),
    "adjustSoftenY": Threshold(warn=0.08, fail=0.15, unit="pix"),
    # Adjustments of the single-lamp detectorMap exposures, weekly-test2: robust RMS <= 0.107 (x; Ar in
    # n1); softening <= 0.104 (x; m3)
    "validationRmsX": Threshold(warn=0.15, fail=0.3, unit="pix"),
    "validationRmsY": Threshold(warn=0.15, fail=0.3, unit="pix"),
    "validationSoftenX": Threshold(warn=0.13, fail=0.25, unit="pix"),
    "validationSoftenY": Threshold(warn=0.13, fail=0.25, unit="pix"),
    "fiberProfilesFraction": Threshold(warn=0.99, fail=0.95, higherIsWorse=False),
    "fiberNormsFiniteFraction": Threshold(warn=0.99, fail=0.95, higherIsWorse=False),
    "imagePsfSizeHigh": Threshold(warn=1.4, fail=2.0, unit="pix"),
    "imagePsfSizeLow": Threshold(warn=1.1, fail=0.8, higherIsWorse=False, unit="pix"),
    "tracePsfCorrectionRms": Threshold(warn=0.1, fail=0.3, unit="pix"),
    "tracePsfCorrectionInvalid": Threshold(warn=0.3, fail=0.8),
}
"""Thresholds for calibration quality. INITIAL VALUES, to be tuned."""

FIT_DETECTORMAP_SECTION = "fitDetectorMap:fitDetectorMap"
"""Section of ``fitDetectorMap_metadata`` with the fit statistics"""

ADJUST_DETECTORMAP_SECTION = "reduceExposure:adjustDetectorMap"
"""Section of ``reduceExposure_metadata`` with the adjustment statistics"""

TRACE_CORRECTION_SECTION = "measureCentroids:centroidTraces"
"""Section of ``measureCentroids_metadata`` with the correction of the trace
centroids using the imagePsf (``psfCorrectionMedian``, ``psfCorrectionRms``,
and the number of grid points replaced where the PSF model is unreliable,
``psfCorrectionNumInvalid`` of ``psfCorrectionNumGrid``)"""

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


def getMetadataStrings(metadata: Any, section: str, key: str) -> list[str]:
    """Return an array of strings from a section of task metadata

    Parameters
    ----------
    metadata : `lsst.pipe.base.TaskMetadata` or `dict`
        Task metadata.
    section : `str`
        Name of the section (e.g., ``reduceExposure:adjustDetectorMap``).
    key : `str`
        Key within the section.

    Returns
    -------
    values : `list` [`str`]
        The values, or an empty list if not present.
    """
    try:
        values = metadata[section]
    except KeyError:
        return []
    getter = getattr(values, "getArray", None)
    try:
        value = getter(key) if getter is not None else values[key]
    except (KeyError, TypeError):
        return []
    if isinstance(value, str):
        return [value]
    return [str(vv) for vv in value]


def _rmsResults(
    context: Context, prefix: str, label: str, metadata: Any, section: str, camera: str, thresholdPrefix: str
) -> Iterator[Result]:
    """Yield results for the reserved robust RMS and softening of a fit

    The softening is the systematic error that must be added in quadrature to
    the measurement errors of the reserved lines to bring their chi^2/dof to
    unity. Unlike the RMS, it isn't inflated by measurement noise, so it
    characterizes systematic problems with the model.

    ``thresholdPrefix`` is ``detectorMap``, ``adjust`` or ``validation``.

    A fit to traces alone (e.g., the adjustment of a quartz) doesn't measure
    anything in y, so the y statistics are skipped.
    """
    kmsPerPix = KMS_PER_PIX.get(camera[0], float("nan"))
    species = getMetadataStrings(metadata, section, "speciesName")
    tracesOnly = len(species) > 0 and set(species) == {"Trace"}
    for quantity, description in (("RobustRms", "robust RMS"), ("Soften", "softening")):
        thresholdName = "Rms" if quantity == "RobustRms" else "Soften"
        for axis in ("X", "Y"):
            value = getMetadataValue(metadata, section, f"reserved{axis}{quantity}")
            if not isFinite(value):
                value = getMetadataValue(metadata, section, f"fit{axis}{quantity}")
            name = f"{camera}.{thresholdName.lower()}{axis}"
            if axis == "Y" and tracesOnly and not isFinite(value):
                yield Result(Status.SKIP, f"{label}: traces only, so y {description} not measured", name=name)
                continue
            context.addMetric(f"{prefix}.reserved{axis}{quantity}", value)
            key = f"{thresholdPrefix}{thresholdName}{axis}"
            threshold = context.threshold(key, THRESHOLDS[key], arm=camera[0])
            message = threshold.describe(value, f"{label} reserved {axis.lower()} {description}")
            if axis == "Y" and isFinite(value):
                message += f"; approx {value * kmsPerPix:.2g} km/s"
            yield Result(threshold.status(value), message, name=name)


def _subsetMetrics(context: Context, prefix: str, metadata: Any, section: str) -> None:
    """Record metrics for the lines and traces of a fit separately

    The overall statistics mix many trace points (which measure only x) with
    far fewer lines, which have different errors, so a problem with either
    is diluted. The fit records the statistics of the final fit for the
    lines and traces separately (``finalLines*``, ``finalTraces*``; no
    parameters subtracted from the degrees of freedom). The ``reserved*``
    statistics are after the outlier rejection of the fit, so they don't
    show a fit that gets worse by rejecting more; ``reservedAll*`` are for
    all the reserved lines, before the rejection.

    Statistics that the fit doesn't record (e.g., from an older drp_stella,
    or the traces' y) are not recorded (see `Context.addMetric`).

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    prefix : `str`
        Prefix for the metric names.
    metadata : `lsst.pipe.base.TaskMetadata` or `dict`
        Task metadata.
    section : `str`
        Section of the metadata with the fit statistics.
    """
    for subset, quantities in (
        ("finalLines", ("XRobustRms", "YRobustRms", "XSoften", "YSoften", "NumLines")),
        ("finalTraces", ("XRobustRms", "XSoften", "NumLines")),
    ):
        chi2 = getMetadataValue(metadata, section, f"{subset}Chi2")
        dof = getMetadataValue(metadata, section, f"{subset}Dof")
        if isFinite(chi2) and isFinite(dof) and dof > 0:
            context.addMetric(f"{prefix}.{subset}ReducedChi2", chi2 / dof)
        for quantity in quantities:
            value = getMetadataValue(metadata, section, subset + quantity)
            context.addMetric(f"{prefix}.{subset}{quantity}", value)

    for quantity in ("XSoften", "YSoften"):
        value = getMetadataValue(metadata, section, "reservedAll" + quantity)
        context.addMetric(f"{prefix}.reservedAll{quantity}", value)
    numReserved = getMetadataValue(metadata, section, "reservedAllNumLines")
    numKept = getMetadataValue(metadata, section, "reservedNumLines")
    if isFinite(numReserved) and isFinite(numKept) and numReserved > 0:
        context.addMetric(f"{prefix}.reservedRejectedFraction", 1.0 - numKept / numReserved)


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
        _subsetMetrics(context, prefix, metadata, section)

        chi2 = getMetadataValue(metadata, section, "finalChi2")
        dof = getMetadataValue(metadata, section, "finalDof")
        reduced = chi2 / dof if isFinite(chi2) and isFinite(dof) and dof > 0 else float("nan")
        context.addMetric(f"{prefix}.reducedChi2", reduced)
        threshold = context.threshold("detectorMapReducedChi2", THRESHOLDS["detectorMapReducedChi2"], arm=arm)
        yield Result(
            threshold.status(reduced),
            threshold.describe(reduced, f"detectorMap {camera} final chi2/dof"),
            name=f"{camera}.chi2",
        )

        numLines = getMetadataValue(metadata, section, "fitNumLines")
        context.addMetric(f"{prefix}.fitNumLines", numLines)
        threshold = context.threshold("detectorMapNumLines", THRESHOLDS["detectorMapNumLines"], arm=arm)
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
    pfsConfig = context.pfsConfig(context.visits("detectorMap", camera)[0])
    # fitDetectorMap uses all lit fibers, including those masked for later processing
    select = selectIlluminated(pfsConfig, [spectrograph], includeMasked=True)
    wanted = set(int(ff) for ff in np.asarray(pfsConfig.fiberId)[select])
    fraction = len(wanted & fiberIds) / len(wanted) if wanted else float("nan")
    context.addMetric(f"calibQuality.detectorMap.{camera}.fiberFraction", fraction)
    threshold = context.threshold(
        "detectorMapFiberFraction", THRESHOLDS["detectorMapFiberFraction"], arm=arm
    )
    return Result(
        threshold.status(fraction),
        threshold.describe(
            fraction, f"detectorMap {camera}: {len(wanted & fiberIds)}/{len(wanted)} fibers used"
        ),
        name=name,
    )


def _adjustmentResults(
    context: Context,
    step: str,
    visits: list[int],
    prefix: str,
    allowNoLines: bool = False,
    thresholdPrefix: str = "adjust",
) -> Iterator[Result]:
    """Check the detectorMap adjustments of the reductions of a step

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    step : `str`
        Step whose ``reduceExposure_metadata`` to read.
    visits : `list` [`int`]
        Visits reduced by the step.
    prefix : `str`
        Prefix for the metric names.
    allowNoLines : `bool`
        Is it acceptable for an exposure to have no usable lines (e.g., an
        arc whose lamp has no lines in an arm)? If so, a failed adjustment
        with no good lines is skipped rather than a warning.
    thresholdPrefix : `str`
        Prefix of the names of the thresholds for the robust RMS and
        softening (``adjust`` or ``validation``).
    """
    refs = context.queryStep("reduceExposure_metadata", step, visit=visits)
    if not refs:
        yield Result(Status.FAIL, f"No reduceExposure_metadata in {context.collection(step)}")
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
            numGoodLines = getMetadataValue(metadata, ADJUST_DETECTORMAP_SECTION, "numGoodLines")
            if allowNoLines and numGoodLines == 0:
                yield Result(
                    Status.SKIP,
                    f"{visit} {camera}: no usable lines, so the detectorMap can't be checked",
                    name=f"{visit}.{camera}",
                )
                continue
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
        _subsetMetrics(context, f"{prefix}.{visit}.{camera}", metadata, ADJUST_DETECTORMAP_SECTION)
        for result in _rmsResults(
            context,
            f"{prefix}.{visit}.{camera}",
            f"adjustment {visit} {camera}",
            metadata,
            ADJUST_DETECTORMAP_SECTION,
            camera,
            thresholdPrefix,
        ):
            result.name = f"{visit}.{result.name}"
            yield result


@register("calibQuality", "detectorMapAdjustment")
def checkAdjustment(context: Context) -> Iterator[Result]:
    """Check the detectorMap adjustments in the science reductions"""
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    yield from _adjustmentResults(context, "science", visits, "calibQuality.adjustment")


@register("calibQuality", "detectorMapValidation")
def checkDetectorMapValidation(context: Context) -> Iterator[Result]:
    """Check the adjustments of the detectorMap exposures to the new detectorMap

    The ``detectorMapQa`` step reduces the exposures used to fit the
    detectorMap with the certified detectorMap; the adjustment of each
    measures how well it describes them.
    """
    if not context.hasStep("detectorMap"):
        yield Result(Status.SKIP, "No detectorMap step in manifest")
        return
    if not context.collectionExists(context.collection("detectorMapQa")):
        # The completeness checks report the step's absence if drp_qa is available
        yield Result(Status.SKIP, "No detectorMapQa outputs (drp_qa not set up?)")
        return
    visits = context.visits("detectorMap")
    # Not every lamp has lines in every arm (e.g., Ar in b)
    yield from _adjustmentResults(
        context,
        "detectorMapQa",
        visits,
        "calibQuality.detectorMapValidation",
        allowNoLines=True,
        thresholdPrefix="validation",
    )


@register("calibQuality", "fiberProfiles")
def checkFiberProfiles(context: Context) -> Iterator[Result]:
    """Check that fiberProfiles cover the science fibers"""
    if not context.hasStep("fiberProfiles"):
        yield Result(Status.SKIP, "No fiberProfiles step in manifest")
        return
    for camera in context.stepCameras("fiberProfiles"):
        arm, spectrograph = camera[0], int(camera[1:])
        # The first science visit the camera has (any science visit if it has none)
        visits = context.visits("science", camera) or context.visits("science")
        refs = context.queryStep("fiberProfiles", "fiberProfiles", arm=arm, spectrograph=spectrograph)
        if not refs:
            yield Result(Status.FAIL, f"No fiberProfiles for {camera}", name=camera)
            continue
        profiles = context.get(refs[0])
        fiberIds = set(int(ff) for ff in profiles.fiberId)
        context.addMetric(f"calibQuality.fiberProfiles.{camera}.numProfiles", len(fiberIds))
        pfsConfig = context.pfsConfig(visits[0]) if visits else None
        if pfsConfig is None:
            yield Result(Status.PASS, f"fiberProfiles {camera}: {len(fiberIds)} profiles", name=camera)
            continue
        select = selectTargets(pfsConfig, [spectrograph])
        wanted = set(int(ff) for ff in np.asarray(pfsConfig.fiberId)[select])
        found = len(wanted & fiberIds)
        fraction = found / len(wanted) if wanted else float("nan")
        context.addMetric(f"calibQuality.fiberProfiles.{camera}.scienceFraction", fraction)
        threshold = context.threshold("fiberProfilesFraction", THRESHOLDS["fiberProfilesFraction"], arm=arm)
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
    for arm in arms:
        armCameras = [camera for camera in cameras if camera[0] == arm]
        spectrographs = [int(camera[1:]) for camera in armCameras]
        # A visit that the arm has; the pfsConfig covers all spectrographs
        armVisits = [visit for camera in armCameras for visit in context.visits("fiberNorms", camera)]
        pfsConfig = context.pfsConfig(min(armVisits) if armVisits else context.visits("fiberNorms")[0])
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
        threshold = context.threshold(
            "fiberNormsFiniteFraction", THRESHOLDS["fiberNormsFiniteFraction"], arm=arm
        )
        yield Result(
            threshold.status(fraction),
            threshold.describe(
                fraction, f"fiberNorms {arm}: illuminated fibers with mostly finite, positive norms; fraction"
            ),
            name=arm,
        )


def psfSize(psf: Any) -> float:
    """Return the size of a PSF at its average position

    Parameters
    ----------
    psf : `lsst.afw.detection.Psf`
        PSF model.

    Returns
    -------
    size : `float`
        Determinant radius (pixels), or NaN if it can't be calculated.
    """
    try:
        return float(psf.computeShape(psf.getAveragePosition()).getDeterminantRadius())
    except Exception:
        return float("nan")


@register("calibQuality", "imagePsf")
def checkImagePsf(context: Context) -> Iterator[Result]:
    """Check the imagePsf, and that it corrected the detectorMap's traces

    The size of the PSF (determinant radius) is expected to be about
    1.2--1.26 pix. The detectorMap fit corrects the trace centroids to the
    frame of the line centroids using the imagePsf; if no imagePsf is found,
    the traces are silently left uncorrected, so we look for the record of
    the correction in the ``measureCentroids`` metadata.
    """
    if not context.hasStep("imagePsf"):
        yield Result(Status.SKIP, "No imagePsf step in manifest")
        return
    for camera in context.stepCameras("imagePsf"):
        arm, spectrograph = camera[0], int(camera[1:])
        refs = context.query("imagePsf", context.calib, findFirst=False, arm=arm, spectrograph=spectrograph)
        if not refs:
            yield Result(Status.FAIL, f"No imagePsf certified for {camera}", name=f"{camera}.size")
        else:
            size = psfSize(context.get(refs[0]))
            context.addMetric(f"calibQuality.imagePsf.{camera}.size", size)
            high = context.threshold("imagePsfSizeHigh", THRESHOLDS["imagePsfSizeHigh"], arm=arm)
            low = context.threshold("imagePsfSizeLow", THRESHOLDS["imagePsfSizeLow"], arm=arm)
            yield Result(
                worstStatus([high.status(size), low.status(size)]),
                f"imagePsf {camera} size (determinant radius) = {size:.3g} pix "
                f"(warn outside {low.warn}-{high.warn}, fail outside {low.fail}-{high.fail})",
                name=f"{camera}.size",
            )

        if not context.hasStep("detectorMap") or camera not in context.stepCameras("detectorMap"):
            continue
        name = f"{camera}.traceCorrection"
        metaRefs = context.queryStep(
            "measureCentroids_metadata", "detectorMap", arm=arm, spectrograph=spectrograph
        )
        medians = []
        rms = []
        invalid = []  # Fraction of the grid replaced where the PSF model is unreliable
        for ref in metaRefs:
            metadata = context.get(ref)
            median = getMetadataValue(metadata, TRACE_CORRECTION_SECTION, "psfCorrectionMedian")
            if isFinite(median):
                medians.append(median)
                rms.append(getMetadataValue(metadata, TRACE_CORRECTION_SECTION, "psfCorrectionRms"))
                numInvalid = getMetadataValue(metadata, TRACE_CORRECTION_SECTION, "psfCorrectionNumInvalid")
                numGrid = getMetadataValue(metadata, TRACE_CORRECTION_SECTION, "psfCorrectionNumGrid")
                if isFinite(numInvalid) and isFinite(numGrid) and numGrid > 0:
                    invalid.append(numInvalid / numGrid)
        if not medians:
            yield Result(
                Status.FAIL,
                f"detectorMap {camera}: trace centroids weren't corrected using the imagePsf "
                f"(no psfCorrectionMedian in {len(metaRefs)} measureCentroids_metadata)",
                name=name,
            )
            continue
        median = float(np.median(medians))
        worstRms = float(np.nanmax(rms)) if np.any(np.isfinite(rms)) else float("nan")
        context.addMetric(f"calibQuality.imagePsf.{camera}.traceCorrectionMedian", median)
        context.addMetric(f"calibQuality.imagePsf.{camera}.traceCorrectionRms", worstRms)
        threshold = context.threshold("tracePsfCorrectionRms", THRESHOLDS["tracePsfCorrectionRms"], arm=arm)
        statuses = [threshold.status(worstRms)]
        message = threshold.describe(
            worstRms,
            f"detectorMap {camera}: traces corrected using the imagePsf in {len(medians)} "
            f"exposure(s), median correction {median:.3g} pix; correction RMS",
        )
        if invalid:
            worstInvalid = float(max(invalid))
            context.addMetric(f"calibQuality.imagePsf.{camera}.traceCorrectionInvalid", worstInvalid)
            invalidThreshold = context.threshold(
                "tracePsfCorrectionInvalid", THRESHOLDS["tracePsfCorrectionInvalid"], arm=arm
            )
            statuses.append(invalidThreshold.status(worstInvalid))
            message += "; " + invalidThreshold.describe(
                worstInvalid, "fraction of the grid interpolated where the PSF model is unreliable"
            )
        yield Result(worstStatus(statuses), message, name=name)
