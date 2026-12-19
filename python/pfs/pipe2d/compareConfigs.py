"""Compare the task configs used in a butler run with those of a pipeline

This lets a step reuse the outputs of an earlier step's tasks only if they
were run with the configuration the step would itself use (e.g., the
integration test's detectorMapQa reuses the ISR of the detectorMap step).

`compareConfig` compares two configs; `compareRunConfigs` compares the configs
stored in a run with those of a pipeline; and `main` is the command-line
interface (``pfsCompareConfigs.py``), designed for use in shell scripts: it
exits with status 0 if the configs match, and 1 if they don't (or the configs
can't be found).
"""

import argparse
import sys
from typing import Iterable, List, Mapping, Optional, Sequence

from lsst.pex.config import Config

__all__ = ("compareConfig", "compareRunConfigs", "parseIgnore", "main")


def setField(config: Config, name: str, value):
    """Set a field of a config, which may be in a sub-config

    Parameters
    ----------
    config : `Config`
        Configuration to modify.
    name : `str`
        Name of the field, with ``.`` separating sub-configs (e.g.,
        ``h4.maskCR``).
    value
        Value to set.
    """
    *parents, field = name.split(".")
    for parent in parents:
        config = getattr(config, parent)
    setattr(config, field, value)


def getField(config: Config, name: str):
    """Get a field of a config, which may be in a sub-config

    Parameters
    ----------
    config : `Config`
        Configuration to read.
    name : `str`
        Name of the field, with ``.`` separating sub-configs.

    Returns
    -------
    value
        Value of the field.
    """
    for part in name.split("."):
        config = getattr(config, part)
    return config


def compareConfig(expected: Config, actual: Config, ignore: Iterable[str] = ()) -> List[str]:
    """Compare two configs

    Parameters
    ----------
    expected : `Config`
        The expected configuration. It is not modified.
    actual : `Config`
        The configuration to check.
    ignore : iterable of `str`
        Names of fields to ignore (``.`` separates sub-configs).

    Returns
    -------
    differences : `list` of `str`
        Descriptions of the differences; empty if the configs match.
    """
    expected = expected.copy()
    for name in ignore:
        setField(expected, name, getField(actual, name))
    differences: List[str] = []
    expected.compare(actual, shortcut=False, output=differences.append)
    return differences


def parseIgnore(ignore: Iterable[str]) -> Mapping[str, List[str]]:
    """Parse the fields to ignore

    Parameters
    ----------
    ignore : iterable of `str`
        Fields to ignore, each as ``label:field``.

    Returns
    -------
    ignore : `dict` mapping `str` to `list` of `str`
        Fields to ignore, indexed by task label.
    """
    result: dict = {}
    for item in ignore:
        label, sep, field = item.partition(":")
        if not sep or not label or not field:
            raise ValueError(f"Bad field to ignore (expected 'label:field'): {item!r}")
        result.setdefault(label, []).append(field)
    return result


def compareRunConfigs(
    butler,
    collection: str,
    pipeline: str,
    labels: Sequence[str],
    instrument: Optional[str] = None,
    ignore: Optional[Mapping[str, Iterable[str]]] = None,
) -> List[str]:
    """Compare the configs of tasks run in a collection with a pipeline's

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        Data butler.
    collection : `str`
        Collection with the ``<label>_config`` datasets written by
        ``pipetask run``.
    pipeline : `str`
        URI of the pipeline whose configs are expected.
    labels : sequence of `str`
        Labels of the tasks to compare.
    instrument : `str`, optional
        Instrument class name, as given to ``pipetask --instrument``; its
        config overrides are applied to the pipeline.
    ignore : mapping of `str` to iterable of `str`, optional
        Fields to ignore, indexed by task label.

    Returns
    -------
    differences : `list` of `str`
        Descriptions of the differences; empty if the configs match.
    """
    from lsst.pipe.base import Pipeline

    ignore = ignore or {}
    pipe = Pipeline.from_uri(pipeline)
    if instrument:
        pipe.addInstrument(instrument)
    graph = pipe.to_graph(butler.registry)
    differences: List[str] = []
    for label in labels:
        if label not in graph.tasks:
            differences.append(f"{label}: not in pipeline {pipeline}")
            continue
        try:
            actual = butler.get(f"{label}_config", collections=[collection])
        except Exception as exc:
            differences.append(f"{label}: unable to read {label}_config from {collection}: {exc}")
            continue
        differences += [
            f"{label}: {diff}"
            for diff in compareConfig(graph.tasks[label].config, actual, ignore.get(label, ()))
        ]
    return differences


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line interface

    Parameters
    ----------
    argv : sequence of `str`, optional
        Command-line arguments (default: ``sys.argv[1:]``).

    Returns
    -------
    status : `int`
        Exit status: 0 if the configs match, 1 otherwise.
    """
    parser = argparse.ArgumentParser(
        description="Check that tasks in a butler run used the configs of a pipeline "
        "(exit status 0 if so, 1 if not)"
    )
    parser.add_argument("repo", help="Butler repository")
    parser.add_argument("collection", help="Collection with the tasks' <label>_config datasets")
    parser.add_argument("pipeline", help="Pipeline with the expected configs")
    parser.add_argument("labels", nargs="+", help="Labels of the tasks to compare")
    parser.add_argument("--instrument", help="Instrument class name, as for pipetask")
    parser.add_argument(
        "--ignore", action="append", default=[], metavar="LABEL:FIELD", help="Field to ignore (repeatable)"
    )
    args = parser.parse_args(argv)

    from lsst.daf.butler import Butler

    butler = Butler(args.repo, writeable=False)
    differences = compareRunConfigs(
        butler, args.collection, args.pipeline, args.labels, args.instrument, parseIgnore(args.ignore)
    )
    for diff in differences:
        print(diff)
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
