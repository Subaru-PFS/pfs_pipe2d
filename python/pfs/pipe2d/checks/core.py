"""Core of the integration-test checks: results, thresholds, context, registry

A check is a function that takes a `Context` and yields `Result`s. Checks are
registered with the `register` decorator, which records the tier they belong
to. `runChecks` runs the registered checks, converting any exception raised by
a check into a ``FAIL`` result so that one broken check never prevents the
others from running or the outputs from being written.

The `Context` provides read-only access to the Butler (with dataset queries
that return nothing rather than raise when a dataset type or collection is
missing), the manifest, check settings and threshold overrides, and collects
the metrics that are written to ``metrics.json``.
"""

import enum
import fnmatch
import math
import re
import traceback
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

__all__ = (
    "EXPOSURE_QA_DATASETS",
    "EXPOSURE_QA_STEPS",
    "Status",
    "Result",
    "Threshold",
    "CheckFunction",
    "Registration",
    "REGISTRY",
    "TIERS",
    "register",
    "Context",
    "runChecks",
    "worstStatus",
    "cameraOf",
    "isFinite",
)


class Status(str, enum.Enum):
    """Status of a check result"""

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"  # Couldn't evaluate (e.g., no baseline, optional package)


STATUS_SEVERITY = {Status.PASS: 0, Status.SKIP: 1, Status.WARN: 2, Status.FAIL: 3}
"""Severity of each status, for determining the worst"""

EXPOSURE_QA_STEPS = {
    "detectorMap": "detectorMapQa",
    "fiberNorms": "fiberNormsQa",
    "observing": "observingQa",
    "science": "scienceQa",
}
"""Steps that run drp_qa on the exposures reduced by a step: step --> qa step

Each qa step's outputs are judged separately: a visit reduced by more than one
step (e.g., the fiberNorms quartz, also reduced by the ``observing`` step) is
measured and judged for each reduction.
"""

EXPOSURE_QA_DATASETS = ("iqQaMetrics", "dmLineResidualMetrics", "reductionStats")
"""drp_qa products of each per-exposure qa step"""

TIERS = ("completeness", "sanity", "calibQuality", "drpQa", "performance", "regression")
"""Tiers of checks, in the order in which they are run

Regression must be last, as it compares the metrics from the other tiers.
"""


def worstStatus(statuses: Iterable[Status]) -> Status:
    """Return the worst status

    ``SKIP`` doesn't make the result worse than ``PASS``: it is only returned
    if every status is ``SKIP``.

    Parameters
    ----------
    statuses : iterable of `Status`
        Statuses to consider.

    Returns
    -------
    worst : `Status`
        Worst status; ``PASS`` if there are none.
    """
    statuses = list(statuses)
    judged = [status for status in statuses if status != Status.SKIP]
    if not judged:
        return Status.SKIP if statuses else Status.PASS
    return max(judged, key=lambda status: STATUS_SEVERITY[status])


def isFinite(value: Any) -> bool:
    """Return whether a value is a finite number"""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


@dataclass
class Result:
    """Result of a check

    Parameters
    ----------
    status : `Status`
        Outcome.
    message : `str`
        Short human-readable explanation.
    name : `str`, optional
        Name of the result within the check (e.g., ``"155085.b1"``), for
        checks that yield several results.
    details : `dict`, optional
        Additional JSON-serializable information.
    """

    status: Status
    message: str = ""
    name: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    tier: str = ""
    check: str = ""
    duration: float = 0.0

    @property
    def id(self) -> str:
        """Full identifier: ``tier.check[.name]``"""
        components = [self.tier, self.check] + ([self.name] if self.name else [])
        return ".".join(components)

    def toDict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation"""
        return dict(
            id=self.id,
            tier=self.tier,
            check=self.check,
            name=self.name,
            status=self.status.value,
            message=self.message,
            details=self.details,
            duration=round(self.duration, 3),
        )


@dataclass(frozen=True)
class Threshold:
    """Limits for a measured value

    Parameters
    ----------
    warn : `float`
        Value beyond which the result is ``WARN``.
    fail : `float`
        Value beyond which the result is ``FAIL``.
    higherIsWorse : `bool`
        Whether higher values are worse (otherwise lower values are worse).
    unit : `str`
        Unit, for messages.
    """

    warn: float
    fail: float
    higherIsWorse: bool = True
    unit: str = ""

    def status(self, value: Any) -> Status:
        """Return the status for a value; non-finite values ``FAIL``"""
        if not isFinite(value):
            return Status.FAIL
        value = float(value)
        if self.higherIsWorse:
            if value > self.fail:
                return Status.FAIL
            if value > self.warn:
                return Status.WARN
            return Status.PASS
        if value < self.fail:
            return Status.FAIL
        if value < self.warn:
            return Status.WARN
        return Status.PASS

    def describe(self, value: Any, label: str, precision: int = 3) -> str:
        """Return a description of a value with respect to the limits"""
        unit = f" {self.unit}" if self.unit else ""
        comparison = ">" if self.higherIsWorse else "<"
        text = f"{value:.{precision}g}" if isFinite(value) else str(value)
        return f"{label} = {text}{unit} (warn {comparison} {self.warn:g}, fail {comparison} {self.fail:g})"

    def override(self, values: Mapping[str, Any] | None) -> "Threshold":
        """Return a copy with ``warn``/``fail`` overridden from a mapping"""
        if not values:
            return self
        return Threshold(
            warn=float(values.get("warn", self.warn)),
            fail=float(values.get("fail", self.fail)),
            higherIsWorse=self.higherIsWorse,
            unit=self.unit,
        )


CheckFunction = Callable[["Context"], Iterable[Result]]
"""Signature of a check function"""


@dataclass
class Registration:
    """A registered check

    Parameters
    ----------
    tier : `str`
        Tier to which the check belongs.
    name : `str`
        Name of the check.
    function : callable
        Check function.
    needsButler : `bool`
        Whether the check needs a Butler.
    """

    tier: str
    name: str
    function: CheckFunction
    needsButler: bool = True

    @property
    def id(self) -> str:
        return f"{self.tier}.{self.name}"


REGISTRY: list[Registration] = []
"""Registered checks, in order of registration"""


def register(tier: str, name: str, needsButler: bool = True) -> Callable[[CheckFunction], CheckFunction]:
    """Decorator to register a check function

    Parameters
    ----------
    tier : `str`
        Tier to which the check belongs; must be one of `TIERS`.
    name : `str`
        Name of the check; must be unique within the tier.
    needsButler : `bool`, optional
        Whether the check needs a Butler; if the Butler can't be constructed,
        such checks are reported as ``FAIL`` without being run.
    """
    if tier not in TIERS:
        raise ValueError(f"Unknown tier {tier!r}; expected one of {TIERS}")

    def decorator(function: CheckFunction) -> CheckFunction:
        registration = Registration(tier, name, function, needsButler)
        if any(other.id == registration.id for other in REGISTRY):
            raise RuntimeError(f"Check {registration.id} is registered twice")
        REGISTRY.append(registration)
        return function

    return decorator


def cameraOf(dataId: Mapping[str, Any]) -> str:
    """Return the camera name (e.g., ``b1``) for a data ID"""
    return f"{dataId['arm']}{dataId['spectrograph']}"


def _missingExceptions() -> tuple[type[BaseException], ...]:
    """Return the exception types raised by the Butler for missing things"""
    try:
        from lsst.daf.butler import MissingCollectionError, MissingDatasetTypeError
    except ImportError:  # pragma: no cover: always available in the stack
        return (LookupError,)
    return (MissingCollectionError, MissingDatasetTypeError)


ARMS = ("b", "r", "m", "n")
"""Arms of the spectrographs, as used for per-arm threshold overrides"""

THRESHOLD_KEYS = ("warn", "fail")
"""Keys of a threshold override"""

CROSS_ARM_THRESHOLDS = frozenset(
    ("goodSpectra", "badPixels", "zeroSpectra", "skyResidual", "coverage", "fluxStandards")
)
"""Thresholds that are evaluated on products combining arms (e.g., pfsMerged)

These don't accept per-arm overrides. The others are evaluated per camera, and
accept them.
"""


def _checkThresholdOverride(name: str, values: Any) -> None:
    """Check a threshold override from the manifest

    Parameters
    ----------
    name : `str`
        Name of the threshold.
    values : `object`
        Override from ``checks.thresholds.<name>``: a mapping with ``warn``
        and/or ``fail``, and/or per-arm mappings with ``warn`` and/or
        ``fail``.

    Raises
    ------
    ValueError
        If the override is not valid.
    """
    what = f"checks.thresholds.{name}"
    if not isinstance(values, Mapping):
        raise ValueError(f"{what} must be a mapping with warn/fail and/or arms; got {values!r}")
    unknown = set(values) - set(THRESHOLD_KEYS) - set(ARMS)
    if unknown:
        raise ValueError(
            f"{what} has unknown keys {sorted(str(key) for key in unknown)}: expected "
            f"{', '.join(THRESHOLD_KEYS)} and/or arms ({', '.join(ARMS)})"
        )
    entries = [(what, values)]
    for arm in ARMS:
        if arm not in values:
            continue
        if name in CROSS_ARM_THRESHOLDS:
            raise ValueError(
                f"{what}.{arm}: {name} is evaluated on products combining arms, so it can't have "
                "per-arm overrides; use warn/fail"
            )
        entry = values[arm]
        if not isinstance(entry, Mapping):
            raise ValueError(f"{what}.{arm} must be a mapping with warn and/or fail; got {entry!r}")
        unknown = set(entry) - set(THRESHOLD_KEYS)
        if unknown:
            raise ValueError(
                f"{what}.{arm} has unknown keys {sorted(str(key) for key in unknown)}: expected "
                f"{' and/or '.join(THRESHOLD_KEYS)}"
            )
        entries.append((f"{what}.{arm}", entry))
    for label, entry in entries:
        for key in THRESHOLD_KEYS:
            if key in entry and (isinstance(entry[key], bool) or not isFinite(entry[key])):
                raise ValueError(f"{label}.{key} must be a number; got {entry[key]!r}")


TIMESTAMP_REGEX = re.compile(r"^\d{8}T\d{6}Z$")
"""Regular expression for the timestamp component of a pipetask output RUN"""


class Context:
    """Information and services for checks

    Parameters
    ----------
    manifest : `pfs.pipe2d.manifest.Manifest`
        Manifest of the test data.
    butler : `lsst.daf.butler.Butler` or `None`
        Butler for the repository (read-only), or `None` if unavailable.
    rerun : `str`
        Rerun name: the prefix of the output collections.
    calib : `str`, optional
        Calibration collection.
    timings : `str`, optional
        Path of the ``timings.tsv`` file written by the integration test.
    baseline : `str`, optional
        Path of the regression baseline file.
    cacheSize : `int`, optional
        Number of datasets to keep in the read cache.
    log : callable, optional
        Function for log messages.
    maxWallTime : `float`, optional
        Maximum total wall time (seconds); overrides ``checks.maxWallTime``
        in the manifest.
    """

    def __init__(
        self,
        manifest: Any,
        butler: Any,
        rerun: str,
        calib: str = "PFS/calib",
        timings: str | None = None,
        baseline: str | None = None,
        cacheSize: int = 3,
        log: Callable[[str], None] | None = None,
        maxWallTime: float | None = None,
    ):
        self.manifest = manifest
        self.butler = butler
        self.rerun = rerun
        self.calib = calib
        self.timings = timings
        self.baseline = baseline
        self._maxWallTime = maxWallTime
        self.metrics: dict[str, float] = {}
        self.log = log if log is not None else (lambda message: None)
        self._cache: OrderedDict[Any, Any] = OrderedDict()
        self._cacheSize = cacheSize

    # Manifest-derived information

    @property
    def instrumentName(self) -> str:
        """Short instrument name (e.g., ``PFS``)"""
        return self.manifest.instrumentName

    @property
    def cameras(self) -> list[str]:
        """Cameras being processed"""
        return list(self.manifest.cameras)

    @property
    def arms(self) -> list[str]:
        """Arms being processed"""
        return sorted(set(camera[0] for camera in self.cameras))

    @property
    def spectrographs(self) -> list[int]:
        """Spectrographs being processed"""
        return sorted(set(int(camera[1:]) for camera in self.cameras))

    @property
    def settings(self) -> Mapping[str, Any]:
        """The ``checks`` section of the manifest"""
        return self.manifest.checks or {}

    def setting(self, key: str, default: Any = None) -> Any:
        """Return a value from the ``checks`` section of the manifest"""
        return self.settings.get(key, default)

    @property
    def maxWallTime(self) -> float | None:
        """Maximum total wall time (seconds), or `None` if there's no limit

        The value given to the constructor (``--max-wall-time``) overrides
        ``checks.maxWallTime`` in the manifest.
        """
        if self._maxWallTime is not None:
            return float(self._maxWallTime)
        value = self.setting("maxWallTime")
        return float(value) if value is not None else None

    def validateThresholds(self) -> None:
        """Check the threshold overrides in the manifest

        Raises
        ------
        ValueError
            If ``checks.thresholds`` is not valid.
        """
        overrides = self.settings.get("thresholds") or {}
        if not isinstance(overrides, Mapping):
            raise ValueError(f"checks.thresholds must be a mapping; got {overrides!r}")
        for name, values in overrides.items():
            _checkThresholdOverride(name, values)

    def threshold(self, name: str, default: Threshold, arm: str | None = None) -> Threshold:
        """Return a threshold, with any override from the manifest

        Overrides are in ``checks.thresholds.<name>``, with keys ``warn``
        and/or ``fail`` that apply to all arms, and/or per-arm entries keyed
        by arm (e.g., ``n: {warn: 0.2, fail: 0.4}``) that override them for
        that arm. Per-arm overrides are not allowed for the thresholds in
        `CROSS_ARM_THRESHOLDS`, which are evaluated on products combining
        arms (pfsMerged, pfsCalibrated, pfsCoadd, flux calibration).

        Parameters
        ----------
        name : `str`
            Name of the threshold.
        default : `Threshold`
            Default threshold.
        arm : `str`, optional
            Arm (``b``, ``r``, ``m`` or ``n``) of the measurement, for
            per-arm overrides.

        Returns
        -------
        threshold : `Threshold`
            Threshold, with overrides applied.

        Raises
        ------
        ValueError
            If the override is not valid.
        """
        overrides = self.settings.get("thresholds") or {}
        if not isinstance(overrides, Mapping):
            raise ValueError(f"checks.thresholds must be a mapping; got {overrides!r}")
        values = overrides.get(name)
        if values is None:
            return default
        _checkThresholdOverride(name, values)
        threshold = default.override({key: values[key] for key in THRESHOLD_KEYS if key in values})
        if arm is not None and values.get(arm):
            threshold = threshold.override(values[arm])
        return threshold

    def hasStep(self, step: str) -> bool:
        """Return whether the manifest includes a step"""
        return step in self.manifest.steps

    def visits(self, step: str, camera: str | None = None) -> list[int]:
        """Return the visits for a step

        Parameters
        ----------
        step : `str`
            Name of step.
        camera : `str`, optional
            Camera for which to return the visits (default: the union over
            the step's cameras). Cameras may have different visits.

        Returns
        -------
        visits : `list` of `int`
            Sorted visits; empty if the step is absent from the manifest, or
            the camera isn't processed by the step.
        """
        if not self.hasStep(step):
            return []
        if camera is not None and camera not in self.manifest.stepCameras(step):
            return []
        return self.manifest.visits(step, camera)

    def stepCameras(self, step: str) -> list[str]:
        """Return the cameras for a step (default: all cameras)"""
        return self.manifest.stepCameras(step) if self.hasStep(step) else self.cameras

    def observingVisits(self, camera: str | None = None) -> list[int]:
        """Visits processed by the ``observing`` step

        As in ``pfs_integration_test.sh``: the visits of the ``observing``
        step in the manifest if present, otherwise those of the ``fiberNorms``
        step (the quartz) plus the first ``science`` visit.

        Parameters
        ----------
        camera : `str`, optional
            Camera for which to return the visits (default: the union over
            all cameras). Without an ``observing`` step, these are the
            camera's ``fiberNorms`` visits, plus the first ``science`` visit
            if the camera has it (the script processes that visit for all
            cameras, but there are only data for the cameras that have it).

        Returns
        -------
        visits : `list` of `int`
            Sorted visits.
        """
        if self.hasStep("observing"):
            return self.visits("observing", camera)
        science = self.visits("science")
        if camera is None:
            return sorted(set(self.visits("fiberNorms")) | set(science[:1]))
        first = set(science[:1]) & set(self.visits("science", camera))
        return sorted(set(self.visits("fiberNorms", camera)) | first)

    def stepVisits(self, step: str, camera: str | None = None) -> list[int]:
        """Visits processed by a step

        As `visits`, except that the ``observing`` step has a default (see
        `observingVisits`).
        """
        if step == "observing":
            return self.observingVisits(camera)
        return self.visits(step, camera)

    def visitCameras(self, step: str, visit: int) -> list[str]:
        """Return the cameras of a step that have a visit

        Parameters
        ----------
        step : `str`
            Name of step (``observing`` has a default: see
            `observingVisits`).
        visit : `int`
            Visit.

        Returns
        -------
        cameras : `list` of `str`
            The step's cameras that process the visit.
        """
        return [camera for camera in self.stepCameras(step) if visit in self.stepVisits(step, camera)]

    def stepRan(self, step: str) -> bool:
        """Is a step expected to have run?

        Every step in the manifest, plus the ``observing`` step, which has a
        default.
        """
        return step == "observing" or self.hasStep(step)

    def collection(self, step: str) -> str:
        """Return the output collection for a step"""
        return f"{self.rerun}/{step}"

    @property
    def rawCollection(self) -> str:
        """Collection with raw data"""
        return f"{self.instrumentName}/raw/sps"

    @property
    def pfsConfigCollection(self) -> str:
        """Collection with pfsConfig files"""
        return f"{self.instrumentName}/raw/pfsConfig"

    # Metrics

    def addMetric(self, name: str, value: Any) -> None:
        """Record a metric for ``metrics.json`` (and regression)

        Non-finite values are not recorded (they can't be compared), but the
        check reporting them should report a problem.
        """
        if isFinite(value):
            self.metrics[name] = float(value)

    # Butler access

    def _requireButler(self) -> Any:
        if self.butler is None:
            raise RuntimeError("No Butler available")
        return self.butler

    def collectionExists(self, name: str) -> bool:
        """Return whether a collection exists"""
        butler = self._requireButler()
        try:
            return bool(butler.collections.query(name))
        except _missingExceptions():
            return False

    def query(
        self,
        datasetType: str,
        collections: str | Sequence[str],
        findFirst: bool = True,
        runPrefix: str | None = None,
        **constraints: Any,
    ) -> list[Any]:
        """Query for datasets

        Missing dataset types or collections give an empty list rather than
        an exception.

        Parameters
        ----------
        datasetType : `str`
            Dataset type name.
        collections : `str` or sequence of `str`
            Collections to search.
        findFirst : `bool`, optional
            Return only the first dataset found for each data ID? This must
            be `False` for a calibration collection.
        runPrefix : `str`, optional
            Only return datasets whose RUN starts with this prefix (e.g., to
            exclude inputs of a chained output collection).
        **constraints
            Data ID constraints; values may be scalars or sequences. The
            instrument constraint is added automatically.

        Returns
        -------
        refs : `list` of `lsst.daf.butler.DatasetRef`
            Dataset references.
        """
        butler = self._requireButler()
        terms = ["instrument = instrumentName"]
        bind: dict[str, Any] = {"instrumentName": self.instrumentName}
        for key, value in constraints.items():
            values = (
                tuple(value) if isinstance(value, (list, tuple, set, frozenset, np.ndarray)) else (value,)
            )
            values = tuple(int(vv) if isinstance(vv, np.integer) else vv for vv in values)
            terms.append(f"{key} IN ({key}Values)")
            bind[f"{key}Values"] = values
        try:
            refs = butler.query_datasets(
                datasetType,
                collections=collections,
                find_first=findFirst,
                where=" AND ".join(terms),
                bind=bind,
                limit=None,
                explain=False,
            )
        except _missingExceptions():
            return []
        if runPrefix is not None:
            refs = [ref for ref in refs if ref.run == runPrefix or ref.run.startswith(runPrefix + "/")]
        return list(refs)

    def queryStep(self, datasetType: str, step: str, **constraints: Any) -> list[Any]:
        """Query for datasets written by a step

        Only datasets written into the step's own RUNs are returned, not
        those from its input collections.
        """
        collection = self.collection(step)
        return self.query(datasetType, collection, runPrefix=collection, **constraints)

    def get(self, ref: Any) -> Any:
        """Read a dataset, with caching

        Parameters
        ----------
        ref : `lsst.daf.butler.DatasetRef`
            Reference to the dataset.

        Returns
        -------
        dataset : `object`
            The dataset.
        """
        key = getattr(ref, "id", None) or id(ref)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        value = self._requireButler().get(ref)
        self._cache[key] = value
        while len(self._cache) > self._cacheSize:
            self._cache.popitem(last=False)
        return value

    def getOne(self, datasetType: str, collections: str | Sequence[str], **dataId: Any) -> Any:
        """Read the single dataset matching a data ID

        Raises
        ------
        LookupError
            If no dataset matches.
        """
        refs = self.query(datasetType, collections, **dataId)
        if not refs:
            raise LookupError(f"No {datasetType} found for {dataId} in {collections}")
        if len(refs) > 1:
            raise LookupError(f"Multiple {datasetType} found for {dataId} in {collections}: {len(refs)}")
        return self.get(refs[0])

    def pfsConfig(self, visit: int) -> Any:
        """Read the pfsConfig for a visit"""
        return self.getOne("pfsConfig", self.pfsConfigCollection, visit=visit)

    def clearCache(self) -> None:
        """Release cached datasets"""
        self._cache.clear()


def _summarizeException(exc: BaseException) -> tuple[str, str]:
    """Return a one-line summary and a short traceback for an exception"""
    summary = f"{type(exc).__name__}: {exc}".splitlines()[0] if str(exc) else type(exc).__name__
    lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    text = "".join(lines)
    if len(text) > 4000:
        text = "...\n" + text[-4000:]
    return summary, text


def runChecks(
    context: Context,
    tiers: Sequence[str] | None = None,
    pattern: str | None = None,
    registry: Sequence[Registration] | None = None,
) -> list[Result]:
    """Run checks

    Parameters
    ----------
    context : `Context`
        Context for the checks.
    tiers : sequence of `str`, optional
        Tiers to run (default: all).
    pattern : `str`, optional
        Glob for the check identifiers (``tier.name``) to run.
    registry : sequence of `Registration`, optional
        Checks to consider (default: all registered checks).

    Returns
    -------
    results : `list` of `Result`
        Results of the checks.
    """
    import time

    registry = REGISTRY if registry is None else registry
    tiers = TIERS if tiers is None else tiers
    selected = [reg for reg in registry if reg.tier in tiers]
    if pattern:
        selected = [reg for reg in selected if fnmatch.fnmatch(reg.id, pattern)]
    selected.sort(key=lambda reg: TIERS.index(reg.tier))

    results: list[Result] = []
    for registration in selected:
        start = time.monotonic()
        produced: list[Result] = []
        context.log(f"Running {registration.id}")
        if registration.needsButler and context.butler is None:
            produced.append(Result(Status.FAIL, "No Butler available; see setup failure"))
        else:
            try:
                for result in registration.function(context) or []:
                    produced.append(result)
            except Exception as exc:
                summary, text = _summarizeException(exc)
                produced.append(
                    Result(
                        Status.FAIL, f"Check raised {summary}", name="exception", details=dict(traceback=text)
                    )
                )
                context.log(f"{registration.id} raised {summary}")
        if not produced:
            produced.append(Result(Status.SKIP, "Check produced no results"))
        duration = time.monotonic() - start
        for result in produced:
            result.tier = registration.tier
            result.check = registration.name
            result.duration = duration / len(produced)
        results.extend(produced)
    return results
