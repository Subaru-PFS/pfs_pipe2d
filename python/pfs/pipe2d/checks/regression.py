"""Regression of metrics against a baseline

The baseline is a JSON file::

    {"metrics": {name: {"value": x, "rel": r | "abs": a,
                        "direction": "lower" | "higher" | "both"}}}

``direction`` says which way is better: ``lower`` (e.g., an RMS or a run
time), ``higher`` (e.g., a number of lines) or ``both`` (any change beyond the
tolerance is bad). The tolerance is ``rel * |value|`` or ``abs``. An entry
may also have ``"severity": "warn" | "fail"``: the status of a regression.

A metric that is worse than the baseline by more than the tolerance is a
``FAIL``, except for performance metrics (``perf.*``), which depend on the
machine and its load: by default, those are only a ``WARN``. A metric that is
better than the baseline by more than the tolerance is a ``WARN`` (suggesting
the baseline be updated with ``pfsPipe2dChecks.py update-baseline``). Without
a baseline (or with an empty one) the regression checks are skipped:
"calibration mode".
"""

import json
import os
import re
from typing import Any, Iterator, Mapping

from .core import Context, Result, Status, isFinite, register

__all__ = (
    "DEFAULT_TOLERANCES",
    "defaultTolerance",
    "defaultSeverity",
    "compareMetric",
    "readBaseline",
    "updateBaseline",
)

DEFAULT_TOLERANCES = (
    # Timing and memory: generous, as they depend on the machine and load (and
    # a regression is only a WARN: see defaultSeverity)
    (r"^perf\..*\.maxRssMB$", {"rel": 0.5, "direction": "lower"}),
    (r"^perf\.", {"rel": 0.5, "direction": "lower"}),
    # Counts of datasets: exact
    (r"^completeness\..*\.count$", {"abs": 0, "direction": "higher"}),
    # Fraction of the reserved lines rejected as outliers: absolute, less is better
    (r"RejectedFraction$", {"abs": 0.05, "direction": "lower"}),
    # Fractions (coverage, good pixels): absolute
    (r"[Ff]raction$|^completeness\.coverage\.", {"abs": 0.02, "direction": "higher"}),
    # drp_qa signed offsets (pix, km/s): absolute, either way
    (r"\.medianDelta[XY]$|\.medianDelta[XY]\.", {"abs": 0.1, "direction": "both"}),
    (r"\.medianDeltaYKms", {"abs": 0.5, "direction": "both"}),
    (r"\.medDxCenter", {"abs": 0.2, "direction": "both"}),
    # drp_qa slit offset invariance (pix; drp_qa limits are 0.02/0.10 pix): absolute
    (r"\.max(Spatial|Spectral)OffsetDelta(\.|$)", {"abs": 0.01, "direction": "lower"}),
    # drp_qa fiberProfiles wing fraction (drp_qa warns on a change of 0.008): absolute
    (r"\.medWingFrac$", {"abs": 0.008, "direction": "both"}),
    # DetectorMap fit softening (pix; the threshold checks warn at 0.05 pix):
    # absolute, as it can be zero
    (r"Soften$", {"abs": 0.02, "direction": "lower"}),
    # imagePsf trace correction (pix): absolute, as it is near zero
    (r"\.traceCorrectionMedian$", {"abs": 0.02, "direction": "both"}),
    (r"\.traceCorrectionRms$", {"abs": 0.02, "direction": "lower"}),
    # Fraction of the trace correction grid interpolated over an unreliable PSF model
    (r"\.traceCorrectionInvalid$", {"abs": 0.1, "direction": "lower"}),
    # imagePsf size (pix)
    (r"^calibQuality\.imagePsf\..*\.size$", {"rel": 0.05, "direction": "both"}),
    # drp_qa slit offset outliers of the detectorMap (number per camera; pix)
    (r"\.nSlitOffsetOutliers$", {"abs": 2, "direction": "lower"}),
    (r"^drpQa\.slitOffsets\..*(Resid|Scale)$", {"rel": 0.5, "direction": "lower"}),
    # Numbers of lines/profiles/standards: more is better
    (
        r"(NumLines|numLines|linesPerFiber|numProfiles|nProfiles|numFluxStd|nLines)",
        {"rel": 0.2, "direction": "higher"},
    ),
    # Scatter, residuals, chi^2, widths, wing excess: less is better
    (
        r"(Rms|rms|Chi2|chi2|Residual|residual|Fwhm|fwhm|Scatter|scatter|WingExcess|nMissing)",
        {"rel": 0.2, "direction": "lower"},
    ),
)
"""Default tolerances by metric name (regex; first match wins)"""

FALLBACK_TOLERANCE = {"rel": 0.2, "direction": "both"}
"""Tolerance for metrics that match none of `DEFAULT_TOLERANCES`"""

DIRECTIONS = ("lower", "higher", "both")

SEVERITIES = ("warn", "fail")
"""Allowed values of the ``severity`` of a baseline entry"""

BASELINE_KEYS = ("rel", "abs", "direction", "severity")
"""Keys of a baseline entry (other than ``value``) preserved on update"""


def defaultSeverity(name: str) -> str:
    """Return the default severity of a regression in a metric

    Performance metrics (``perf.*``) depend on the machine and its load, so
    a regression is only a ``warn``; for everything else it's a ``fail``.
    """
    return "warn" if name.startswith("perf.") else "fail"


def defaultTolerance(name: str, qualityRel: float | None = None) -> dict[str, Any]:
    """Return the default tolerance for a metric

    Parameters
    ----------
    name : `str`
        Metric name.
    qualityRel : `float`, optional
        Override for the relative tolerance of non-performance metrics.

    Returns
    -------
    tolerance : `dict`
        Tolerance, with ``rel`` or ``abs``, and ``direction``.
    """
    for pattern, tolerance in DEFAULT_TOLERANCES:
        if re.search(pattern, name):
            result = dict(tolerance)
            break
    else:
        result = dict(FALLBACK_TOLERANCE)
    if qualityRel is not None and "rel" in result and not name.startswith("perf."):
        result["rel"] = qualityRel
    return result


def readBaseline(path: str | None) -> dict[str, dict[str, Any]] | None:
    """Read the baseline

    Returns
    -------
    metrics : `dict` or `None`
        Baseline metrics, or `None` if there is no (or an empty) baseline.
    """
    if not path or not os.path.exists(path):
        return None
    with open(path) as fd:
        text = fd.read()
    if not text.strip():
        return None
    data = json.loads(text)
    metrics = data.get("metrics") if isinstance(data, dict) else None
    if not metrics:
        return None
    if not isinstance(metrics, dict):
        raise ValueError(f"Baseline {path}: 'metrics' must be a mapping")
    return metrics


def compareMetric(name: str, value: Any, baseline: Mapping[str, Any]) -> tuple[Status, str]:
    """Compare a metric with its baseline

    Parameters
    ----------
    name : `str`
        Metric name.
    value : `float` or `None`
        Current value (`None` if missing).
    baseline : `dict`
        Baseline entry, with ``value``, ``rel`` or ``abs``, ``direction``
        and (optionally) ``severity``.

    Returns
    -------
    status : `Status`
        ``PASS``, ``WARN`` (missing, better than the baseline, or worse than
        the baseline with severity ``warn``) or ``FAIL`` (worse than the
        baseline with severity ``fail``, or not finite).
    message : `str`
        Explanation.
    """
    reference = baseline.get("value")
    direction = baseline.get("direction", "both")
    if direction not in DIRECTIONS:
        return Status.FAIL, f"{name}: invalid direction {direction!r} in baseline"
    severity = baseline.get("severity", defaultSeverity(name))
    if severity not in SEVERITIES:
        return Status.FAIL, f"{name}: invalid severity {severity!r} in baseline"
    if not isFinite(reference):
        return Status.FAIL, f"{name}: invalid baseline value {reference!r}"
    reference = float(reference)
    if value is None:
        return Status.WARN, f"{name}: missing (baseline {reference:.4g})"
    if not isFinite(value):
        return Status.FAIL, f"{name}: non-finite value {value!r} (baseline {reference:.4g})"
    value = float(value)
    if "abs" in baseline:
        tolerance = float(baseline["abs"])
        toleranceText = f"±{tolerance:g}"
    else:
        rel = float(baseline.get("rel", FALLBACK_TOLERANCE["rel"]))
        tolerance = rel * abs(reference)
        toleranceText = f"±{rel:.0%}"
    difference = value - reference
    text = f"{name} = {value:.4g} vs baseline {reference:.4g} ({toleranceText}, {direction} is better)"
    if abs(difference) <= tolerance:
        return Status.PASS, text
    worse = {"lower": difference > 0, "higher": difference < 0, "both": True}[direction]
    if worse:
        return (Status.FAIL if severity == "fail" else Status.WARN), f"Regression: {text}"
    return Status.WARN, f"Improvement (consider update-baseline): {text}"


@register("regression", "baseline", needsButler=False)
def checkRegression(context: Context) -> Iterator[Result]:
    """Compare the metrics with the baseline"""
    baseline = readBaseline(context.baseline)
    if baseline is None:
        yield Result(
            Status.SKIP,
            f"No baseline metrics in {context.baseline}: calibration mode; create one with "
            "'pfsPipe2dChecks.py update-baseline'",
        )
        return
    for name in sorted(baseline):
        status, message = compareMetric(name, context.metrics.get(name), baseline[name])
        yield Result(status, message, name=name)
    new = sorted(set(context.metrics) - set(baseline))
    if new:
        yield Result(
            Status.PASS,
            f"{len(new)} metrics not in the baseline (e.g., {', '.join(new[:3])})",
            name="new",
            details=dict(metrics=new),
        )


def updateBaseline(
    metrics: Mapping[str, Any],
    baseline: Mapping[str, Mapping[str, Any]] | None = None,
    qualityRel: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Make a new baseline from metrics

    Existing per-metric tolerances (``rel``/``abs`` and ``direction``) and
    ``severity`` are preserved; new metrics get the default tolerances. Metrics that aren't in
    ``metrics`` (or aren't finite) are dropped.

    Parameters
    ----------
    metrics : `dict` [`str`: `float`]
        Current metrics.
    baseline : `dict`, optional
        Existing baseline metrics.
    qualityRel : `float`, optional
        Override for the default relative tolerance of non-performance
        metrics (only applied to new metrics).

    Returns
    -------
    newBaseline : `dict`
        New baseline metrics.
    """
    baseline = baseline or {}
    result: dict[str, dict[str, Any]] = {}
    for name in sorted(metrics):
        value = metrics[name]
        if not isFinite(value):
            continue
        if name in baseline:
            entry = {key: val for key, val in baseline[name].items() if key in BASELINE_KEYS}
            if "rel" not in entry and "abs" not in entry:
                entry.update(
                    {
                        key: val
                        for key, val in defaultTolerance(name, qualityRel).items()
                        if key != "direction"
                    }
                )
            entry.setdefault("direction", defaultTolerance(name, qualityRel)["direction"])
        else:
            entry = defaultTolerance(name, qualityRel)
        result[name] = dict(value=float(value), **entry)
    return result
