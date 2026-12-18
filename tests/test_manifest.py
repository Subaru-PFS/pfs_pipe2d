"""Tests for pfs.pipe2d.manifest"""

import datetime
import os
import subprocess
import sys
import textwrap

import pytest
import yaml

from pfs.pipe2d.manifest import Manifest, formatProfileGroup, main, parseCamera, parseVisits, rawFilename

MANIFEST = """
name: test
instrument: lsst.obs.pfs.PrimeFocusSpectrograph
instrumentName: PFS
validity:
  begin: "2026-10-15T00:00:00"
  end: "2026-12-01T00:00:00"
cameras: [b1, r1]
raw:
  sps: raw/sps
  pfsConfig: raw/pfsConfig
  ramps: raw/ramps
steps:
  bias:
    visits: "100..102"
  bootstrap:
    visits: [110, 111]
    config:
      - "bootstrap:targetType=[ENGINEERING]"
    cameraConfig:
      b1: ["bootstrap:spectralOffset=-10"]
      r1: ["bootstrap:spectralOffset=-5"]
  fiberProfiles:
    groups:
      - {bright: "120..126:2", dark: "118..119"}
      - {bright: [130, 132], dark: 128}
  science:
    visits: [140, "141..142"]
    config: ["reduceExposure:doApplySkyNorms=False"]
  redOnly:
    cameras: [r1]
    visits: 150
checks:
  maxWallTime: 1200
  baseline: checks/baseline.json
"""


def writeManifest(directory, text=MANIFEST, **updates):
    """Write a manifest file, optionally modifying top-level keys

    Parameters
    ----------
    directory : `pathlib.Path`
        Directory in which to write.
    text : `str`, optional
        YAML text of the manifest.
    **updates
        Top-level keys to replace (a value of `None` deletes the key).

    Returns
    -------
    path : `str`
        Path of the manifest file.
    """
    data = yaml.safe_load(text)
    for key, value in updates.items():
        if value is None:
            del data[key]
        else:
            data[key] = value
    path = os.path.join(directory, "manifest.yaml")
    with open(path, "w") as fd:
        yaml.safe_dump(data, fd, sort_keys=False)
    return path


def updateStep(directory, step, contents):
    """Write a manifest with a single step replaced

    Parameters
    ----------
    directory : `pathlib.Path`
        Directory in which to write.
    step : `str`
        Name of step to replace.
    contents : `dict`
        Contents of the step.

    Returns
    -------
    path : `str`
        Path of the manifest file.
    """
    steps = yaml.safe_load(MANIFEST)["steps"]
    steps[step] = contents
    return writeManifest(directory, steps=steps)


@pytest.fixture
def manifest(tmp_path):
    return Manifest.read(writeManifest(tmp_path))


def populate(manifest, skipRaw=(), skipPfsConfig=()):
    """Create empty raw and pfsConfig files for a manifest

    Parameters
    ----------
    manifest : `Manifest`
        Manifest for which to create files.
    skipRaw : iterable of `str`
        Basenames of raw files not to create.
    skipPfsConfig : iterable of `int`
        Visits for which not to create a pfsConfig file.
    """
    for path in manifest.rawFiles():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.basename(path) not in skipRaw:
            open(path, "w").close()
    pfsConfigDir = manifest.resolve("raw.pfsConfig")
    os.makedirs(pfsConfigDir, exist_ok=True)
    for visit in manifest.allVisits():
        if visit not in skipPfsConfig:
            open(os.path.join(pfsConfigDir, "pfsConfig-0x0123456789abcdef-%06d.fits" % visit), "w").close()


def runMain(capsys, *argv):
    """Run the CLI, returning exit status, stdout lines and stderr"""
    status = main([str(arg) for arg in argv])
    captured = capsys.readouterr()
    return status, captured.out.splitlines(), captured.err


class TestParseVisits:
    @pytest.mark.parametrize(
        "spec, expected",
        [
            (123, [123]),
            ("123", [123]),
            ("1..3", [1, 2, 3]),
            ("1..7:3", [1, 4, 7]),
            ("1..8:3", [1, 4, 7]),
            ("5..5", [5]),
            (" 1 .. 3 ", [1, 2, 3]),
            ([5, "1..3", 2], [1, 2, 3, 5]),
            (["10..12", "11..13"], [10, 11, 12, 13]),
            ((3, 1), [1, 3]),
        ],
    )
    def testGood(self, spec, expected):
        assert parseVisits(spec) == expected

    @pytest.mark.parametrize(
        "spec",
        [
            "3..1",
            "1..3:0",
            "1...3",
            "1..3:",
            "a..b",
            "1^2",
            "",
            [],
            [[1, 2]],
            None,
            1.5,
            True,
            -1,
            {"a": 1},
        ],
    )
    def testBad(self, spec):
        with pytest.raises(ValueError):
            parseVisits(spec)


class TestCameras:
    def testParseCamera(self):
        assert parseCamera("b1") == ("b", 1)
        assert parseCamera("m4") == ("m", 4)
        for bad in ("x1", "b5", "b", "b12", "B1", 1):
            with pytest.raises(ValueError):
                parseCamera(bad)

    def testRawFilename(self):
        assert rawFilename(152324, "b1") == "PFSA15232411.fits"
        assert rawFilename(152324, "r1") == "PFSA15232412.fits"
        assert rawFilename(152324, "m3") == "PFSA15232434.fits"
        assert rawFilename(152324, "n2") == "PFSB15232423.fits"
        assert rawFilename(12, "b1") == "PFSA00001211.fits"


class TestManifest:
    def testAttributes(self, manifest, tmp_path):
        assert manifest.path == os.path.join(str(tmp_path), "manifest.yaml")
        assert manifest.directory == str(tmp_path)
        assert manifest.name == "test"
        assert manifest.instrument == "lsst.obs.pfs.PrimeFocusSpectrograph"
        assert manifest.instrumentName == "PFS"
        assert manifest.cameras == ["b1", "r1"]
        assert manifest.validity == ("2026-10-15T00:00:00", "2026-12-01T00:00:00")
        assert list(manifest.steps) == ["bias", "bootstrap", "fiberProfiles", "science", "redOnly"]
        assert manifest.checks == {"maxWallTime": 1200, "baseline": "checks/baseline.json"}

    def testRelativePath(self, tmp_path, monkeypatch):
        writeManifest(tmp_path)
        monkeypatch.chdir(tmp_path)
        manifest = Manifest.read("manifest.yaml")
        assert manifest.directory == str(tmp_path)
        assert manifest.resolve("raw.sps") == os.path.join(str(tmp_path), "raw", "sps")

    def testVisits(self, manifest):
        assert manifest.visits("bias") == [100, 101, 102]
        assert manifest.visits("science") == [140, 141, 142]
        assert manifest.visits("fiberProfiles") == [118, 119, 120, 122, 124, 126, 128, 130, 132]
        assert manifest.allVisits("bias") == [100, 101, 102]
        assert manifest.allVisits()[:3] == [100, 101, 102]
        assert len(manifest.allVisits()) == 3 + 2 + 9 + 3 + 1
        with pytest.raises(KeyError):
            manifest.visits("unknown")

    def testProfileGroups(self, manifest):
        groups = manifest.profileGroups()
        assert groups == [
            {"bright": [120, 122, 124, 126], "dark": [118, 119]},
            {"bright": [130, 132], "dark": [128]},
        ]
        assert [formatProfileGroup(gg) for gg in groups] == [
            "--bright 120^122^124^126 --dark 118^119",
            "--bright 130^132 --dark 128",
        ]
        assert formatProfileGroup({"bright": [1, 2], "dark": []}) == "--bright 1^2"
        with pytest.raises(KeyError):
            manifest.profileGroups("bias")

    def testStepCameras(self, manifest):
        assert manifest.stepCameras("bias") == ["b1", "r1"]
        assert manifest.stepCameras("redOnly") == ["r1"]

    def testCameraWhere(self, manifest):
        assert manifest.cameraWhere() == "(arm IN ('b', 'r') AND spectrograph IN (1))"
        assert manifest.cameraWhere(["r1"]) == "(arm IN ('r') AND spectrograph IN (1))"
        # Full product
        full = ["b1", "r1", "b3", "r3"]
        assert manifest.cameraWhere(full) == "(arm IN ('b', 'r') AND spectrograph IN (1, 3))"
        # Not a full product
        assert manifest.cameraWhere(["b1", "r3"]) == (
            "((arm = 'b' AND spectrograph = 1) OR (arm = 'r' AND spectrograph = 3))"
        )
        assert manifest.cameraWhere(["b1", "r1", "r3"]) == (
            "((arm = 'b' AND spectrograph = 1) OR (arm = 'r' AND spectrograph = 1) OR "
            "(arm = 'r' AND spectrograph = 3))"
        )
        with pytest.raises(ValueError):
            manifest.cameraWhere([])
        with pytest.raises(ValueError):
            manifest.cameraWhere(["x9"])

    def testWhere(self, manifest):
        assert manifest.where("bias") == (
            "instrument = 'PFS' AND visit IN (100, 101, 102) AND (arm IN ('b', 'r') AND spectrograph IN (1))"
        )
        assert manifest.where("bootstrap", "b1") == (
            "instrument = 'PFS' AND visit IN (110, 111) AND (arm IN ('b') AND spectrograph IN (1))"
        )
        assert manifest.where("redOnly") == (
            "instrument = 'PFS' AND visit IN (150) AND (arm IN ('r') AND spectrograph IN (1))"
        )
        with pytest.raises(ValueError):
            manifest.where("redOnly", "b1")  # Camera not in step
        with pytest.raises(KeyError):
            manifest.where("unknown")

    def testWhereParses(self, manifest):
        """The WHERE clauses must be parseable by the butler"""
        parser = pytest.importorskip("lsst.daf.butler.queries.expressions.parser")
        for where in (
            manifest.where("bias"),
            manifest.where("bootstrap", "r1"),
            manifest.cameraWhere(["b1", "r3"]),
        ):
            assert parser.ParserYacc().parse(where) is not None

    def testConfig(self, manifest):
        assert manifest.config("bias") == []
        assert manifest.config("bootstrap") == ["bootstrap:targetType=[ENGINEERING]"]
        assert manifest.config("bootstrap", "b1") == [
            "bootstrap:targetType=[ENGINEERING]",
            "bootstrap:spectralOffset=-10",
        ]
        assert manifest.config("bootstrap", "r1") == [
            "bootstrap:targetType=[ENGINEERING]",
            "bootstrap:spectralOffset=-5",
        ]
        assert manifest.config("science", "b1") == ["reduceExposure:doApplySkyNorms=False"]
        with pytest.raises(ValueError):
            manifest.config("redOnly", "b1")
        # Config must not be modified by repeated calls
        manifest.config("bootstrap", "b1")
        assert manifest.config("bootstrap") == ["bootstrap:targetType=[ENGINEERING]"]

    def testGetResolve(self, manifest, tmp_path):
        assert manifest.get("validity.begin") == "2026-10-15T00:00:00"
        assert manifest.get("steps.bootstrap.visits") == [110, 111]
        assert manifest.get("steps.bootstrap.visits.1") == 111
        assert manifest.get("checks.maxWallTime") == 1200
        for key in ("nope", "raw.nope", "steps.bootstrap.visits.5", "name.sub"):
            with pytest.raises(KeyError):
                manifest.get(key)
        assert manifest.resolve("raw.sps") == os.path.join(str(tmp_path), "raw", "sps")
        assert manifest.resolve("checks.baseline") == os.path.join(str(tmp_path), "checks", "baseline.json")
        with pytest.raises(ValueError):
            manifest.resolve("checks.maxWallTime")

    def testFingerprint(self, manifest, tmp_path):
        base = {step: manifest.fingerprint([step]) for step in ("bias", "bootstrap", "science", "checks")}
        assert len(set(base.values())) == len(base)
        assert all(len(value) == 16 for value in base.values())
        assert manifest.fingerprint(["bootstrap", "bias"]) != base["bias"]

        def fingerprints(path):
            other = Manifest.read(path)
            return {step: other.fingerprint([step]) for step in base}

        directory = tmp_path / "other"
        directory.mkdir()
        # Reformatting and the cosmetic or location keys change nothing
        assert fingerprints(writeManifest(directory, title="Other title", dataRoot="/elsewhere")) == base
        data = yaml.safe_load(MANIFEST)
        with open(directory / "manifest.yaml", "w") as fd:
            yaml.safe_dump(data, fd, sort_keys=True, default_flow_style=True)
        assert fingerprints(directory / "manifest.yaml") == base
        # A step's section affects only that step
        changed = fingerprints(updateStep(directory, "bootstrap", {"visits": [110, 112]}))
        assert changed["bootstrap"] != base["bootstrap"]
        assert {step: changed[step] for step in ("bias", "science", "checks")} == {
            step: base[step] for step in ("bias", "science", "checks")
        }
        # The checks section affects only the checks
        changed = fingerprints(writeManifest(directory, checks={"maxWallTime": 999}))
        assert changed["checks"] != base["checks"]
        assert changed["bias"] == base["bias"]
        # Common contents affect every step
        changed = fingerprints(
            writeManifest(directory, validity={"begin": "2026-10-16T00:00:00", "end": "2026-12-01T00:00:00"})
        )
        assert all(changed[step] != base[step] for step in base)

    def testFingerprintDefinitions(self, manifest, tmp_path):
        base = manifest.fingerprint(["ingest"], definitions=True)
        assert base != manifest.fingerprint(["ingest"])
        directory = tmp_path / "other"
        directory.mkdir()

        def changed(step, contents):
            return Manifest.read(updateStep(directory, step, contents)).fingerprint(["ingest"], True)

        # Visits, cameras and groups of any step change it
        assert changed("science", {"visits": [140, 141, 143]}) != base
        assert changed("science", {"visits": [140, 141, 142], "cameras": ["b1"]}) != base
        steps = yaml.safe_load(MANIFEST)["steps"]
        groups = steps["fiberProfiles"]["groups"]
        regrouped = [
            {"bright": groups[0]["bright"], "dark": 128},
            {"bright": groups[1]["bright"], "dark": "118..119"},
        ]
        assert changed("fiberProfiles", {"groups": regrouped}) != base
        # The same visits written differently, or other config, don't
        assert changed("science", {"visits": [140, 141, 142], "config": steps["science"]["config"]}) == base
        assert changed("bootstrap", {**steps["bootstrap"], "config": ["bootstrap:other=1"]}) == base

    def testRawFiles(self, manifest, tmp_path):
        sps = os.path.join(str(tmp_path), "raw", "sps")
        assert manifest.rawFiles("bias") == [
            os.path.join(sps, "PFSA%06d%d%d.fits" % (visit, 1, armNum))
            for visit in (100, 101, 102)
            for armNum in (1, 2)
        ]
        assert manifest.rawFiles("redOnly") == [os.path.join(sps, "PFSA00015012.fits")]
        assert len(manifest.rawFiles()) == 2 * (3 + 2 + 9 + 3) + 1

    def testRawFilesNir(self, tmp_path):
        path = writeManifest(tmp_path, cameras=["b1", "n1"], steps={"bias": {"visits": "100..101"}})
        manifest = Manifest.read(path)
        assert manifest.rawFiles("bias") == [
            os.path.join(str(tmp_path), "raw", "ramps", "PFSB00010013.fits"),
            os.path.join(str(tmp_path), "raw", "ramps", "PFSB00010113.fits"),
            os.path.join(str(tmp_path), "raw", "sps", "PFSA00010011.fits"),
            os.path.join(str(tmp_path), "raw", "sps", "PFSA00010111.fits"),
        ]

    def testValidate(self, manifest, tmp_path):
        assert any("Missing directory" in problem for problem in manifest.validate())
        populate(manifest)
        assert manifest.validate() == []

        os.remove(os.path.join(str(tmp_path), "raw", "sps", "PFSA00010112.fits"))
        os.remove(os.path.join(str(tmp_path), "raw", "pfsConfig", "pfsConfig-0x0123456789abcdef-000140.fits"))
        open(os.path.join(str(tmp_path), "raw", "pfsConfig", "pfsConfig-0xfedcba9876543210-000150.fits"), "w")
        problems = manifest.validate()
        assert len(problems) == 3
        assert "PFSA00010112.fits" in problems[0]
        assert "visit 140" in problems[1]
        assert "Multiple pfsConfig files for visit 150" in problems[2]

    def testUnquotedValidity(self, tmp_path):
        text = MANIFEST.replace('"2026-10-15T00:00:00"', "2026-10-15T00:00:00").replace(
            '"2026-12-01T00:00:00"', "2026-12-01"
        )
        path = os.path.join(str(tmp_path), "manifest.yaml")
        with open(path, "w") as fd:
            fd.write(text)
        manifest = Manifest.read(path)
        assert manifest.validity == ("2026-10-15T00:00:00", "2026-12-01")

    def testExtraKeys(self, tmp_path):
        """Unknown top-level keys are allowed (e.g., for the weekly)"""
        manifest = Manifest.read(writeManifest(tmp_path, nirDark={"visits": [1, 2]}))
        assert manifest.get("nirDark.visits") == [1, 2]

    def testPipeline(self, tmp_path):
        manifest = Manifest.read(updateStep(tmp_path, "bias", {"visits": 1, "pipeline": "/path/bias.yaml"}))
        assert manifest.steps["bias"]["pipeline"] == "/path/bias.yaml"

    @pytest.mark.parametrize(
        "updates, message",
        [
            ({"name": None}, "Missing required key: name"),
            ({"name": 3}, "name has the wrong type"),
            ({"cameras": []}, "cameras must not be empty"),
            ({"cameras": ["b1", "x1"]}, "Invalid camera"),
            ({"cameras": ["b1", "b1"]}, "Duplicate cameras"),
            ({"cameras": ["b1", "n1"], "raw": {"sps": "a", "pfsConfig": "b"}}, "raw.ramps"),
            ({"validity": {"begin": "2026-10-15"}}, "validity.end"),
            ({"validity": {"begin": "2026-12-15", "end": "2026-10-01"}}, "must be before"),
            ({"validity": {"begin": "yesterday", "end": "2026-10-01"}}, "not a valid ISO-format time"),
            ({"validity": {"begin": "2026-10-15T00:00:00Z", "end": "2026-12-01"}}, "without a timezone"),
            ({"validity": {"begin": "2026-10-15", "end": "2026-12-01T00:00:00+00:00"}}, "without a timezone"),
            (
                {
                    "validity": {
                        "begin": datetime.datetime(2026, 10, 15, tzinfo=datetime.timezone.utc),
                        "end": "2026-12-01",
                    }
                },
                "without a timezone",
            ),
            ({"raw": {"sps": "raw/sps"}}, "raw.pfsConfig"),
            ({"steps": None}, "Missing required key: steps"),
            ({"steps": []}, "steps has the wrong type"),
            ({"steps": {"bias": [1, 2]}}, "steps.bias must be a mapping"),
            ({"steps": {"bias": {"visits": "3..1"}}}, "steps.bias.visits"),
            ({"steps": {"bias": {"visits": 1, "cameras": ["b3"]}}}, "not in top-level cameras"),
            ({"steps": {"bias": {"visits": 1, "cameras": []}}}, "must not be empty"),
            ({"steps": {"bias": {"visits": 1, "config": "a:b=c"}}}, "steps.bias.config must be a list"),
            ({"steps": {"bias": {"visits": 1, "config": [1]}}}, "steps.bias.config must be a list"),
            ({"steps": {"bias": {"visits": 1, "cameraConfig": ["a"]}}}, "cameraConfig must be a mapping"),
            (
                {"steps": {"bias": {"visits": 1, "cameraConfig": {"b3": ["a:b=c"]}}}},
                "nor an arm of the step cameras",
            ),
            (
                {"steps": {"bias": {"visits": 1, "cameras": ["r1"], "cameraConfig": {"b1": ["a:b=c"]}}}},
                "nor an arm of the step cameras",
            ),
            ({"steps": {"bias": {"visits": 1, "cameraConfig": {"b1": "a:b=c"}}}}, "must be a list"),
            ({"steps": {"bias": {"visits": 1, "pipeline": 3}}}, "pipeline must be a string"),
            ({"steps": {"fp": {"groups": []}}}, "groups must be a non-empty list"),
            ({"steps": {"fp": {"groups": [{"dark": 1}]}}}, "'bright' key"),
            ({"steps": {"fp": {"groups": [{"bright": 1, "other": 2}]}}}, "unknown keys"),
            ({"steps": {"fp": {"groups": [{"bright": "5..1"}]}}}, "steps.fp.groups[0].bright"),
            (
                {"steps": {"fp": {"groups": [{"bright": 1, "dark": 2}, {"bright": 3}]}}},
                "either all groups or none",
            ),
            ({"checks": [1]}, "checks must be a mapping"),
        ],
    )
    def testInvalid(self, tmp_path, updates, message):
        path = writeManifest(tmp_path, **updates)
        with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("]", r"\]")) as info:
            Manifest.read(path)
        assert path in str(info.value)

    def testNotMapping(self, tmp_path):
        path = os.path.join(str(tmp_path), "manifest.yaml")
        with open(path, "w") as fd:
            fd.write("- just\n- a list\n")
        with pytest.raises(ValueError, match="does not contain a mapping"):
            Manifest.read(path)
        with open(path, "w") as fd:
            fd.write("name: [unclosed\n")
        with pytest.raises(ValueError, match="Unable to parse"):
            Manifest.read(path)


class TestCli:
    def testCameras(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "cameras") == (0, ["b1 r1"], "")
        assert runMain(capsys, path, "cameras", "--step", "redOnly") == (0, ["r1"], "")

    def testVisits(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "visits", "bias") == (0, ["100 101 102"], "")
        status, out, err = runMain(capsys, path, "visits", "unknown")
        assert status == 1
        assert out == []
        assert "Unknown step 'unknown'" in err

    def testWhere(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        status, out, _ = runMain(capsys, path, "where", "bootstrap", "--camera", "r1")
        assert status == 0
        assert out == [
            "instrument = 'PFS' AND visit IN (110, 111) AND (arm IN ('r') AND spectrograph IN (1))"
        ]
        status, out, err = runMain(capsys, path, "where", "redOnly", "--camera", "b1")
        assert status == 1
        assert "not used by step" in err

    def testCameraWhere(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "cameraWhere") == (
            0,
            ["(arm IN ('b', 'r') AND spectrograph IN (1))"],
            "",
        )
        assert runMain(capsys, path, "cameraWhere", "--step", "redOnly") == (
            0,
            ["(arm IN ('r') AND spectrograph IN (1))"],
            "",
        )
        assert runMain(capsys, path, "cameraWhere", "--camera", "b1") == (
            0,
            ["(arm IN ('b') AND spectrograph IN (1))"],
            "",
        )
        assert runMain(capsys, path, "cameraWhere", "--camera", "b3")[0] == 1
        assert runMain(capsys, path, "cameraWhere", "--step", "redOnly", "--camera", "b1")[0] == 1

    def testConfig(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "config", "bias") == (0, [], "")
        assert runMain(capsys, path, "config", "bootstrap", "--camera", "b1") == (
            0,
            ["bootstrap:targetType=[ENGINEERING]", "bootstrap:spectralOffset=-10"],
            "",
        )

    def testProfiles(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "profiles") == (
            0,
            ["--bright 120^122^124^126 --dark 118^119", "--bright 130^132 --dark 128"],
            "",
        )
        assert runMain(capsys, path, "profiles", "--step", "bias")[0] == 1

    def testProfilesSyntax(self, tmp_path, capsys):
        """Output must be parsed by drp_stella's parser as intended"""
        visits = pytest.importorskip("pfs.drp.stella.utils.visits")
        path = writeManifest(tmp_path)
        _, out, _ = runMain(capsys, path, "profiles")
        bright = []
        dark = []
        for line in out:
            args = line.split()
            bright += [
                visits.parseIntegerList(vv) for flag, vv in zip(args[::2], args[1::2]) if flag == "--bright"
            ]
            dark += [
                visits.parseIntegerList(vv) for flag, vv in zip(args[::2], args[1::2]) if flag == "--dark"
            ]
        assert bright == [[120, 122, 124, 126], [130, 132]]
        assert dark == [[118, 119], [128]]

    def testGetPath(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        assert runMain(capsys, path, "get", "validity.end") == (0, ["2026-12-01T00:00:00"], "")
        assert runMain(capsys, path, "get", "cameras") == (0, ["b1 r1"], "")
        assert runMain(capsys, path, "get", "checks.maxWallTime") == (0, ["1200"], "")
        assert runMain(capsys, path, "get", "raw") == (
            0,
            ['{"sps": "raw/sps", "pfsConfig": "raw/pfsConfig", "ramps": "raw/ramps"}'],
            "",
        )
        assert runMain(capsys, path, "get", "nope")[0] == 1
        assert runMain(capsys, path, "path", "raw.pfsConfig") == (
            0,
            [os.path.join(str(tmp_path), "raw", "pfsConfig")],
            "",
        )

    def testRawFilesValidate(self, tmp_path, capsys):
        path = writeManifest(tmp_path)
        manifest = Manifest.read(path)
        status, out, _ = runMain(capsys, path, "rawFiles", "--step", "bias")
        assert status == 0
        assert out == manifest.rawFiles("bias")
        status, out, _ = runMain(capsys, path, "rawFiles")
        assert out == manifest.rawFiles()

        populate(manifest, skipRaw=["PFSA00014011.fits"], skipPfsConfig=[150])
        status, out, err = runMain(capsys, path, "validate")
        assert status == 1
        assert len(out) == 2
        assert "PFSA00014011.fits" in out[0]
        assert "visit 150" in out[1]
        assert "2 problem(s)" in err

        open(os.path.join(str(tmp_path), "raw", "sps", "PFSA00014011.fits"), "w").close()
        open(os.path.join(str(tmp_path), "raw", "pfsConfig", "pfsConfig-0x0-000150.fits"), "w").close()
        status, out, err = runMain(capsys, path, "validate")
        assert (status, out) == (0, [])
        assert "OK" in err

    def testErrors(self, tmp_path, capsys):
        status, out, err = runMain(capsys, os.path.join(str(tmp_path), "missing.yaml"), "cameras")
        assert status == 1
        assert out == []
        assert "error" in err
        path = writeManifest(tmp_path, name=None)
        status, out, err = runMain(capsys, path, "cameras")
        assert status == 1
        assert "Missing required key: name" in err
        with pytest.raises(SystemExit) as info:
            main([path, "noSuchCommand"])
        assert info.value.code == 2

    def testSubprocess(self, tmp_path):
        """Run the CLI as a separate process, as shell scripts will"""
        path = writeManifest(tmp_path)
        result = subprocess.run(
            [sys.executable, "-m", "pfs.pipe2d.manifest", path, "config", "bootstrap", "--camera", "r1"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout == textwrap.dedent("""\
            bootstrap:targetType=[ENGINEERING]
            bootstrap:spectralOffset=-5
            """)
        assert result.stderr == ""
        result = subprocess.run(
            [sys.executable, "-m", "pfs.pipe2d.manifest", path, "visits", "unknown"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert result.stdout == ""


def testDataManifest():
    """Check the real manifest in drp_stella_data, if available"""
    directory = os.environ.get("DRP_STELLA_DATA_DIR")
    if not directory or not os.path.exists(os.path.join(directory, "manifest.yaml")):
        pytest.skip("drp_stella_data manifest not available")
    manifest = Manifest.read(os.path.join(directory, "manifest.yaml"))
    assert manifest.cameras
    assert manifest.profileGroups()
    for step in manifest.steps:
        assert manifest.visits(step)
        manifest.where(step)


CAMERA_VISITS = """
  imagePsf:
    cameraVisits:
      b1: [7, 11]
      r1: 7
"""


class TestCameraVisits:
    """Steps with different visits for each camera"""

    @pytest.fixture
    def cvManifest(self, tmp_path):
        path = tmp_path / "manifest.yaml"
        path.write_text(MANIFEST.replace("steps:\n", "steps:" + CAMERA_VISITS, 1))
        return Manifest.read(str(path))

    def testVisits(self, cvManifest):
        assert cvManifest.visits("imagePsf") == [7, 11]
        assert cvManifest.visits("imagePsf", "b1") == [7, 11]
        assert cvManifest.visits("imagePsf", "r1") == [7]

    def testWhere(self, cvManifest):
        where = cvManifest.where("imagePsf")
        assert where == (
            "instrument = 'PFS' AND ((visit IN (7, 11) AND (arm IN ('b') AND spectrograph IN (1))) OR "
            "(visit IN (7) AND (arm IN ('r') AND spectrograph IN (1))))"
        )
        assert cvManifest.where("imagePsf", "r1") == (
            "instrument = 'PFS' AND visit IN (7) AND (arm IN ('r') AND spectrograph IN (1))"
        )

    def testRawFiles(self, cvManifest):
        names = [os.path.basename(path) for path in cvManifest.rawFiles("imagePsf")]
        assert names == ["PFSA00000711.fits", "PFSA00000712.fits", "PFSA00001111.fits"]

    def testDefaultVisits(self, tmp_path):
        """Cameras without cameraVisits use the step's visits"""
        path = tmp_path / "manifest.yaml"
        text = CAMERA_VISITS.replace("      r1: 7\n", "")
        text = text.replace("    cameraVisits:", "    visits: 7\n    cameraVisits:")
        path.write_text(MANIFEST.replace("steps:\n", "steps:" + text, 1))
        manifest = Manifest.read(str(path))
        assert manifest.visits("imagePsf", "r1") == [7]
        assert manifest.visits("imagePsf", "b1") == [7, 11]

    @pytest.mark.parametrize(
        "text",
        [
            "  imagePsf:\n    cameraVisits: {b1: [7]}\n",  # r1 has no visits
            "  imagePsf:\n    cameraVisits: {n1: [7]}\n",  # Not a step camera
            "  imagePsf:\n    cameraVisits: [7]\n",
            "  imagePsf:\n    cameraVisits: {b1: 'x', r1: 7}\n",
            "  imagePsf:\n    cameraVisits: {b1: 7, r1: 7}\n    groups: [{bright: 8}]\n",
        ],
    )
    def testBad(self, tmp_path, text):
        path = tmp_path / "manifest.yaml"
        path.write_text(MANIFEST.replace("steps:\n", "steps:\n" + text, 1))
        with pytest.raises(ValueError):
            Manifest.read(str(path))

    def testVisitsAndGroups(self, tmp_path):
        """A step with both visits and groups uses both for every camera"""
        path = tmp_path / "manifest.yaml"
        text = "  fp:\n    visits: 1\n    groups: [{bright: [10, 11], dark: 12}]\n"
        path.write_text(MANIFEST.replace("steps:\n", "steps:\n" + text, 1))
        manifest = Manifest.read(str(path))
        assert manifest.visits("fp", "b1") == [1, 10, 11, 12]
        assert "visit IN (1, 10, 11, 12)" in manifest.where("fp")
        assert len(manifest.rawFiles("fp")) == 8

    def testCli(self, cvManifest, capsys):
        assert main([cvManifest.path, "visits", "imagePsf", "--camera", "r1"]) == 0
        assert capsys.readouterr().out.strip() == "7"


WEEKLY = """
name: weekly
title: weekly test
instrument: lsst.obs.pfs.PrimeFocusSpectrograph
instrumentName: PFS
dataRoot: "${PFS_TEST_DATA_ROOT}/data"
validity:
  begin: "2026-10-15T00:00:00"
  end: "2026-12-01T00:00:00"
cameras: [b1, r1, m1, n1, b3, n3]
raw:
  sps: raw/sps
  pfsConfig: raw/pfsConfig
  ramps: raw/ramps
calibs:
  nirDark:
    - {path: calibs/nirDark}
    - {type: nirDark_irp4, path: calibs/nirDark, cameras: [n3]}
  makePfsCalibs: [badRefPixels, h4Linearity]
steps:
  bootstrap:
    visits: [10, 11]
    cameraVisits:
      m: [12, 13]
      n3: [14]
    cameraConfig:
      b: ["bootstrap:spectralOffset=-10"]
      b3: ["bootstrap:spectralOffset=-3"]
  fiberProfiles:
    groups:
      - {bright: "20..22", dark: 19, cameras: [b, r, n]}
      - {bright: "30..32", dark: 29, cameras: [m]}
      - {bright: "40..41", dark: 39, cameras: [b, r]}
      - {bright: "50..51", dark: 49, cameras: [n1, n3]}
"""


class TestWeekly:
    """Features used by the weekly: arm keys, group cameras, dataRoot, calibs"""

    @pytest.fixture
    def weekly(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PFS_TEST_DATA_ROOT", str(tmp_path / "root"))
        path = tmp_path / "manifest.yaml"
        path.write_text(WEEKLY)
        return Manifest.read(str(path))

    def testTitle(self, weekly, manifest):
        assert weekly.title == "weekly test"
        assert manifest.title == "integration test"

    def testArmVisits(self, weekly):
        assert weekly.visits("bootstrap", "b1") == [10, 11]
        assert weekly.visits("bootstrap", "m1") == [12, 13]
        assert weekly.visits("bootstrap", "n1") == [10, 11]
        assert weekly.visits("bootstrap", "n3") == [14]
        assert weekly.visits("bootstrap") == [10, 11, 12, 13, 14]
        names = {os.path.basename(path) for path in weekly.rawFiles("bootstrap")}
        assert "PFSA00001214.fits" in names  # m1
        assert "PFSA00001012.fits" in names  # r1
        assert "PFSA00001212.fits" not in names  # r1 doesn't have the m visits
        assert "PFSB00001433.fits" in names  # n3
        assert "PFSB00001033.fits" not in names

    def testArmConfig(self, weekly):
        assert weekly.config("bootstrap", "b1") == ["bootstrap:spectralOffset=-10"]
        assert weekly.config("bootstrap", "b3") == [
            "bootstrap:spectralOffset=-10",
            "bootstrap:spectralOffset=-3",
        ]
        assert weekly.config("bootstrap", "r1") == []

    def testGroups(self, weekly):
        assert weekly.visits("fiberProfiles", "m1") == [29, 30, 31, 32]
        assert weekly.visits("fiberProfiles", "b1") == [19, 20, 21, 22, 39, 40, 41]
        assert weekly.visits("fiberProfiles", "n1") == [19, 20, 21, 22, 49, 50, 51]
        assert len(weekly.profileGroups()) == 4
        assert weekly.profileGroups(camera="m1") == [{"bright": [30, 31, 32], "dark": [29]}]
        runs = weekly.profileRuns()
        assert [run.cameras for run in runs] == [["b1", "r1", "b3"], ["n1", "n3"], ["m1"]]
        assert [[group["bright"][0] for group in run.groups] for run in runs] == [[20, 40], [20, 50], [30]]

    def testSingleRun(self, manifest):
        runs = manifest.profileRuns()
        assert len(runs) == 1
        assert runs[0].cameras == ["b1", "r1"]
        assert runs[0].groups == manifest.profileGroups()

    def testDataRoot(self, weekly, tmp_path):
        assert weekly.dataRoot == str(tmp_path / "root" / "data")
        assert weekly.resolve("raw.sps") == str(tmp_path / "root" / "data" / "raw" / "sps")

    def testDataRootUnset(self, weekly, monkeypatch):
        monkeypatch.delenv("PFS_TEST_DATA_ROOT")
        with pytest.raises(ValueError, match="isn't set"):
            weekly.dataRoot
        problems = weekly.validate()
        assert len(problems) == 1 and "isn't set" in problems[0]

    def testCalibs(self, weekly, tmp_path):
        assert weekly.makePfsCalibs == ["badRefPixels", "h4Linearity"]
        directory = str(tmp_path / "root" / "data" / "calibs" / "nirDark")
        assert weekly.calibFiles("nirDark") == [
            ("nirDark", "n1", os.path.join(directory, "nirDark-n1.fits")),
            ("nirDark", "n3", os.path.join(directory, "nirDark-n3.fits")),
            ("nirDark_irp4", "n3", os.path.join(directory, "nirDark_irp4-n3.fits")),
        ]

    def testValidate(self, weekly, tmp_path):
        problems = weekly.validate()
        assert any("raw.ramps" in pp for pp in problems)
        assert any("Missing nirDark_irp4 for n3" in pp for pp in problems)

    def testCli(self, weekly, capsys):
        assert main([weekly.path, "profileRuns"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == "b1 r1 b3\t--bright 20^21^22 --dark 19 --bright 40^41 --dark 39"
        assert lines[2] == "m1\t--bright 30^31^32 --dark 29"
        assert main([weekly.path, "profiles", "--camera", "m1"]) == 0
        assert capsys.readouterr().out.strip() == "--bright 30^31^32 --dark 29"
        assert main([weekly.path, "calibFiles", "nirDark"]) == 0
        assert capsys.readouterr().out.splitlines()[0].startswith("nirDark n1 /")
        assert main([weekly.path, "cameraWhere", "--cameras", "b1 r1 b3"]) == 0
        assert capsys.readouterr().out.strip() == (
            "((arm = 'b' AND spectrograph = 1) OR (arm = 'b' AND spectrograph = 3) OR "
            "(arm = 'r' AND spectrograph = 1))"
        )
        assert main([weekly.path, "cameraWhere", "--cameras", "b2"]) == 1
        capsys.readouterr()
        assert main([weekly.path, "get", "title"]) == 0
        assert capsys.readouterr().out.strip() == "weekly test"

    @pytest.mark.parametrize(
        "old, new",
        [
            ("      m: [12, 13]", "      x: [12, 13]"),  # Not an arm
            ("      m: [12, 13]", "      m3: [12, 13]"),  # Not a camera of the step
            ("calibs/nirDark, cameras: [n3]}", "calibs/nirDark, cameras: [b1]}"),  # Not an n camera
            ("{path: calibs/nirDark}", "{type: dark, path: calibs/nirDark}"),
            ("{path: calibs/nirDark}", "{path: calibs/nirDark, cameras: [n3], type: nirDark_irp4}"),  # Dup
            ("dark: 29, cameras: [m]}", "dark: 29, cameras: [r]}"),  # m1 has no groups
            ('bright: "40..41", dark: 39', 'bright: "40..41"'),  # Darks for some groups only
            ("makePfsCalibs: [badRefPixels, h4Linearity]", "makePfsCalibs: badRefPixels"),
            ("title: weekly test", "title: ''"),
        ],
    )
    def testBad(self, tmp_path, monkeypatch, old, new):
        monkeypatch.setenv("PFS_TEST_DATA_ROOT", str(tmp_path))
        assert old in WEEKLY
        path = tmp_path / "manifest.yaml"
        path.write_text(WEEKLY.replace(old, new))
        with pytest.raises(ValueError):
            Manifest.read(str(path))
