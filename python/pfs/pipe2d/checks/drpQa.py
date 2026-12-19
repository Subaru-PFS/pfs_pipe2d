"""Checks using drp_qa's verdicts

drp_qa's pipeline tasks measure numbers (``iqQaMetrics``,
``dmLineResidualMetrics``, ``reductionStats``, ``fiberProfilesQa*``); its
``gate`` judges them against its registry of checks. Only drp_qa's FIXED
checks give verdicts without normal values (which normally come from its
database); the values of its RELATIVE checks are recorded as metrics for
regression against our own baseline.

If drp_qa isn't set up (``DRP_QA_DIR`` unset, in which case the integration
test script skips its drp_qa steps) or can't be imported, these checks are
skipped.
"""

import os
import re
from typing import Any, Iterator

import numpy as np

from .core import EXPOSURE_QA_STEPS, Context, Result, Status, Threshold, register

__all__ = ("importDrpQa", "loadDrpQa", "readQaTable")

QA_STATUS = {"PASS": Status.PASS, "WARN": Status.WARN, "FAIL": Status.FAIL, "UNKNOWN": Status.SKIP}
"""Mapping of drp_qa verdicts to our statuses"""

SLIT_OFFSET_OUTLIERS = Threshold(warn=2, fail=10)
"""Number of fibers per camera whose slit offset is an outlier among its MTP
ferrule (drp_qa's ``flagOutliers``, at 5 robust sigma)

INITIAL VALUE: to be tuned after the first server run.
"""

REDUCTION_STATS_METRICS = ("reservedXRobustRms", "reservedYRobustRms", "finalChi2", "finalNumLines")
"""``reductionStats`` metrics recorded for regression"""


def importDrpQa() -> Any:
    """Import the drp_qa modules used here

    Returns
    -------
    modules : `types.SimpleNamespace`
        With attributes ``readers``, ``gate`` and (if available)
        ``calibProfiles``, ``registry`` and ``slitOffsets``.

    Raises
    ------
    ImportError
        If drp_qa is not available.
    """
    from types import SimpleNamespace

    from pfs.drp.qa.metrics import gate, readers

    modules = SimpleNamespace(gate=gate, readers=readers, calibProfiles=None, registry=None, slitOffsets=None)
    try:
        from pfs.drp.qa.comparison import calibProfiles
        from pfs.drp.qa.metrics import registry

        modules.calibProfiles = calibProfiles
        modules.registry = registry
    except ImportError:
        pass
    try:
        from pfs.drp.qa.metrics import slitOffsets

        modules.slitOffsets = slitOffsets
    except ImportError:
        pass
    return modules


def loadDrpQa() -> tuple[Any | None, str | None]:
    """Load drp_qa, if it is available

    drp_qa is optional: it is unavailable if it isn't set up (``DRP_QA_DIR``
    unset; the integration test script then skips its drp_qa steps) or can't be
    imported.

    Returns
    -------
    modules : `types.SimpleNamespace` or `None`
        drp_qa modules (see `importDrpQa`), or `None` if unavailable.
    reason : `str` or `None`
        Message explaining why drp_qa is unavailable, or `None` if available.
    """
    if not os.environ.get("DRP_QA_DIR"):
        return None, "drp_qa not available (DRP_QA_DIR is not set); setup drp_qa to enable these checks"
    try:
        return importDrpQa(), None
    except ImportError as exc:
        return None, (
            f"drp_qa not available ({type(exc).__name__}: {exc}); setup drp_qa to enable these checks"
        )


def readQaTable(
    context: Context, modules: Any, datasetType: str, visits: list[int], collections: list[str]
) -> Any | None:
    """Read a drp_qa table for some visits, restricted to our cameras

    Each data ID is read from the first of the ``collections`` that has it.
    Returns `None` if there are no datasets.
    """
    try:
        table = modules.readers.readMetrics(
            context.butler,
            visits,
            datasetType,
            collections=collections,
            instrument=context.instrumentName,
            log=lambda message: None,
        )
    except LookupError:
        return None
    if len(table) and "arm" in table and "spectrograph" in table:
        cameras = table["arm"].astype(str) + table["spectrograph"].astype(int).astype(str)
        table = table[cameras.isin(context.cameras)].reset_index(drop=True)
    return table


def _sanitize(value: Any) -> str:
    """Make a value safe for use as a component of a metric name"""
    return re.sub(r"[^A-Za-z0-9_+-]+", "_", str(value)).strip("_")


@register("drpQa", "gate")
def checkGate(context: Context) -> Iterator[Result]:
    """Judge the drp_qa image-quality and line-residual metrics

    One result per image (visit and camera) of each per-exposure drp_qa step
    (`EXPOSURE_QA_STEPS`), using drp_qa's ``gate``. Each step is judged on
    its own outputs, so a visit reduced by more than one step is judged for
    each reduction. Images that drp_qa can't judge (``UNKNOWN``) are skipped.
    """
    modules, reason = loadDrpQa()
    if modules is None:
        yield Result(Status.SKIP, reason)
        return
    for step, qaStep in EXPOSURE_QA_STEPS.items():
        if not context.stepRan(step):
            yield Result(Status.SKIP, f"Step {step!r} is not in the manifest", name=qaStep)
            continue
        visits = context.stepVisits(step)
        if not visits:
            yield Result(Status.SKIP, f"No visits for {qaStep}", name=qaStep)
            continue
        collection = context.collection(qaStep)
        if not context.collectionExists(collection):
            yield Result(
                Status.FAIL, f"Collection {collection} not found: step {qaStep!r} not run?", name=qaStep
            )
            continue
        tables = {
            name: readQaTable(context, modules, name, visits, [collection])
            for name in ("iqQaMetrics", "dmLineResidualMetrics")
        }
        missing = [name for name, table in tables.items() if table is None]
        if missing:
            yield Result(Status.FAIL, f"No {' or '.join(missing)} in {collection}", name=qaStep)
            if len(missing) == len(tables):
                continue
        iq = tables.get("iqQaMetrics")
        lines = tables.get("dmLineResidualMetrics")

        verdicts = modules.gate.gate(iq=iq, lines=lines, normalValues=None)
        for row in verdicts.itertuples(index=False):
            camera = f"{row.arm}{int(row.spectrograph)}"
            status = QA_STATUS.get(str(row.qaStatus), Status.SKIP)
            reason = str(row.qaReason) if row.qaReason else ""
            message = f"{qaStep} {int(row.visit)} {camera} ({row.frameType}): drp_qa {row.qaStatus}"
            if row.qaDecidedBy:
                message += f" by {row.qaDecidedBy}"
            if reason:
                message += f": {reason}"
            yield Result(status, message, name=f"{qaStep}.{int(row.visit)}.{camera}")

        # Record every measurement as a metric
        judged = modules.gate.judge(modules.gate.measurements(iq, lines), None)
        for row in judged.itertuples(index=False):
            components = [
                "drpQa",
                qaStep,
                str(int(row.visit)),
                f"{row.arm}{int(row.spectrograph)}",
                row.check,
                row.metric,
            ]
            if row.part not in (None, "") and not (isinstance(row.part, float) and np.isnan(row.part)):
                components.append(_sanitize(row.part))
            context.addMetric(".".join(components), row.value)


@register("drpQa", "reductionStats")
def checkReductionStats(context: Context) -> Iterator[Result]:
    """Check that every science image was fully reduced, per drp_qa

    ``reductionStage`` must be 2 (reduceExposure ran) for every science
    visit and camera.
    """
    modules, reason = loadDrpQa()
    if modules is None:
        yield Result(Status.SKIP, reason)
        return
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    qaStep = EXPOSURE_QA_STEPS["science"]
    collection = context.collection(qaStep)
    if not context.collectionExists(collection):
        yield Result(Status.FAIL, f"Collection {collection} not found: step {qaStep!r} not run?")
        return
    table = readQaTable(context, modules, "reductionStats", visits, [collection])
    if table is None:
        yield Result(Status.FAIL, f"No reductionStats in {collection}")
        return
    for visit in visits:
        for camera in context.stepCameras("science"):
            if visit not in context.visits("science", camera):
                continue  # Cameras may have different visits
            select = (table["visit"] == visit) & (table["arm"] == camera[0])
            select &= table["spectrograph"].astype(int) == int(camera[1:])
            rows = table[select]
            stage = rows[rows["metric"] == "reductionStage"]["value"]
            value = float(stage.iloc[0]) if len(stage) else float("nan")
            name = f"{visit}.{camera}"
            if not len(stage):
                yield Result(Status.FAIL, f"{visit} {camera}: no reductionStage in reductionStats", name=name)
            elif value != 2:
                yield Result(
                    Status.FAIL, f"{visit} {camera}: reductionStage = {value:g} (expected 2)", name=name
                )
            else:
                yield Result(Status.PASS, f"{visit} {camera}: fully reduced", name=name)
            for metric in REDUCTION_STATS_METRICS:
                values = rows[rows["metric"] == metric]["value"]
                if len(values):
                    context.addMetric(f"drpQa.reductionStats.{visit}.{camera}.{metric}", values.iloc[0])


@register("drpQa", "fiberProfiles")
def checkFiberProfilesQa(context: Context) -> Iterator[Result]:
    """Check the fiberProfiles calibration with drp_qa's fiberProfilesQa

    A camera with a profile whose wing excess is over drp_qa's FAIL limit only
    ``WARN``s: even production calibrations exceed it on several detectors.
    Profiles over drp_qa's WARN limit are common (every camera of the first
    weekly run had a few, up to 0.035 for n), so they are only counted; the
    maximum is a metric, for regression.
    """
    modules, reason = loadDrpQa()
    if modules is None:
        yield Result(Status.SKIP, reason)
        return
    if modules.calibProfiles is None or modules.registry is None:
        yield Result(Status.SKIP, "drp_qa comparison/registry modules not available")
        return
    # The script measures the fiberProfiles with the first science visit, unless the manifest has a
    # fiberProfilesQa step
    visits = context.visits("fiberProfilesQa" if context.hasStep("fiberProfilesQa") else "science")
    if not visits:
        yield Result(Status.SKIP, "No visits for fiberProfilesQa")
        return
    collections = [context.collection("fiberProfilesQa")]
    existing = [collection for collection in collections if context.collectionExists(collection)]
    fibers = metrics = None
    if existing:
        metrics = readQaTable(context, modules, "fiberProfilesQaMetrics", visits, existing)
        fibers = readQaTable(context, modules, "fiberProfilesQaFibers", visits, existing)
    if metrics is None or fibers is None:
        yield Result(Status.SKIP, f"No fiberProfilesQa outputs in {', '.join(collections)}")
        return
    limits = modules.registry.PROFILE_LIMITS["wingExcess"]
    table = modules.calibProfiles.detectorTable(fibers, metrics, limit=limits.warn)
    table = table.drop_duplicates("detector")
    measured = fibers
    if "replaced" in fibers:
        measured = fibers[~fibers["replaced"].astype(bool)]
    measuredCameras = measured["arm"].astype(str) + measured["spectrograph"].astype(int).astype(str)
    for row in table.to_dict("records"):
        camera = str(row["detector"])
        for metric in ("nProfiles", "nMissing", "medProfileFwhm", "medWingFrac"):
            if metric in row:
                context.addMetric(f"drpQa.fiberProfiles.{camera}.{metric}", row[metric])
        excess = measured["wingExcess"][measuredCameras == camera].to_numpy(dtype=float)
        excess = excess[np.isfinite(excess)]
        if not len(excess):
            yield Result(Status.SKIP, f"fiberProfiles {camera}: no wing excess measured", name=camera)
            continue
        maxExcess = float(np.max(excess))
        context.addMetric(f"drpQa.fiberProfiles.{camera}.maxWingExcess", maxExcess)
        numOver = int(np.sum(excess > limits.warn))
        numFail = int(np.sum(excess > limits.fail))
        status = Status.WARN if numFail > 0 else Status.PASS
        message = (
            f"fiberProfiles {camera}: max wing excess {maxExcess:.3f}; measured profiles over "
            f"drp_qa warn {limits.warn:g}: {numOver}, over fail {limits.fail:g}: {numFail} "
            "(WARN if any over fail)"
        )
        yield Result(status, message, name=camera)


def mtpGroups(fiberId: Any) -> list[str]:
    """Return the MTP ferrule of each fiber (``"?"`` where there's no mapping)

    As drp_qa's ``butlerQueries._mtpGroups``.
    """
    from pfs.utils.fiberids import FiberIds

    groups = []
    for mtpId, _holes, _cobra in FiberIds().fiberIdToMTP(np.asarray(fiberId, dtype=int)):
        mtpId = str(mtpId)
        groups.append(mtpId if (mtpId and "None" not in mtpId) else "?")
    return groups


@register("drpQa", "slitOffsets")
def checkSlitOffsets(context: Context) -> Iterator[Result]:
    """Check the slit offsets of the certified detectorMap

    A fiber with a bad PSF gets a biased slit offset when the detectorMap is
    built, which then applies to every reduction. As drp_qa's ``calib
    detectorMaps report``, we detrend the offsets within each MTP ferrule, flag
    the outliers (drp_qa's ``flagOutliers``), and count them per camera.
    """
    modules, reason = loadDrpQa()
    if modules is None:
        yield Result(Status.SKIP, reason)
        return
    if modules.slitOffsets is None:
        yield Result(Status.SKIP, "drp_qa slit offset module not available")
        return
    if not context.hasStep("detectorMap"):
        yield Result(Status.SKIP, "No detectorMap step in manifest")
        return
    for camera in context.stepCameras("detectorMap"):
        arm, spectrograph = camera[0], int(camera[1:])
        threshold = context.threshold("slitOffsetOutliers", SLIT_OFFSET_OUTLIERS, arm=arm)
        refs = context.query(
            "detectorMap_calib", context.calib, findFirst=False, arm=arm, spectrograph=spectrograph
        )
        if not refs:
            yield Result(Status.FAIL, f"No detectorMap_calib certified for {camera}", name=camera)
            continue
        if len(refs) > 1:
            yield Result(
                Status.FAIL, f"{len(refs)} detectorMap_calib certified for {camera}: which?", name=camera
            )
            continue
        detectorMap = context.get(refs[0])
        fiberId = np.asarray(detectorMap.fiberId, dtype=int)
        groups = np.asarray(mtpGroups(fiberId))
        residuals = modules.slitOffsets.slitOffsetResiduals(
            fiberId,
            detectorMap.getSpatialOffsets(),
            detectorMap.getSpectralOffsets(),
            groups,
            select=groups != "?",
        )
        flagged = modules.slitOffsets.flagOutliers(residuals)
        summary = modules.slitOffsets.offsetSummary(flagged)
        for key in (
            "nSlitOffsetOutliers",
            "maxSpatialResid",
            "maxSpectralResid",
            "spatialScale",
            "spectralScale",
        ):
            context.addMetric(f"drpQa.slitOffsets.{camera}.{key}", summary[key])
        number = summary["nSlitOffsetOutliers"]
        message = threshold.describe(number, f"detectorMap {camera} slit offset outliers")
        if number:
            outliers = flagged[flagged["outlier"]]["fiberId"].astype(int).tolist()
            message += f": fiberId {', '.join(str(ff) for ff in outliers[:10])}"
            if len(outliers) > 10:
                message += ", ..."
        message += (
            f"; robust scale spatial {summary['spatialScale']:.3g}, "
            f"spectral {summary['spectralScale']:.3g} pix"
        )
        yield Result(threshold.status(number), message, name=camera)
