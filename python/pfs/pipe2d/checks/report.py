"""Output of check results: results.json, metrics.json, summary.md, junit.xml"""

import datetime
import json
import math
import os
import re
from collections import Counter
from typing import Any, Mapping, Sequence
from xml.etree import ElementTree

from pfs.pipe2d.manifest import DEFAULT_TITLE

from .core import TIERS, Result, Status, worstStatus

__all__ = ("HEADLINE_METRICS", "overallStatus", "writeOutputs", "summaryText", "junitXml", "readMetrics")

HEADLINE_METRICS = (
    r"^perf\.total\.",
    r"^perf\.step\.[^.]+\.wall$",
    r"^calibQuality\.detectorMap\.[^.]+\.reserved[XY]RobustRms$",
    r"^calibQuality\.detectorMap\.[^.]+\.fiberFraction$",
    r"^completeness\.coverage\.pfsCoadd$",
    r"^sanity\.fluxCalibration\.",
)
"""Regular expressions for metrics shown in the summary"""

REPORT_TIERS = ("setup",) + TIERS
"""Tiers in reports: ``setup`` holds failures to set up (manifest, Butler)"""

MAX_SUMMARY_ROWS = 50
"""Maximum number of non-PASS results listed in the summary"""


def overallStatus(results: Sequence[Result]) -> Status:
    """Return the overall status: FAIL, WARN or PASS (or SKIP if all skip)"""
    return worstStatus(result.status for result in results)


def _jsonSafe(value: Any) -> Any:
    """Convert a value to something JSON-serializable (NaN -> None)"""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _jsonSafe(val) for key, val in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonSafe(val) for val in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else None


def _dumpJson(data: Any) -> str:
    """Return JSON text for data, with NaN converted to null"""
    return json.dumps(_jsonSafe(data), indent=2) + "\n"


def _formatDuration(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "unknown"
    seconds = int(round(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}h{minutes:02d}m{seconds:02d}s" if hours else f"{minutes}m{seconds:02d}s"


def _escape(text: str) -> str:
    """Escape text for a markdown table cell"""
    return text.replace("|", "\\|").replace("\n", " ")


def summaryText(results: Sequence[Result], metrics: Mapping[str, float], info: Mapping[str, Any]) -> str:
    """Return the markdown summary

    The first lines are suitable for a notification: the overall status, the
    counts and the total wall time. The headline names the test by its title
    (``info["title"]``; default ``integration test``).
    """
    overall = overallStatus(results)
    counts = Counter(result.status for result in results)
    countText = ", ".join(f"{counts.get(status, 0)} {status.value}" for status in Status)
    wall = metrics.get("perf.total.wall")
    lines = [
        f"PFS 2D DRP {info.get('title') or DEFAULT_TITLE} ({info.get('name', '')}, "
        f"rerun {info.get('rerun', '')}): "
        f"**{overall.value}**",
        f"Checks: {countText}; total pipeline wall time {_formatDuration(wall)}",
        "",
    ]
    byTier = {tier: Counter(rr.status for rr in results if rr.tier == tier) for tier in REPORT_TIERS}
    lines += ["| Tier | PASS | WARN | FAIL | SKIP |", "|---|---|---|---|---|"]
    for tier, tierCounts in byTier.items():
        if tierCounts:
            lines.append(
                f"| {tier} | " + " | ".join(str(tierCounts.get(status, 0)) for status in Status) + " |"
            )
    lines.append("")

    problems = [result for result in results if result.status != Status.PASS]
    order = {Status.FAIL: 0, Status.WARN: 1, Status.SKIP: 2}
    problems.sort(key=lambda result: (order[result.status], REPORT_TIERS.index(result.tier), result.id))
    if problems:
        lines += ["## Results other than PASS", "", "| Status | Check | Message |", "|---|---|---|"]
        for result in problems[:MAX_SUMMARY_ROWS]:
            lines.append(f"| {result.status.value} | `{result.id}` | {_escape(result.message)} |")
        if len(problems) > MAX_SUMMARY_ROWS:
            lines.append(f"| ... | {len(problems) - MAX_SUMMARY_ROWS} more | see results.json |")
        lines.append("")
    else:
        lines += ["All checks passed.", ""]

    headline = [
        name for name in sorted(metrics) if any(re.search(pattern, name) for pattern in HEADLINE_METRICS)
    ]
    if headline:
        lines += ["## Headline metrics", "", "| Metric | Value |", "|---|---|"]
        for name in headline:
            lines.append(f"| `{name}` | {metrics[name]:.4g} |")
        lines.append("")
    return "\n".join(lines)


def junitXml(results: Sequence[Result], name: str = "pfsPipe2dChecks") -> str:
    """Return JUnit XML for the results

    Each tier is a test suite and each result a test case. ``FAIL`` results
    are failures, ``SKIP`` results are skipped, and ``WARN`` results pass with
    the warning in their ``system-out``.
    """
    root = ElementTree.Element("testsuites", name=name)
    for tier in REPORT_TIERS:
        tierResults = [result for result in results if result.tier == tier]
        if not tierResults:
            continue
        counts = Counter(result.status for result in tierResults)
        suite = ElementTree.SubElement(
            root,
            "testsuite",
            name=tier,
            tests=str(len(tierResults)),
            failures=str(counts.get(Status.FAIL, 0)),
            skipped=str(counts.get(Status.SKIP, 0)),
            errors="0",
            time=f"{sum(result.duration for result in tierResults):.3f}",
        )
        for result in tierResults:
            case = ElementTree.SubElement(
                suite,
                "testcase",
                classname=f"{tier}.{result.check}",
                name=result.name or result.check,
                time=f"{result.duration:.3f}",
            )
            if result.status == Status.FAIL:
                failure = ElementTree.SubElement(case, "failure", message=result.message[:1000])
                failure.text = result.details.get("traceback", result.message)
            elif result.status == Status.SKIP:
                ElementTree.SubElement(case, "skipped", message=result.message[:1000])
            elif result.status == Status.WARN:
                ElementTree.SubElement(case, "system-out").text = f"WARN: {result.message}"
    ElementTree.indent(root)
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def writeOutputs(
    outdir: str, results: Sequence[Result], metrics: Mapping[str, float], info: Mapping[str, Any]
) -> dict[str, str]:
    """Write the output files

    Each file is written independently, so a problem with one doesn't prevent
    the others from being written.

    Parameters
    ----------
    outdir : `str`
        Output directory (created if necessary).
    results : sequence of `Result`
        Check results.
    metrics : `dict` [`str`: `float`]
        Metrics.
    info : `dict`
        Information about the run (name, rerun, repo, etc.).

    Returns
    -------
    paths : `dict` [`str`: `str`]
        Paths of the files written, indexed by kind.
    """
    os.makedirs(outdir, exist_ok=True)
    overall = overallStatus(results)
    counts = Counter(result.status.value for result in results)
    paths = {
        "results": os.path.join(outdir, "results.json"),
        "metrics": os.path.join(outdir, "metrics.json"),
        "summary": os.path.join(outdir, "summary.md"),
        "junit": os.path.join(outdir, "junit.xml"),
    }
    writers = {
        "results": lambda: _dumpJson(
            dict(
                overall=overall.value,
                counts=dict(counts),
                generated=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                info=info,
                results=[result.toDict() for result in results],
            )
        ),
        "metrics": lambda: _dumpJson(dict(sorted(metrics.items()))),
        "summary": lambda: summaryText(results, metrics, info) + "\n",
        "junit": lambda: junitXml(results),
    }
    written = {}
    for kind, writer in writers.items():
        try:
            text = writer()
        except Exception as exc:  # Don't let one output prevent the others
            text = f"Failed to generate {kind}: {type(exc).__name__}: {exc}\n"
        with open(paths[kind], "w") as fd:
            fd.write(text)
        written[kind] = paths[kind]
    return written


def readMetrics(path: str) -> dict[str, float]:
    """Read ``metrics.json``"""
    with open(path) as fd:
        data = json.load(fd)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return {str(key): value for key, value in data.items() if value is not None}
