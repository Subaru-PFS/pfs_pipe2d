"""Performance checks: wall time, CPU and memory

The wall time of each step comes from the ``timings.tsv`` file written by the
integration test script; per-task CPU time, maximum resident set size and wall
span come from the ``<label>_metadata`` datasets written by pipetask.

Exceeding the maximum wall time (``checks.maxWallTime`` in the manifest, or
``pfsPipe2dChecks.py run --max-wall-time``) or
the maximum resident set size (``checks.maxRssGB``) is a ``WARN``, never a
``FAIL``; so is a performance regression against the baseline (see
`pfs.pipe2d.checks.regression.defaultSeverity`).
"""

import datetime
import os
from dataclasses import dataclass, field
from typing import Any, Iterator

from .core import TIMESTAMP_REGEX, Context, Result, Status, isFinite, register

__all__ = ("StepTiming", "readTimings", "TaskStats", "quantumStats", "selectRuns")

SUCCESS = {"0", "ok", "success", "succeeded", "pass", "passed", "done"}
"""Values of the status column of ``timings.tsv`` indicating success"""

SKIPPED = {"skip", "skipped"}
"""Values of the status column of ``timings.tsv`` indicating a skipped step"""


@dataclass
class StepTiming:
    """Timing of a step of the integration test

    Parameters
    ----------
    step : `str`
        Name of step.
    start, end : `float`
        Start and end times (seconds since the epoch); ``end`` is NaN if the
        step didn't finish.
    status : `str`
        Status recorded by the script.
    """

    step: str
    start: float
    end: float
    status: str

    @property
    def wall(self) -> float:
        """Wall time (seconds)"""
        return self.end - self.start

    @property
    def succeeded(self) -> bool:
        """Did the step succeed?"""
        return self.status.strip().lower() in SUCCESS

    @property
    def skipped(self) -> bool:
        """Was the step skipped?"""
        return self.status.strip().lower() in SKIPPED


def readTimings(path: str) -> dict[str, StepTiming]:
    """Read ``timings.tsv``

    Each line is ``STEP<TAB>START_EPOCH<TAB>END_EPOCH<TAB>STATUS``. Lines that
    can't be parsed (e.g., a header) are ignored. If a step appears more than
    once (e.g., it was rerun), the last entry is used.

    Parameters
    ----------
    path : `str`
        Path of the file.

    Returns
    -------
    timings : `dict` [`str`: `StepTiming`]
        Timing for each step, in order of first appearance.
    """
    timings: dict[str, StepTiming] = {}
    with open(path) as fd:
        for line in fd:
            columns = line.rstrip("\n").split("\t")
            if len(columns) < 2 or not columns[0].strip() or columns[0].startswith("#"):
                continue
            try:
                start = float(columns[1])
            except ValueError:
                continue
            try:
                end = float(columns[2]) if len(columns) > 2 and columns[2].strip() else float("nan")
            except ValueError:
                end = float("nan")
            status = columns[3] if len(columns) > 3 else ""
            timings[columns[0].strip()] = StepTiming(columns[0].strip(), start, end, status)
    return timings


def _formatDuration(seconds: float) -> str:
    """Format a duration in seconds for humans"""
    if not isFinite(seconds):
        return "unknown"
    seconds = int(round(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{seconds:02d}s"
    if minutes:
        return f"{minutes}m{seconds:02d}s"
    return f"{seconds}s"


def totalWallTime(timings: dict[str, StepTiming]) -> float:
    """Return the total wall time of the steps (excluding ``checks``)

    Some steps run at the same time (in the background), so this is the
    length of the union of the steps' intervals, not the sum of their wall
    times. Gaps between the steps (e.g., between a failed run and its
    resumption) don't count.
    """
    intervals = sorted(
        (timing.start, timing.end)
        for name, timing in timings.items()
        if name != "checks" and isFinite(timing.wall)
    )
    total = 0.0
    current: tuple[float, float] | None = None
    for start, end in intervals:
        if current is not None and start <= current[1]:
            current = (current[0], max(current[1], end))
            continue
        if current is not None:
            total += current[1] - current[0]
        current = (start, end)
    if current is not None:
        total += current[1] - current[0]
    return total


@register("performance", "wallTime", needsButler=False)
def checkWallTime(context: Context) -> Iterator[Result]:
    """Check the wall time of each step and the total"""
    if not context.timings:
        yield Result(Status.SKIP, "No timings file specified")
        return
    if not os.path.exists(context.timings):
        yield Result(Status.WARN, f"Timings file {context.timings} not found")
        return
    timings = readTimings(context.timings)
    if not timings:
        yield Result(Status.WARN, f"No timings in {context.timings}")
        return
    for timing in timings.values():
        if timing.step == "checks":
            continue
        context.addMetric(f"perf.step.{timing.step}.wall", timing.wall)
        if not isFinite(timing.end):
            yield Result(
                Status.FAIL, f"Step {timing.step} didn't finish (status {timing.status!r})", name=timing.step
            )
        elif timing.skipped:
            # A step skips itself when it doesn't apply (e.g., nirCalibs without n cameras, or the
            # drp_qa steps without drp_qa); the completeness checks report any missing products.
            yield Result(Status.SKIP, f"Step {timing.step} was skipped", name=timing.step)
        elif not timing.succeeded:
            yield Result(
                Status.FAIL, f"Step {timing.step} failed (status {timing.status!r})", name=timing.step
            )

    total = totalWallTime(timings)
    context.addMetric("perf.total.wall", total)
    maxWallTime = context.maxWallTime
    breakdown = ", ".join(
        f"{timing.step} {_formatDuration(timing.wall)}"
        for timing in timings.values()
        if timing.step != "checks"
    )
    details = {timing.step: timing.wall for timing in timings.values() if isFinite(timing.wall)}
    if maxWallTime is not None and total > float(maxWallTime):
        yield Result(
            Status.WARN,
            f"Total wall time {_formatDuration(total)} exceeds {_formatDuration(float(maxWallTime))}: "
            f"{breakdown}",
            name="total",
            details=details,
        )
    else:
        limit = f" (limit {_formatDuration(float(maxWallTime))})" if maxWallTime is not None else ""
        yield Result(
            Status.PASS,
            f"Total wall time {_formatDuration(total)}{limit}: {breakdown}",
            name="total",
            details=details,
        )


@dataclass
class TaskStats:
    """Accumulated statistics for the quanta of a task

    Parameters
    ----------
    numQuanta : `int`
        Number of quanta.
    cpu : `float`
        Total CPU time (seconds).
    maxRss : `float`
        Maximum resident set size (bytes).
    start, end : `datetime.datetime` or `None`
        Earliest start and latest end.
    nodes : `set` of `str`
        Names of the nodes on which the quanta ran.
    """

    numQuanta: int = 0
    cpu: float = 0.0
    maxRss: float = 0.0
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None
    nodes: set[str] = field(default_factory=set)

    @property
    def span(self) -> float:
        """Wall-clock span from the first start to the last end (seconds)"""
        if self.start is None or self.end is None:
            return float("nan")
        return (self.end - self.start).total_seconds()

    def add(self, quantum: dict[str, Any]) -> None:
        """Accumulate the statistics for a quantum"""
        self.numQuanta += 1
        cpu = _difference(quantum.get("endCpuTime"), quantum.get("startCpuTime"))
        if isFinite(cpu):
            self.cpu += cpu
        rss = quantum.get("endMaxResidentSetSize")
        if isFinite(rss):
            self.maxRss = max(self.maxRss, float(rss))
        start = _parseTime(quantum.get("startUtc"))
        end = _parseTime(quantum.get("endUtc"))
        if start is not None:
            self.start = start if self.start is None else min(self.start, start)
        if end is not None:
            self.end = end if self.end is None else max(self.end, end)
        if quantum.get("nodeName"):
            self.nodes.add(str(quantum["nodeName"]))

    def merge(self, other: "TaskStats") -> None:
        """Merge in the statistics of another task"""
        self.numQuanta += other.numQuanta
        self.cpu += other.cpu
        self.maxRss = max(self.maxRss, other.maxRss)
        for attribute, function in (("start", min), ("end", max)):
            mine, theirs = getattr(self, attribute), getattr(other, attribute)
            values = [value for value in (mine, theirs) if value is not None]
            setattr(self, attribute, function(values) if values else None)
        self.nodes |= other.nodes


def _difference(end: Any, start: Any) -> float:
    """Return ``end - start``, or NaN if either isn't a number"""
    if isFinite(end) and isFinite(start):
        return float(end) - float(start)
    return float("nan")


def _parseTime(value: Any) -> datetime.datetime | None:
    """Parse an ISO-format time string"""
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def quantumStats(metadata: Any) -> dict[str, Any]:
    """Extract the ``quantum`` section of task metadata as a `dict`

    `lsst.pipe.base.TaskMetadata.to_dict` returns lists for numerical values;
    these are converted to scalars (the last element).
    """
    try:
        quantum = metadata["quantum"]
    except (KeyError, TypeError):
        return {}
    toDict = getattr(quantum, "to_dict", None)
    values = toDict() if toDict is not None else dict(quantum)
    return {
        key: (value[-1] if value else None) if isinstance(value, (list, tuple)) else value
        for key, value in values.items()
    }


NON_PIPETASK_STEPS = frozenset({"nirCalibs"})
"""Steps whose RUNs aren't written by pipetask, so have no task metadata

The ``nirCalibs`` step ingests files and runs ``makePfsCalibs.py``, whose
RUNs have timestamps like those of pipetask.
"""


def _stepOfRun(context: Context, run: str) -> str | None:
    """Return the step name of a pipetask output RUN, or `None`"""
    prefix = context.rerun + "/"
    if not run.startswith(prefix):
        return None
    components = run.removeprefix(prefix).split("/")
    if len(components) < 2 or not TIMESTAMP_REGEX.match(components[-1]):
        return None
    if components[0] in NON_PIPETASK_STEPS:
        return None
    return "/".join(components[:-1])


def _runTime(run: str) -> float:
    """Return the time of a pipetask output RUN (seconds since the epoch)

    This comes from the timestamp component of the RUN name (UTC).
    """
    stamp = datetime.datetime.strptime(run.split("/")[-1], "%Y%m%dT%H%M%SZ")
    return stamp.replace(tzinfo=datetime.timezone.utc).timestamp()


def selectRuns(runs: list[str], start: float | None = None) -> list[str]:
    """Select the pipetask output RUNs of the latest execution of a step

    A step may have several pipetask runs (e.g., the bootstrap step runs one
    per camera), so all the RUNs from the latest execution of the step are
    used.

    Parameters
    ----------
    runs : `list` [`str`]
        Pipetask output RUNs of a step.
    start : `float`, optional
        Start time (seconds since the epoch) of the latest execution of the
        step, from ``timings.tsv``. If not provided, all RUNs are used (the
        integration test script removes the outputs of a step before
        rerunning it).

    Returns
    -------
    selected : `list` [`str`]
        RUNs created at or after ``start`` (allowing 1 sec for the
        truncation of the timestamp); if there are none, the latest RUN.
    """
    runs = sorted(runs, key=_runTime)
    if start is None or not isFinite(start):
        return runs
    selected = [run for run in runs if _runTime(run) >= start - 1]
    return selected or runs[-1:]


@register("performance", "tasks")
def checkTasks(context: Context) -> Iterator[Result]:
    """Measure CPU time, memory and wall span per task from task metadata

    All the RUNs from the latest execution of each step are used (see
    `selectRuns`). The per-task statistics are reported in the details; only
    the per-step totals are recorded as metrics, as the statistics of small
    tasks are noisy. Set ``checks.taskMetadata`` to false in the manifest to
    disable (it reads one small dataset per quantum).
    """
    if not context.setting("taskMetadata", True):
        yield Result(Status.SKIP, "Disabled by checks.taskMetadata")
        return
    from lsst.daf.butler import CollectionType

    butler = context.butler
    runs = butler.collections.query(f"{context.rerun}/*", collection_types={CollectionType.RUN})
    runsByStep: dict[str, list[str]] = {}
    for run in runs:
        step = _stepOfRun(context, run)
        if step is not None:
            runsByStep.setdefault(step, []).append(run)
    if not runsByStep:
        yield Result(Status.WARN, f"No pipetask output runs found under {context.rerun}/")
        return
    timings: dict[str, StepTiming] = {}
    if context.timings and os.path.exists(context.timings):
        timings = readTimings(context.timings)
    datasetTypes = sorted(datasetType.name for datasetType in butler.registry.queryDatasetTypes("*_metadata"))
    maxRssGB = context.setting("maxRssGB")
    totalCpu = 0.0
    for step, stepRuns in sorted(runsByStep.items()):
        timing = timings.get(step.split("/")[0])  # e.g., bootstrap/b1 --> bootstrap
        selected = selectRuns(stepRuns, timing.start if timing is not None else None)
        stats: dict[str, TaskStats] = {}
        for run in selected:
            for datasetType in datasetTypes:
                label = datasetType[: -len("_metadata")]
                refs = context.query(datasetType, run)
                for ref in refs:
                    quantum = quantumStats(butler.get(ref))
                    if quantum:
                        stats.setdefault(label, TaskStats()).add(quantum)
        if not stats:
            yield Result(Status.WARN, f"No task metadata in {', '.join(selected)}", name=step)
            continue
        stepStats = TaskStats()
        for taskStats in stats.values():
            stepStats.merge(taskStats)
        totalCpu += stepStats.cpu
        context.addMetric(f"perf.task.{step}.cpu", stepStats.cpu)
        context.addMetric(f"perf.task.{step}.maxRssMB", stepStats.maxRss / 1024**2)
        details = {
            label: dict(
                numQuanta=taskStats.numQuanta,
                cpu=round(taskStats.cpu, 1),
                maxRssMB=round(taskStats.maxRss / 1024**2, 1),
                span=round(taskStats.span, 1) if isFinite(taskStats.span) else None,
            )
            for label, taskStats in sorted(stats.items())
        }
        heaviest = max(stats.items(), key=lambda item: item[1].cpu)
        message = (
            f"{step}: {stepStats.numQuanta} quanta in {len(selected)} run(s), "
            f"CPU {_formatDuration(stepStats.cpu)}, span {_formatDuration(stepStats.span)}, "
            f"max RSS {stepStats.maxRss / 1024**3:.2f} GB; heaviest "
            f"{heaviest[0]} (CPU {_formatDuration(heaviest[1].cpu)})"
        )
        status = Status.PASS
        if maxRssGB is not None and stepStats.maxRss > float(maxRssGB) * 1024**3:
            status = Status.WARN
            message += f"; max RSS exceeds {float(maxRssGB):g} GB"
        yield Result(status, message, name=step, details=details)
    context.addMetric("perf.total.cpu", totalCpu)
