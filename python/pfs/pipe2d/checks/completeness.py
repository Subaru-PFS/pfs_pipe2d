"""Completeness checks: were all the expected products made?

These check that the calibrations built by the test are certified, that each
step wrote its products for every expected visit and camera, and that the
science products contain (nearly) every fiber/target in the pfsConfig.
"""

from dataclasses import dataclass
from typing import Any, Iterable, Iterator

from . import drpQa
from .core import EXPOSURE_QA_DATASETS, EXPOSURE_QA_STEPS, Context, Result, Status, Threshold, cameraOf, register
from .spectra import selectTargets, targetKeys

__all__ = ("Expected", "EXPECTED", "CALIBS")

CALIBS = {
    "bias": "camera",
    "dark": "camera",
    "fiberFlat": "camera",
    "detectorMap_bootstrap": "camera",
    "detectorMap_calib": "camera",
    "fiberProfiles": "camera",
    "fiberNorms_calib": "arm",
    "imagePsf": "camera",
}
"""Calibrations that must be certified, and their granularity"""

CALIB_STEPS = {"imagePsf": "imagePsf"}
"""Calibrations that are only expected if the manifest has a step"""


@dataclass(frozen=True)
class Expected:
    """A product expected from a step

    Parameters
    ----------
    step : `str`
        Step name; the products are in collection ``<rerun>/<step>``.
    datasetType : `str`
        Dataset type name.
    per : `str`
        Granularity: ``camera``, ``arm``, ``visit``, ``visitCamera`` or
        ``any`` (at least one dataset).
    visits : `str`, optional
        Source of the expected visits: a manifest step name, or ``observing``
        (see `Context.observingVisits`). Defaults to ``step``.
    """

    step: str
    datasetType: str
    per: str
    visits: str | None = None


EXPECTED = (
    Expected("bias", "bias", "camera"),
    Expected("dark", "dark", "camera"),
    Expected("imagePsf", "imagePsf_candidate", "camera"),
    Expected("detectorMap", "centroids", "visitCamera"),
    Expected("detectorMap", "detectorMap_candidate", "camera"),
    Expected("detectorMap", "detectorMapLines", "camera"),
    Expected("fiberProfiles", "fiberProfiles", "camera"),
    Expected("fiberNorms", "pfsArm", "visitCamera"),
    Expected("fiberNorms", "fiberNorms_calib", "arm"),
    Expected("observing", "pfsArm", "visitCamera", "observing"),
    Expected("observing", "pfsMerged", "visit", "observing"),
    Expected("science", "pfsArm", "visitCamera"),
    Expected("science", "pfsArmLsf", "visitCamera"),
    Expected("science", "pfsMerged", "visit"),
    Expected("science", "pfsMergedLsf", "visit"),
    Expected("science", "pfsFluxReference", "visit"),
    Expected("science", "fluxCal", "visit"),
    Expected("science", "pfsCalibrated", "visit"),
    Expected("science", "pfsCalibratedLsf", "visit"),
    Expected("science", "pfsCoadd", "any"),
    Expected("science", "pfsCoaddLsf", "any"),
    # drp_qa: fiberProfilesQa measures the certified fiberProfiles (for one visit)
    Expected("fiberProfilesQa", "fiberProfilesQaMetrics", "camera", "fiberProfiles"),
    Expected("fiberProfilesQa", "fiberProfilesQaFibers", "camera", "fiberProfiles"),
    # drp_qa: each *Qa step measures the exposures reduced by a step
    *(
        Expected(qaStep, datasetType, "visitCamera", step)
        for step, qaStep in EXPOSURE_QA_STEPS.items()
        for datasetType in EXPOSURE_QA_DATASETS
    ),
)
"""Products expected from each step

drp_qa's tasks catch errors, log them and write nothing while the quantum
still succeeds, so the existence of the drp_qa outputs must be checked here.
"""

COVERAGE_THRESHOLD = Threshold(warn=0.99, fail=0.95, higherIsWorse=False)
"""Fraction of expected fibers/targets present in the science products

INITIAL VALUE: to be tuned after the first server run.
"""

MAX_LISTED = 10
"""Maximum number of missing items to list in a message"""


def _format(items: Iterable[Any]) -> str:
    """Format a list of missing items for a message"""
    items = sorted(items)
    text = ", ".join(str(item) for item in items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        text += f", ... ({len(items)} total)"
    return text


def _expectedVisits(context: Context, expected: Expected) -> list[int]:
    """Return the visits expected for a product"""
    source = expected.visits or expected.step
    if source == "observing":
        return context.observingVisits()
    return context.visits(source)


def _keyOf(dataId: Any, per: str) -> Any:
    """Return the key of a data ID at the appropriate granularity"""
    if per == "camera":
        return cameraOf(dataId)
    if per == "arm":
        return str(dataId["arm"])
    if per == "visit":
        return int(dataId["visit"])
    if per == "visitCamera":
        return (int(dataId["visit"]), cameraOf(dataId))
    return "any"


@register("completeness", "calibs")
def checkCalibs(context: Context) -> Iterator[Result]:
    """Check that every calibration built by the test is certified"""
    if not context.collectionExists(context.calib):
        yield Result(Status.FAIL, f"Calibration collection {context.calib} not found")
        return
    for datasetType, per in CALIBS.items():
        step = CALIB_STEPS.get(datasetType)
        if step is not None and not context.hasStep(step):
            yield Result(Status.SKIP, f"Step {step!r} is not in the manifest", name=datasetType)
            continue
        refs = context.query(datasetType, context.calib, findFirst=False)
        found = {_keyOf(ref.dataId, per) for ref in refs}
        cameras = context.stepCameras(step) if step is not None else context.cameras
        expected = set(cameras if per == "camera" else (camera[0] for camera in cameras))
        missing = expected - found
        if missing:
            yield Result(
                Status.FAIL,
                f"{datasetType} not certified in {context.calib} for {_format(missing)}",
                name=datasetType,
                details=dict(missing=sorted(missing)),
            )
        else:
            yield Result(Status.PASS, f"{datasetType} certified for {_format(expected)}", name=datasetType)


@register("completeness", "products")
def checkProducts(context: Context) -> Iterator[Result]:
    """Check that each step wrote all its expected products

    The drp_qa products are skipped if drp_qa isn't available (it is optional,
    and the integration test script skips its drp_qa steps without it).
    """
    missingSteps: set[str] = set()
    drpQaUnavailable: str | None = None  # Reason drp_qa is unavailable ("" if available)
    for expected in EXPECTED:
        name = f"{expected.step}.{expected.datasetType}"
        source = expected.visits or expected.step
        if source != "observing" and not context.hasStep(source):
            yield Result(Status.SKIP, f"Step {source!r} is not in the manifest", name=name)
            continue
        isQa = expected.step.endswith("Qa")
        if isQa and drpQaUnavailable is None:
            drpQaUnavailable = drpQa.loadDrpQa()[1] or ""
        if isQa and drpQaUnavailable:
            yield Result(Status.SKIP, drpQaUnavailable, name=name)
            continue
        if expected.step in missingSteps:
            continue
        collection = context.collection(expected.step)
        if not context.collectionExists(collection):
            missingSteps.add(expected.step)
            yield Result(
                Status.FAIL,
                f"Collection {collection} not found: step {expected.step!r} not run?",
                name=expected.step,
            )
            continue

        constraints: dict[str, Any] = {}
        cameras = context.stepCameras(expected.visits or expected.step)
        if expected.per in ("visit", "visitCamera"):
            visits = _expectedVisits(context, expected)
            if not visits:
                yield Result(Status.SKIP, "No visits expected", name=name)
                continue
            constraints["visit"] = visits
        refs = context.queryStep(expected.datasetType, expected.step, **constraints)
        found = {_keyOf(ref.dataId, expected.per) for ref in refs}
        if expected.per == "camera":
            want = set(cameras)
        elif expected.per == "arm":
            want = {camera[0] for camera in cameras}
        elif expected.per == "visit":
            want = set(constraints["visit"])
        elif expected.per == "visitCamera":
            source = expected.visits or expected.step
            if source == "observing":
                want = {(visit, camera) for visit in constraints["visit"] for camera in cameras}
            else:  # The manifest may have different visits for each camera (cameraVisits)
                want = {
                    (visit, camera)
                    for camera in cameras
                    for visit in context.manifest.visits(source, camera)
                }
        else:
            want = {"any"}
        missing = want - found
        context.addMetric(f"completeness.{name}.count", len(refs))
        if missing:
            what = "no datasets" if expected.per == "any" else f"missing {_format(missing)}"
            yield Result(
                Status.FAIL,
                f"{expected.datasetType} in {collection}: {what}",
                name=name,
                details=dict(missing=[str(mm) for mm in sorted(missing, key=str)], found=len(refs)),
            )
        else:
            yield Result(Status.PASS, f"{len(refs)} {expected.datasetType} datasets", name=name)


def _coverageResult(context: Context, name: str, label: str, found: int, wanted: int) -> Result:
    """Return a result for the coverage of fibers/targets"""
    threshold = context.threshold("coverage", COVERAGE_THRESHOLD)
    fraction = found / wanted if wanted > 0 else float("nan")
    context.addMetric(f"completeness.coverage.{name}", fraction)
    if wanted == 0:
        return Result(Status.FAIL, f"{label}: no targets expected from pfsConfig", name=name)
    status = threshold.status(fraction)
    message = threshold.describe(fraction, f"{label}: {found}/{wanted} present; fraction")
    return Result(status, message, name=name, details=dict(found=found, wanted=wanted))


@register("completeness", "coverage")
def checkCoverage(context: Context) -> Iterator[Result]:
    """Check that the science products contain the targets in the pfsConfig

    The fibers considered are GOOD fibers on SCIENCE, SKY and FLUXSTD targets
    in the spectrographs processed.
    """
    visits = context.visits("science")
    if not visits:
        yield Result(Status.SKIP, "No science visits in manifest")
        return
    collection = context.collection("science")
    allTargets: set[tuple[int, int]] = set()
    for visit in visits:
        pfsConfig = context.pfsConfig(visit)
        select = selectTargets(pfsConfig, context.spectrographs)
        fiberIds = set(int(ff) for ff in pfsConfig.fiberId[select])
        targets = targetKeys(pfsConfig, select)
        allTargets |= targets

        refs = context.queryStep("pfsMerged", "science", visit=visit)
        if refs:
            merged = context.get(refs[0])
            present = fiberIds & set(int(ff) for ff in merged.fiberId)
            yield _coverageResult(
                context, f"pfsMerged.{visit}", f"pfsMerged {visit} fibers", len(present), len(fiberIds)
            )
        else:
            yield Result(
                Status.FAIL, f"No pfsMerged for visit {visit} in {collection}", name=f"pfsMerged.{visit}"
            )

        refs = context.queryStep("pfsCalibrated", "science", visit=visit)
        if refs:
            calibrated = context.get(refs[0])
            have = {(int(target.catId), int(target.objId)) for target in calibrated}
            yield _coverageResult(
                context,
                f"pfsCalibrated.{visit}",
                f"pfsCalibrated {visit} targets",
                len(targets & have),
                len(targets),
            )
        else:
            yield Result(
                Status.FAIL,
                f"No pfsCalibrated for visit {visit} in {collection}",
                name=f"pfsCalibrated.{visit}",
            )

    refs = context.queryStep("pfsCoadd", "science")
    if not refs:
        yield Result(Status.FAIL, f"No pfsCoadd in {collection}", name="pfsCoadd")
        return
    have = set()
    for ref in refs:
        have |= {(int(target.catId), int(target.objId)) for target in context.get(ref)}
    yield _coverageResult(context, "pfsCoadd", "pfsCoadd targets", len(allTargets & have), len(allTargets))
