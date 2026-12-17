"""Command-line interface for the integration-test checks (pfsPipe2dChecks.py)

Subcommands:

``run``
    Run the checks on the outputs of an integration test, writing
    ``results.json``, ``metrics.json``, ``summary.md`` and ``junit.xml`` to
    the output directory. The exit status is 1 if any check fails, else 0.
``update-baseline``
    Write a regression baseline from a ``metrics.json``, preserving the
    tolerances of an existing baseline; metrics may be excluded by glob.
``list``
    List the registered checks.
"""

import argparse
import fnmatch
import json
import os
import sys
import time
from typing import Any, Sequence

from .core import REGISTRY, TIERS, Context, Result, Status, runChecks
from .regression import readBaseline, updateBaseline
from .report import overallStatus, readMetrics, writeOutputs

__all__ = ("main", "makeParser", "runCommand", "updateBaselineCommand")


def makeParser() -> argparse.ArgumentParser:
    """Make the argument parser"""
    parser = argparse.ArgumentParser(
        prog="pfsPipe2dChecks.py", description="Checks on the outputs of the PFS 2D DRP integration test"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="Run the checks")
    run.add_argument("repo", help="Butler repository")
    run.add_argument("--manifest", required=True, help="Manifest of the test data")
    run.add_argument("--rerun", required=True, help="Rerun name (prefix of the output collections)")
    run.add_argument("--outdir", required=True, help="Directory for the outputs")
    run.add_argument("--timings", help="timings.tsv written by the integration test")
    run.add_argument("--baseline", help="Regression baseline (default from the manifest's checks.baseline)")
    run.add_argument("--calib", default=None, help="Calibration collection (default <instrument>/calib)")
    run.add_argument("--tiers", help=f"Comma-separated tiers to run (default all: {','.join(TIERS)})")
    run.add_argument("--checks", help="Glob for the checks (tier.name) to run")
    run.add_argument(
        "--max-wall-time",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Maximum total wall time (overrides the manifest's checks.maxWallTime)",
    )
    run.add_argument("-q", "--quiet", action="store_true", help="Don't print progress")

    update = subparsers.add_parser("update-baseline", help="Write a regression baseline from metrics")
    update.add_argument("--metrics", required=True, help="metrics.json from a run")
    update.add_argument("--baseline", required=True, help="Baseline file to write (existing tolerances kept)")
    update.add_argument(
        "--tolerance-default",
        type=float,
        default=None,
        help="Relative tolerance for new non-performance metrics (default by metric kind)",
    )
    update.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="Exclude metrics whose names match this glob (repeatable); matching entries already in the "
        "baseline are removed",
    )

    subparsers.add_parser("list", help="List the registered checks")
    return parser


def _loadChecks() -> None:
    """Import the modules that register checks"""
    from . import calibQuality, completeness, drpQa, performance, regression, sanity  # noqa: F401


def runCommand(args: argparse.Namespace) -> int:
    """Run the checks

    Parameters
    ----------
    args : `argparse.Namespace`
        Command-line arguments.

    Returns
    -------
    status : `int`
        Exit status: 1 if any check fails, else 0.
    """
    from pfs.pipe2d.manifest import Manifest

    _loadChecks()
    start = time.monotonic()
    log = (lambda message: None) if args.quiet else (lambda message: print(message, file=sys.stderr))
    setupResults: list[Result] = []
    info: dict[str, Any] = dict(repo=args.repo, rerun=args.rerun, manifest=args.manifest)

    try:
        manifest = Manifest.read(args.manifest)
    except Exception as exc:
        result = Result(Status.FAIL, f"Unable to read manifest {args.manifest}: {exc}")
        result.tier, result.check = "setup", "manifest"
        writeOutputs(args.outdir, [result], {}, info)
        print(result.message, file=sys.stderr)
        return 1
    info["name"] = manifest.name
    info["title"] = manifest.title

    baseline = args.baseline
    if baseline is None and manifest.checks.get("baseline"):
        baseline = os.path.join(manifest.directory, manifest.checks["baseline"])
    info["baseline"] = baseline
    calib = args.calib or f"{manifest.instrumentName}/calib"

    butler = None
    try:
        from lsst.daf.butler import Butler

        butler = Butler.from_config(args.repo, writeable=False)
    except Exception as exc:
        result = Result(Status.FAIL, f"Unable to construct Butler for {args.repo}: {exc}")
        result.tier, result.check = "setup", "butler"
        setupResults.append(result)

    context = Context(
        manifest,
        butler,
        args.rerun,
        calib=calib,
        timings=args.timings,
        baseline=baseline,
        log=log,
        maxWallTime=args.max_wall_time,
    )
    try:
        context.validateThresholds()
    except ValueError as exc:
        result = Result(Status.FAIL, f"Invalid thresholds in manifest {args.manifest}: {exc}")
        result.tier, result.check = "setup", "thresholds"
        setupResults.append(result)
    tiers = args.tiers.split(",") if args.tiers else None
    if tiers:
        unknown = set(tiers) - set(TIERS)
        if unknown:
            raise SystemExit(f"Unknown tiers: {', '.join(sorted(unknown))}; expected some of {TIERS}")
    results = setupResults + runChecks(context, tiers=tiers, pattern=args.checks)
    info["checksDuration"] = round(time.monotonic() - start, 1)
    paths = writeOutputs(args.outdir, results, context.metrics, info)
    with open(paths["summary"]) as fd:
        print(fd.read())
    overall = overallStatus(results)
    return 1 if overall == Status.FAIL else 0


def updateBaselineCommand(args: argparse.Namespace) -> int:
    """Write a regression baseline from metrics

    Parameters
    ----------
    args : `argparse.Namespace`
        Command-line arguments.

    Returns
    -------
    status : `int`
        Exit status.
    """
    metrics = readMetrics(args.metrics)
    exclude = args.exclude or []

    def isExcluded(name: str) -> bool:
        """Is a metric excluded by the ``--exclude`` globs?"""
        return any(fnmatch.fnmatchcase(name, pattern) for pattern in exclude)

    existing: dict[str, Any] = {}
    if os.path.exists(args.baseline):
        with open(args.baseline) as fd:
            text = fd.read()
        existing = json.loads(text) if text.strip() else {}
    old = readBaseline(args.baseline) or {}
    excluded = {name for name in set(metrics) | set(old) if isExcluded(name)}
    metrics = {name: value for name, value in metrics.items() if name not in excluded}
    new = updateBaseline(metrics, old, args.tolerance_default)
    output = {key: value for key, value in existing.items() if key != "metrics"}
    output["metrics"] = new
    directory = os.path.dirname(os.path.abspath(args.baseline))
    os.makedirs(directory, exist_ok=True)
    with open(args.baseline, "w") as fd:
        json.dump(output, fd, indent=2, sort_keys=False)
        fd.write("\n")
    added = len(set(new) - set(old))
    dropped = len(set(old) - set(new) - excluded)
    message = f"Wrote {len(new)} metrics to {args.baseline} ({added} new, {dropped} dropped"
    if exclude:
        removed = len(set(old) & excluded)
        message += (
            f"; {len(excluded)} excluded by {', '.join(exclude)}, {removed} of them removed from the baseline"
        )
    print(message + ")")
    return 0


def listCommand(args: argparse.Namespace) -> int:
    """List the registered checks"""
    _loadChecks()
    for registration in sorted(REGISTRY, key=lambda reg: TIERS.index(reg.tier)):
        doc = (registration.function.__doc__ or "").strip().splitlines()
        print(f"{registration.id}: {doc[0] if doc else ''}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for pfsPipe2dChecks.py"""
    args = makeParser().parse_args(argv)
    if args.command == "run":
        return runCommand(args)
    if args.command == "update-baseline":
        return updateBaselineCommand(args)
    return listCommand(args)
