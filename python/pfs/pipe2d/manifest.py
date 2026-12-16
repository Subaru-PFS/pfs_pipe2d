"""Manifest of test data for the PFS 2D pipeline integration and weekly tests

The manifest is a YAML file that lists the instrument, cameras, raw data
directories and the visits (and configuration overrides) to use for each step
of the pipeline. See ``drp_stella_data/README.md`` for a description of the
format.

The `Manifest` class provides the python API, and `main` is the command-line
interface (``pfsManifest.py``), designed for consumption by shell scripts.
"""

import argparse
import datetime
import glob
import json
import os
import re
import sys
from typing import Any, Iterable, Sequence

import yaml

__all__ = ("parseVisits", "parseCamera", "rawFilename", "Manifest", "main")

ARM_NUMBERS = {"b": 1, "r": 2, "n": 3, "m": 4}
"""Mapping of arm name to the arm number used in raw filenames"""

CAMERA_REGEX = re.compile(r"^([brnm])([1-4])$")
"""Regular expression for a camera name, e.g. ``b1``"""

RANGE_REGEX = re.compile(r"^\s*(\d+)\s*\.\.\s*(\d+)\s*(?::\s*(\d+)\s*)?$")
"""Regular expression for a visit range, e.g. ``123..129:2``"""

PROFILES_KEYS = ("bright", "dark")
"""Keys of a fiberProfiles group"""


def _parseVisitElement(spec: Any) -> list[int]:
    """Parse a single element of a visit specification

    Parameters
    ----------
    spec : `int` or `str`
        An integer, or a string of the form ``"a"``, ``"a..b"`` (inclusive)
        or ``"a..b:s"`` (with step ``s``).

    Returns
    -------
    visits : `list` of `int`
        Visits specified.

    Raises
    ------
    ValueError
        If the specification is not valid.
    """
    if isinstance(spec, bool):
        raise ValueError(f"Invalid visit specification: {spec!r}")
    if isinstance(spec, int):
        if spec < 0:
            raise ValueError(f"Negative visit: {spec}")
        return [spec]
    if not isinstance(spec, str):
        raise ValueError(f"Invalid visit specification (type {type(spec).__name__}): {spec!r}")
    stripped = spec.strip()
    if stripped.isdigit():
        return [int(stripped)]
    match = RANGE_REGEX.match(stripped)
    if not match:
        raise ValueError(f"Invalid visit specification: {spec!r} (expected 'a', 'a..b' or 'a..b:s')")
    start = int(match.group(1))
    stop = int(match.group(2))
    step = int(match.group(3)) if match.group(3) is not None else 1
    if step <= 0:
        raise ValueError(f"Invalid step in visit specification: {spec!r}")
    if stop < start:
        raise ValueError(f"Empty visit range (end before start): {spec!r}")
    return list(range(start, stop + 1, step))


def parseVisits(spec: Any) -> list[int]:
    """Parse a visit specification

    Parameters
    ----------
    spec : `int`, `str` or `list` of `int`/`str`
        An integer, a string ``"a..b"`` (inclusive range) or ``"a..b:s"``
        (inclusive range with step ``s``), or a list mixing those.

    Returns
    -------
    visits : `list` of `int`
        Sorted, unique visits.

    Raises
    ------
    ValueError
        If the specification is not valid or is empty.
    """
    elements = spec if isinstance(spec, (list, tuple)) else [spec]
    visits: set[int] = set()
    for element in elements:
        if isinstance(element, (list, tuple)):
            raise ValueError(f"Nested lists are not allowed in visit specification: {spec!r}")
        visits.update(_parseVisitElement(element))
    if not visits:
        raise ValueError(f"Empty visit specification: {spec!r}")
    return sorted(visits)


def parseCamera(camera: str) -> tuple[str, int]:
    """Parse a camera name into arm and spectrograph

    Parameters
    ----------
    camera : `str`
        Camera name, e.g., ``b1``.

    Returns
    -------
    arm : `str`
        Arm name (``b``, ``r``, ``n`` or ``m``).
    spectrograph : `int`
        Spectrograph number (1-4).

    Raises
    ------
    ValueError
        If the camera name is not valid.
    """
    match = CAMERA_REGEX.match(camera) if isinstance(camera, str) else None
    if not match:
        raise ValueError(f"Invalid camera name: {camera!r} (expected e.g. 'b1')")
    return match.group(1), int(match.group(2))


def rawFilename(visit: int, camera: str) -> str:
    """Return the filename of a raw image, as written at the telescope

    Parameters
    ----------
    visit : `int`
        Visit number.
    camera : `str`
        Camera name, e.g., ``b1``.

    Returns
    -------
    filename : `str`
        Filename (no directory), e.g., ``PFSA15232411.fits``; the n arm has
        ``PFSB`` (ramps) rather than ``PFSA``.
    """
    arm, spectrograph = parseCamera(camera)
    prefix = "PFSB" if arm == "n" else "PFSA"
    return "%s%06d%1d%1d.fits" % (prefix, visit, spectrograph, ARM_NUMBERS[arm])


def _formatTime(value: Any, key: str) -> str:
    """Format and check a validity time

    Parameters
    ----------
    value : `str`, `datetime.datetime` or `datetime.date`
        Time from the manifest (YAML may have parsed an unquoted time).
    key : `str`
        Key of the value, for error messages.

    Returns
    -------
    time : `str`
        ISO-format time.

    Raises
    ------
    ValueError
        If the time is not valid, or includes a timezone (the times are
        given to the butler, which expects naive times).
    """
    if isinstance(value, datetime.datetime):
        parsed = value
        value = value.isoformat()
    elif isinstance(value, datetime.date):
        return value.isoformat()
    elif not isinstance(value, str):
        raise ValueError(f"{key} must be an ISO-format time string; got {value!r}")
    else:
        try:
            parsed = datetime.datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{key} is not a valid ISO-format time: {value!r}") from exc
    if parsed.tzinfo is not None:
        raise ValueError(f"{key} must be a naive time, without a timezone: {value!r}")
    return value


def _checkStringList(value: Any, key: str) -> list[str]:
    """Check that a value is a list of strings

    Parameters
    ----------
    value : `object`
        Value to check.
    key : `str`
        Key of the value, for error messages.

    Returns
    -------
    value : `list` of `str`
        The value, as a list.

    Raises
    ------
    ValueError
        If the value is not a list of strings.
    """
    if not isinstance(value, list) or not all(isinstance(vv, str) for vv in value):
        raise ValueError(f"{key} must be a list of strings; got {value!r}")
    return list(value)


class Manifest:
    """Manifest of test data and processing steps

    Use `Manifest.read` to construct from a YAML file.

    Parameters
    ----------
    path : `str`
        Path of the manifest file.
    data : `dict`
        Contents of the manifest file.

    Raises
    ------
    ValueError
        If the manifest structure is not valid.
    """

    def __init__(self, path: str, data: dict[str, Any]):
        self.path = os.path.abspath(path)
        self.directory = os.path.dirname(self.path)
        self.data = data
        self._parse()

    @classmethod
    def read(cls, path: str) -> "Manifest":
        """Read a manifest file

        Parameters
        ----------
        path : `str`
            Path of the manifest file.

        Returns
        -------
        manifest : `Manifest`
            Manifest, with structure validated.

        Raises
        ------
        ValueError
            If the manifest cannot be parsed, or its structure is not valid.
        """
        with open(path) as fd:
            try:
                data = yaml.safe_load(fd)
            except yaml.YAMLError as exc:
                raise ValueError(f"Unable to parse manifest {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Manifest {path} does not contain a mapping")
        try:
            return cls(path, data)
        except ValueError as exc:
            raise ValueError(f"Invalid manifest {path}: {exc}") from exc

    def _require(self, key: str, kind: type | tuple[type, ...]) -> Any:
        """Return a required value, checking its type

        Parameters
        ----------
        key : `str`
            Dotted key of the value.
        kind : `type` or `tuple` of `type`
            Required type(s).

        Returns
        -------
        value : `object`
            Value.

        Raises
        ------
        ValueError
            If the value is missing or of the wrong type.
        """
        try:
            value = self.get(key)
        except KeyError:
            raise ValueError(f"Missing required key: {key}")
        if not isinstance(value, kind):
            raise ValueError(f"{key} has the wrong type ({type(value).__name__}): {value!r}")
        return value

    def _parse(self) -> None:
        """Parse and validate the structure of the manifest

        Raises
        ------
        ValueError
            If the manifest structure is not valid.
        """
        self.name: str = self._require("name", str)
        self.instrument: str = self._require("instrument", str)
        self.instrumentName: str = self._require("instrumentName", str)

        cameras = _checkStringList(self._require("cameras", list), "cameras")
        if not cameras:
            raise ValueError("cameras must not be empty")
        for camera in cameras:
            parseCamera(camera)
        if len(set(cameras)) != len(cameras):
            raise ValueError(f"Duplicate cameras: {cameras}")
        self.cameras: list[str] = cameras

        self._require("validity", dict)
        begin = _formatTime(self._require("validity.begin", (str, datetime.date)), "validity.begin")
        end = _formatTime(self._require("validity.end", (str, datetime.date)), "validity.end")
        if datetime.datetime.fromisoformat(begin) >= datetime.datetime.fromisoformat(end):
            raise ValueError(f"validity.begin ({begin}) must be before validity.end ({end})")
        self.validity: tuple[str, str] = (begin, end)

        self._require("raw", dict)
        self._require("raw.sps", str)
        self._require("raw.pfsConfig", str)
        if any(parseCamera(camera)[0] == "n" for camera in cameras):
            self._require("raw.ramps", str)

        checks = self.data.get("checks", {})
        if checks is None:
            checks = {}
        if not isinstance(checks, dict):
            raise ValueError(f"checks must be a mapping; got {checks!r}")
        self.checks: dict[str, Any] = checks

        steps = self._require("steps", dict)
        self.steps: dict[str, dict[str, Any]] = {}
        self._visits: dict[str, list[int]] = {}
        self._groups: dict[str, list[dict[str, list[int]]]] = {}
        self._cameraVisits: dict[str, dict[str, list[int]]] = {}
        for step, contents in steps.items():
            if contents is None:
                contents = {}
            if not isinstance(contents, dict):
                raise ValueError(f"steps.{step} must be a mapping; got {contents!r}")
            self.steps[step] = contents
            self._parseStep(step, contents)

    def _parseStep(self, step: str, contents: dict[str, Any]) -> None:
        """Parse and validate the structure of a step

        Parameters
        ----------
        step : `str`
            Name of step.
        contents : `dict`
            Contents of the step.

        Raises
        ------
        ValueError
            If the step structure is not valid.
        """
        prefix = f"steps.{step}"
        if "cameras" in contents:
            stepCameras = _checkStringList(contents["cameras"], f"{prefix}.cameras")
            unknown = set(stepCameras) - set(self.cameras)
            if unknown:
                raise ValueError(f"{prefix}.cameras includes cameras not in top-level cameras: {unknown}")
            if not stepCameras:
                raise ValueError(f"{prefix}.cameras must not be empty")
        stepCameras = self.stepCameras(step)

        visits: set[int] = set()
        if "visits" in contents:
            try:
                visits.update(parseVisits(contents["visits"]))
            except ValueError as exc:
                raise ValueError(f"{prefix}.visits: {exc}") from exc

        cameraVisits: dict[str, list[int]] = {}
        if "cameraVisits" in contents:
            mapping = contents["cameraVisits"]
            if not isinstance(mapping, dict) or not mapping:
                raise ValueError(f"{prefix}.cameraVisits must be a non-empty mapping; got {mapping!r}")
            for camera, spec in mapping.items():
                if camera not in stepCameras:
                    raise ValueError(f"{prefix}.cameraVisits has camera {camera!r} not in step cameras")
                try:
                    cameraVisits[camera] = parseVisits(spec)
                except ValueError as exc:
                    raise ValueError(f"{prefix}.cameraVisits.{camera}: {exc}") from exc
            if "groups" in contents:
                raise ValueError(f"{prefix}: cameraVisits can't be used with groups")
            missing = [camera for camera in stepCameras if camera not in cameraVisits]
            if missing and "visits" not in contents:
                raise ValueError(f"{prefix}: cameras {missing} have no cameraVisits and there are no visits")

        groups: list[dict[str, list[int]]] = []
        if "groups" in contents:
            groupList = contents["groups"]
            if not isinstance(groupList, list) or not groupList:
                raise ValueError(f"{prefix}.groups must be a non-empty list; got {groupList!r}")
            for ii, group in enumerate(groupList):
                if not isinstance(group, dict) or "bright" not in group:
                    raise ValueError(f"{prefix}.groups[{ii}] must be a mapping with a 'bright' key")
                unknown = set(group) - set(PROFILES_KEYS)
                if unknown:
                    raise ValueError(f"{prefix}.groups[{ii}] has unknown keys: {sorted(unknown)}")
                parsed = {}
                for key in PROFILES_KEYS:
                    try:
                        parsed[key] = parseVisits(group[key]) if key in group else []
                    except ValueError as exc:
                        raise ValueError(f"{prefix}.groups[{ii}].{key}: {exc}") from exc
                    visits.update(parsed[key])
                groups.append(parsed)
            # defineFiberProfilesInputs.py pairs --bright and --dark arguments by order, so either
            # every group has darks or none does.
            numDark = sum(1 for group in groups if group["dark"])
            if 0 < numDark < len(groups):
                raise ValueError(f"{prefix}.groups: either all groups or none must have 'dark' visits")

        if "config" in contents:
            _checkStringList(contents["config"], f"{prefix}.config")
        if "cameraConfig" in contents:
            cameraConfig = contents["cameraConfig"]
            if not isinstance(cameraConfig, dict):
                raise ValueError(f"{prefix}.cameraConfig must be a mapping; got {cameraConfig!r}")
            for camera, config in cameraConfig.items():
                if camera not in stepCameras:
                    raise ValueError(f"{prefix}.cameraConfig has camera {camera!r} not in step cameras")
                _checkStringList(config, f"{prefix}.cameraConfig.{camera}")
        if "pipeline" in contents and not isinstance(contents["pipeline"], str):
            raise ValueError(f"{prefix}.pipeline must be a string; got {contents['pipeline']!r}")

        # Visits for each camera: those of cameraVisits, or else those of visits and groups
        baseVisits = sorted(visits)
        self._cameraVisits[step] = {
            camera: cameraVisits.get(camera, baseVisits) for camera in stepCameras
        }
        for cameraList in cameraVisits.values():
            visits.update(cameraList)
        self._visits[step] = sorted(visits)
        self._groups[step] = groups

    def _checkStep(self, step: str) -> dict[str, Any]:
        """Return the contents of a step, checking that it exists

        Parameters
        ----------
        step : `str`
            Name of step.

        Returns
        -------
        contents : `dict`
            Contents of the step.

        Raises
        ------
        KeyError
            If the step does not exist.
        """
        if step not in self.steps:
            raise KeyError(f"Unknown step {step!r}; known steps: {', '.join(self.steps)}")
        return self.steps[step]

    def stepCameras(self, step: str) -> list[str]:
        """Return the cameras to process for a step

        Parameters
        ----------
        step : `str`
            Name of step.

        Returns
        -------
        cameras : `list` of `str`
            Cameras for the step (default: the top-level cameras).
        """
        return list(self._checkStep(step).get("cameras", self.cameras))

    def visits(self, step: str, camera: str | None = None) -> list[int]:
        """Return the visits for a step

        Parameters
        ----------
        step : `str`
            Name of step.
        camera : `str`, optional
            Camera for which to return the visits (default: all cameras of
            the step). This matters only if the step has ``cameraVisits``.

        Returns
        -------
        visits : `list` of `int`
            Sorted, unique visits. For a step with ``groups`` (fiberProfiles),
            this includes all bright and dark visits.
        """
        self._checkStep(step)
        if camera is not None:
            self._selectCameras(step, camera)
            return list(self._cameraVisits[step][camera])
        return list(self._visits[step])

    def profileGroups(self, step: str = "fiberProfiles") -> list[dict[str, list[int]]]:
        """Return the fiberProfiles groups

        Parameters
        ----------
        step : `str`, optional
            Name of step.

        Returns
        -------
        groups : `list` of `dict` [`str`: `list` of `int`]
            For each group, the ``bright`` and ``dark`` visits.

        Raises
        ------
        KeyError
            If the step doesn't exist or doesn't have groups.
        """
        self._checkStep(step)
        if not self._groups[step]:
            raise KeyError(f"Step {step!r} has no groups")
        return [{key: list(value) for key, value in group.items()} for group in self._groups[step]]

    def cameraWhere(self, cameras: Iterable[str] | None = None) -> str:
        """Return a butler WHERE clause selecting cameras

        Parameters
        ----------
        cameras : iterable of `str`, optional
            Cameras to select (default: the top-level cameras).

        Returns
        -------
        where : `str`
            WHERE clause, in parentheses. If the cameras are the full product
            of their arms and spectrographs, it is of the form
            ``(arm IN ('b', 'r') AND spectrograph IN (1))``; otherwise
            ``((arm = 'b' AND spectrograph = 1) OR ...)``.
        """
        cameraList = sorted(set(self.cameras if cameras is None else cameras))
        if not cameraList:
            raise ValueError("No cameras specified")
        parsed = [parseCamera(camera) for camera in cameraList]
        arms = sorted(set(arm for arm, _ in parsed))
        spectrographs = sorted(set(spectrograph for _, spectrograph in parsed))
        if len(parsed) == len(arms) * len(spectrographs):
            armList = ", ".join(f"'{arm}'" for arm in arms)
            spectrographList = ", ".join(str(spectrograph) for spectrograph in spectrographs)
            return f"(arm IN ({armList}) AND spectrograph IN ({spectrographList}))"
        terms = [f"(arm = '{arm}' AND spectrograph = {spectrograph})" for arm, spectrograph in parsed]
        return "(" + " OR ".join(terms) + ")"

    def where(self, step: str, camera: str | None = None) -> str:
        """Return a butler WHERE clause selecting the data for a step

        Parameters
        ----------
        step : `str`
            Name of step.
        camera : `str`, optional
            Camera to select (default: all the step's cameras).

        Returns
        -------
        where : `str`
            WHERE clause selecting instrument, visits and cameras.

        Raises
        ------
        KeyError
            If the step doesn't exist.
        ValueError
            If the step has no visits, or the camera isn't used by the step.
        """
        visits = self.visits(step)
        if not visits:
            raise ValueError(f"Step {step!r} has no visits")
        cameras = self._selectCameras(step, camera)

        # Group the cameras by their visits
        byVisits: dict[tuple[int, ...], list[str]] = {}
        for cc in cameras:
            byVisits.setdefault(tuple(self._cameraVisits[step][cc]), []).append(cc)
        terms = []
        for visitTuple, cameraList in byVisits.items():
            if not visitTuple:
                continue
            visitList = ", ".join(str(visit) for visit in visitTuple)
            terms.append(f"visit IN ({visitList}) AND " + self.cameraWhere(cameraList))
        if not terms:
            raise ValueError(f"Step {step!r} has no visits for cameras {cameras}")
        if len(terms) == 1:
            return f"instrument = '{self.instrumentName}' AND " + terms[0]
        return f"instrument = '{self.instrumentName}' AND (" + " OR ".join(f"({tt})" for tt in terms) + ")"

    def _selectCameras(self, step: str, camera: str | None) -> list[str]:
        """Return the cameras for a step, optionally restricted to one

        Parameters
        ----------
        step : `str`
            Name of step.
        camera : `str`, optional
            Camera to select (default: all the step's cameras).

        Returns
        -------
        cameras : `list` of `str`
            Selected cameras.

        Raises
        ------
        ValueError
            If the camera isn't used by the step.
        """
        stepCameras = self.stepCameras(step)
        if camera is None:
            return stepCameras
        if camera not in stepCameras:
            raise ValueError(f"Camera {camera!r} is not used by step {step!r} (cameras: {stepCameras})")
        return [camera]

    def config(self, step: str, camera: str | None = None) -> list[str]:
        """Return the configuration overrides for a step

        Parameters
        ----------
        step : `str`
            Name of step.
        camera : `str`, optional
            Camera being processed alone; if provided, that camera's entries
            in ``cameraConfig`` are appended.

        Returns
        -------
        config : `list` of `str`
            Configuration overrides, of the form ``label:field=value``.
        """
        contents = self._checkStep(step)
        config = list(contents.get("config", []))
        if camera is not None:
            self._selectCameras(step, camera)
            config += contents.get("cameraConfig", {}).get(camera, [])
        return config

    def get(self, key: str) -> Any:
        """Return a value from the manifest by dotted key

        Parameters
        ----------
        key : `str`
            Dotted key, e.g., ``raw.sps`` or ``steps.bias.visits``. Integer
            components index into lists.

        Returns
        -------
        value : `object`
            Value from the manifest (as read from YAML).

        Raises
        ------
        KeyError
            If the key doesn't exist.
        """
        value: Any = self.data
        for component in key.split("."):
            if isinstance(value, dict) and component in value:
                value = value[component]
            elif isinstance(value, list) and component.isdigit() and int(component) < len(value):
                value = value[int(component)]
            else:
                raise KeyError(f"Key {key!r} not found in manifest {self.path}")
        return value

    def resolve(self, key: str) -> str:
        """Return an absolute path from the manifest

        Parameters
        ----------
        key : `str`
            Dotted key of a path, e.g., ``raw.sps``. Relative paths are
            relative to the manifest's directory.

        Returns
        -------
        path : `str`
            Absolute path.

        Raises
        ------
        KeyError
            If the key doesn't exist.
        ValueError
            If the value isn't a string.
        """
        value = self.get(key)
        if not isinstance(value, str):
            raise ValueError(f"Value of {key!r} is not a path: {value!r}")
        return os.path.normpath(os.path.join(self.directory, os.path.expanduser(value)))

    def rawFile(self, visit: int, camera: str) -> str:
        """Return the absolute path of a raw file

        Parameters
        ----------
        visit : `int`
            Visit number.
        camera : `str`
            Camera name, e.g., ``b1``.

        Returns
        -------
        path : `str`
            Absolute path of the raw file (``raw.ramps`` for the n arm,
            ``raw.sps`` otherwise).
        """
        arm, _ = parseCamera(camera)
        directory = self.resolve("raw.ramps" if arm == "n" else "raw.sps")
        return os.path.join(directory, rawFilename(visit, camera))

    def _iterSteps(self, step: str | None) -> list[str]:
        """Return the steps to consider

        Parameters
        ----------
        step : `str`, optional
            Name of step, or `None` for all steps.

        Returns
        -------
        steps : `list` of `str`
            Steps.
        """
        if step is None:
            return list(self.steps)
        self._checkStep(step)
        return [step]

    def allVisits(self, step: str | None = None) -> list[int]:
        """Return the visits used by a step or all steps

        Parameters
        ----------
        step : `str`, optional
            Name of step, or `None` for all steps.

        Returns
        -------
        visits : `list` of `int`
            Sorted, unique visits.
        """
        visits: set[int] = set()
        for ss in self._iterSteps(step):
            visits.update(self._visits[ss])
        return sorted(visits)

    def rawFiles(self, step: str | None = None) -> list[str]:
        """Return the raw files used by a step or all steps

        Parameters
        ----------
        step : `str`, optional
            Name of step, or `None` for all steps.

        Returns
        -------
        paths : `list` of `str`
            Sorted, unique absolute paths of raw files, for each visit and
            camera of the step(s).
        """
        paths: set[str] = set()
        for ss in self._iterSteps(step):
            for camera, visits in self._cameraVisits[ss].items():
                paths.update(self.rawFile(visit, camera) for visit in visits)
        return sorted(paths)

    def pfsConfigFiles(self, visit: int) -> list[str]:
        """Return the pfsConfig files for a visit

        Parameters
        ----------
        visit : `int`
            Visit number.

        Returns
        -------
        paths : `list` of `str`
            Absolute paths of pfsConfig files for the visit (there should be
            exactly one).
        """
        directory = self.resolve("raw.pfsConfig")
        return sorted(glob.glob(os.path.join(directory, "pfsConfig-0x*-%06d.fits" % (visit,))))

    def validate(self) -> list[str]:
        """Check that the data required by the manifest are present

        Returns
        -------
        problems : `list` of `str`
            Description of each problem (missing raw or pfsConfig files, and
            visits with multiple pfsConfig files). Empty if all is well.
        """
        problems = []
        for key in ("raw.sps", "raw.pfsConfig"):
            path = self.resolve(key)
            if not os.path.isdir(path):
                problems.append(f"Missing directory for {key}: {path}")
        for path in self.rawFiles():
            if not os.path.exists(path):
                problems.append(f"Missing raw file: {path}")
        for visit in self.allVisits():
            pfsConfigs = self.pfsConfigFiles(visit)
            if not pfsConfigs:
                problems.append(f"Missing pfsConfig for visit {visit}")
            elif len(pfsConfigs) > 1:
                problems.append(f"Multiple pfsConfig files for visit {visit}: {pfsConfigs}")
        baseline = self.checks.get("baseline")
        if baseline is not None and not isinstance(baseline, str):
            problems.append(f"checks.baseline is not a path: {baseline!r}")
        return problems


def _formatValue(value: Any) -> str:
    """Format a manifest value for shell consumption

    Parameters
    ----------
    value : `object`
        Value from the manifest.

    Returns
    -------
    text : `str`
        Scalars as is; lists space-joined; mappings as JSON.
    """
    if isinstance(value, dict):
        return json.dumps(value)
    if isinstance(value, list):
        return " ".join(_formatValue(vv) for vv in value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    return str(value)


def formatProfileGroup(group: dict[str, list[int]]) -> str:
    """Format a fiberProfiles group as defineFiberProfilesInputs.py arguments

    Each ``--bright``/``--dark`` argument of ``defineFiberProfilesInputs.py``
    is one group, with visits joined by ``^``; groups are paired by order.

    Parameters
    ----------
    group : `dict` [`str`: `list` of `int`]
        The ``bright`` and ``dark`` visits of the group.

    Returns
    -------
    args : `str`
        Arguments, e.g., ``--bright 1^3^5 --dark 7^8``.
    """
    args = ["--bright", "^".join(str(visit) for visit in group["bright"])]
    if group.get("dark"):
        args += ["--dark", "^".join(str(visit) for visit in group["dark"])]
    return " ".join(args)


def makeParser() -> argparse.ArgumentParser:
    """Make the command-line argument parser

    Returns
    -------
    parser : `argparse.ArgumentParser`
        Argument parser.
    """
    parser = argparse.ArgumentParser(
        prog="pfsManifest.py",
        description="Query a PFS test-data manifest. Output on stdout; errors on stderr.",
    )
    parser.add_argument("manifest", help="Path of the manifest YAML file")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    cmd = sub.add_parser("cameras", help="Cameras (space-separated)")
    cmd.add_argument("--step", help="Step (default: top-level cameras)")

    cmd = sub.add_parser("visits", help="Visits for a step (space-separated)")
    cmd.add_argument("step", help="Step")
    cmd.add_argument("--camera", help="Visits for a single camera")

    cmd = sub.add_parser("where", help="Butler WHERE clause for a step")
    cmd.add_argument("step", help="Step")
    cmd.add_argument("--camera", help="Restrict to a single camera")

    cmd = sub.add_parser("cameraWhere", help="Butler WHERE clause selecting cameras only")
    cmd.add_argument("--step", help="Step (default: top-level cameras)")
    cmd.add_argument("--camera", help="Restrict to a single camera")

    cmd = sub.add_parser("config", help="Config overrides for a step (one per line)")
    cmd.add_argument("step", help="Step")
    cmd.add_argument("--camera", help="Camera processed alone (adds its cameraConfig)")

    cmd = sub.add_parser("profiles", help="defineFiberProfilesInputs.py arguments (one line per group)")
    cmd.add_argument("--step", default="fiberProfiles", help="Step")

    cmd = sub.add_parser("get", help="Value of a dotted key (lists space-joined)")
    cmd.add_argument("key", help="Dotted key, e.g., validity.begin")

    cmd = sub.add_parser("path", help="Absolute path of a dotted key")
    cmd.add_argument("key", help="Dotted key, e.g., raw.sps")

    cmd = sub.add_parser("rawFiles", help="Absolute paths of raw files (one per line)")
    cmd.add_argument("--step", help="Step (default: all steps)")

    sub.add_parser("validate", help="Check that all raw and pfsConfig files exist")
    return parser


def run(manifest: Manifest, args: argparse.Namespace) -> tuple[list[str], int]:
    """Execute a command

    Parameters
    ----------
    manifest : `Manifest`
        Manifest to query.
    args : `argparse.Namespace`
        Parsed command-line arguments.

    Returns
    -------
    lines : `list` of `str`
        Lines of output for stdout.
    status : `int`
        Exit status.
    """
    command = args.command
    if command == "cameras":
        cameras = manifest.cameras if args.step is None else manifest.stepCameras(args.step)
        return [" ".join(cameras)], 0
    if command == "visits":
        return [" ".join(str(visit) for visit in manifest.visits(args.step, args.camera))], 0
    if command == "where":
        return [manifest.where(args.step, args.camera)], 0
    if command == "cameraWhere":
        if args.step is not None:
            cameras = manifest._selectCameras(args.step, args.camera)
        elif args.camera is not None:
            if args.camera not in manifest.cameras:
                raise ValueError(f"Camera {args.camera!r} is not in the manifest cameras {manifest.cameras}")
            cameras = [args.camera]
        else:
            cameras = manifest.cameras
        return [manifest.cameraWhere(cameras)], 0
    if command == "config":
        return manifest.config(args.step, args.camera), 0
    if command == "profiles":
        return [formatProfileGroup(group) for group in manifest.profileGroups(args.step)], 0
    if command == "get":
        return [_formatValue(manifest.get(args.key))], 0
    if command == "path":
        return [manifest.resolve(args.key)], 0
    if command == "rawFiles":
        return manifest.rawFiles(args.step), 0
    if command == "validate":
        problems = manifest.validate()
        return problems, 1 if problems else 0
    raise RuntimeError(f"Unknown command: {command}")  # argparse should have caught this


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line interface: ``pfsManifest.py``

    Parameters
    ----------
    argv : sequence of `str`, optional
        Command-line arguments (excluding the program name); default is
        ``sys.argv[1:]``.

    Returns
    -------
    status : `int`
        Exit status: 0 for success, 1 for failure (including validation
        problems), 2 for bad usage.
    """
    parser = makeParser()
    args = parser.parse_args(argv)
    try:
        manifest = Manifest.read(args.manifest)
        lines, status = run(manifest, args)
    except (OSError, ValueError, KeyError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        print(f"pfsManifest.py: error: {message}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    if args.command == "validate":
        if status:
            print(f"pfsManifest.py: {len(lines)} problem(s) in {manifest.path}", file=sys.stderr)
        else:
            print(
                f"pfsManifest.py: OK: {len(manifest.rawFiles())} raw files and "
                f"{len(manifest.allVisits())} visits with pfsConfig",
                file=sys.stderr,
            )
    return status


if __name__ == "__main__":
    sys.exit(main())
