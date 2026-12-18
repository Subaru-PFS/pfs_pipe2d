"""Tests for etc/stepState.sh: the state of the integration test's steps

The shell functions are exercised through bash, with stand-ins for the
driver's globals and for ``manifest`` (pfsManifest.py) and ``eups``.
"""

import os
import re
import shlex
import subprocess

import pytest

PACKAGE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LIBRARY = os.path.join(PACKAGE_DIR, "etc", "stepState.sh")
DRIVER = os.path.join(PACKAGE_DIR, "bin", "pfs_integration_test.sh")


def readAllSteps():
    """Read the list of steps from the driver"""
    with open(DRIVER) as fd:
        text = fd.read()
    steps = []
    for match in re.finditer(r'^ALL_STEPS\+?="([^"]*)"', text, re.MULTILINE):
        steps += match.group(1).split()
    assert steps, "Can't find ALL_STEPS in the driver"
    return steps


ALL_STEPS = readAllSteps()
DOWNSTREAM_OF_FIBERNORMS = [
    "fiberNorms",
    "fiberNormsQa",
    "observing",
    "observingQa",
    "science",
    "scienceQa",
    "export",
    "checks",
]

PREAMBLE = """
set -eo pipefail
ALL_STEPS={allSteps}
STATE_DIR={work}/state
TIMINGS={work}/timings.tsv
RERUN=weekly
DATASTORE={work}/WEEKLY
FIBER_FRACTION=
MAX_WALL=
die() {{ echo "ERROR: $*" >&2; exit 1; }}
warn() {{ echo "WARNING: $*" >&2; }}
# Fingerprint of each section: FP_<step> if set, else "fp"
manifest() {{
    local name var result=
    [[ "$1" == fingerprint ]] || die "Unexpected manifest command: $*"
    shift
    for name in "$@"; do
        if [[ "$name" == --definitions ]]; then
            result+="definitions=${{FP_definitions:-fp}};"
            continue
        fi
        var="FP_$name"
        result+="$name=${{!var:-fp}};"
    done
    echo "$result"
}}
eups() {{ cat {work}/eups.txt; }}
source {library}
"""


class StepState:
    """Run snippets of shell against the library, in a work directory"""

    def __init__(self, work):
        self.work = str(work)
        with open(os.path.join(self.work, "eups.txt"), "w") as fd:
            fd.write("afw  g1234  current setup\ndrp_stella  LOCAL:/nonexistent  setup\n")
        os.makedirs(os.path.join(self.work, "WEEKLY"))
        open(os.path.join(self.work, "WEEKLY", "butler.yaml"), "w").close()

    def run(self, script, env=None):
        """Run a script after the preamble, returning stdout"""
        preamble = PREAMBLE.format(
            allSteps=shlex.quote(" ".join(ALL_STEPS)), work=shlex.quote(self.work), library=LIBRARY
        )
        result = subprocess.run(
            ["bash", "-c", preamble + script],
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        assert result.returncode == 0, result.stderr
        self.stderr = result.stderr
        return result.stdout

    def stampAll(self, steps=ALL_STEPS, env=None):
        """Record steps as having succeeded, in order"""
        self.run("recordCodeVersions\n" + "".join(f"writeStamp {step}\n" for step in steps), env=env)

    def plan(self, candidates=ALL_STEPS, env=None):
        """Plan a resume; return the steps to run and to keep"""
        output = self.run(
            f"planResume {' '.join(candidates)}\n"
            'echo "RUN:$RUN_STEPS"\n'
            'echo "KEPT: ${KEPT_STEPS[*]}"\n',
            env=env,
        )
        lines = {
            line.split(":")[0]: line.split(":", 1)[1].split()
            for line in output.splitlines()
            if line.startswith(("RUN:", "KEPT:"))
        }
        return lines["RUN"], lines["KEPT"]


@pytest.fixture
def state(tmp_path):
    return StepState(tmp_path)


def downstream(step):
    """Steps from the named step to the end"""
    start = ALL_STEPS.index(step)
    return ALL_STEPS[start:]


def testDependencies(state):
    """Every step depends only on earlier steps, and all but repo on something"""
    output = state.run("".join(f'echo "{step}: $(dependsOn {step})"\n' for step in ALL_STEPS))
    for line in output.splitlines():
        step, deps = line.split(":")
        earlier = ALL_STEPS[: ALL_STEPS.index(step)]
        assert set(deps.split()) <= set(earlier), step
        assert deps.split() or step == "repo", step
    # A step that isn't listed depends on all those before it
    assert state.run("dependsOn science").split() == ["fiberNorms"]
    allSteps = " ".join(ALL_STEPS + ["newStep"])
    assert state.run(f"ALL_STEPS='{allSteps}'; dependsOn newStep").split() == ALL_STEPS


def testFresh(state):
    """Without any stamps, everything runs"""
    run, kept = state.plan()
    assert run == ALL_STEPS
    assert kept == []


def testAllCurrent(state):
    """With every step current, only the checks run"""
    state.stampAll()
    run, kept = state.plan()
    assert run == ["checks"]
    assert kept == ALL_STEPS[:-1]


def testFailedStep(state):
    """A step without a stamp runs, along with what depends on it"""
    state.stampAll()
    state.run("clearStamp fiberNorms")
    run, kept = state.plan()
    assert run == DOWNSTREAM_OF_FIBERNORMS
    assert "detectorMapQa" in kept and "measureFiberProfiles" in kept and "fiberProfilesQa" in kept


def testFailedRun(state):
    """Steps after a failure don't have stamps"""
    stamped = ALL_STEPS[: ALL_STEPS.index("science")]
    stamped.remove("detectorMapQa")  # killed
    state.stampAll(stamped)
    run, kept = state.plan()
    assert run == ["detectorMapQa", "science", "scienceQa", "export", "checks"]
    assert kept == stamped


def testManifestChange(state):
    """Changing a step's manifest section reruns it and what depends on it"""
    state.stampAll()
    run, kept = state.plan(env={"FP_bootstrap": "changed"})
    assert run == downstream("bootstrap")
    assert kept == ALL_STEPS[: ALL_STEPS.index("bootstrap")]
    # A section read by a step other than its own
    run, kept = state.plan(env={"FP_science": "changed"})
    assert "fiberProfilesQa" in run  # science provides its default visit
    assert "fiberNorms" in kept


def testOptionChange(state):
    """Changing an option that affects every step reruns everything"""
    state.stampAll()
    output = state.run("RERUN=other\nplanResume " + " ".join(ALL_STEPS) + '\necho "$RUN_STEPS"\n')
    assert output.split() == ALL_STEPS


def testRerunStep(state):
    """Rerunning a step (new stamp) makes the steps that depend on it stale"""
    state.stampAll()
    state.run("recordCodeVersions; writeStamp fiberNorms")
    run, kept = state.plan()
    assert run == DOWNSTREAM_OF_FIBERNORMS[1:]
    assert "fiberNorms" in kept


def testIngest(state):
    """Resuming from ingest requires a new repo, so everything runs"""
    state.stampAll(["repo"])
    run, kept = state.plan()
    assert run == ALL_STEPS
    assert kept == []
    # Even if ingest is the only candidate
    run, kept = state.plan(["ingest", "flat"])
    assert run == ["repo", "ingest", "flat"]


def testCandidates(state):
    """Only the candidates are considered"""
    state.stampAll(ALL_STEPS[: ALL_STEPS.index("science")])
    run, kept = state.plan(["detectorMapQa", "science", "export"])
    assert run == ["science", "export"]
    assert kept == ["detectorMapQa"]


def testClearAll(state):
    """clearAllStamps removes the stamps but not the code versions"""
    state.stampAll()
    state.run("clearAllStamps")
    assert os.listdir(os.path.join(state.work, "state")) == [".code"]
    assert state.plan()[0] == ALL_STEPS


def writeTimings(state, entries):
    """Write a timings file of (step, status) entries, run one after another"""
    with open(os.path.join(state.work, "timings.tsv"), "w") as fd:
        for ii, (step, status) in enumerate(entries):
            fd.write(f"{step}\t{100 + 10*ii}\t{105 + 10*ii}\t{status}\n")


def testAdoptTimings(state):
    """A work directory without state adopts the steps that succeeded"""
    entries = [("bias", "FAIL")]  # An earlier failure, since fixed
    for step in ALL_STEPS:
        status = {
            "nirCalibs": "SKIP",
            "detectorMapQa": "FAIL",
            "science": "FAIL",
            "scienceQa": None,
            "export": None,
            "checks": None,
        }.get(step, "OK")
        if status:
            entries.append((step, status))
    writeTimings(state, entries)
    output = state.run("initState false")
    assert "adopting" in output
    run, kept = state.plan()
    assert run == ["detectorMapQa", "science", "scienceQa", "export", "checks"]
    assert "nirCalibs" in kept and "fiberNorms" in kept
    assert "adopting" not in state.run("initState false")  # Adopted only once
    assert state.run("changedCode bias").strip() == "unknown"


def testAdoptOrder(state):
    """A step that ran before a step it depends on was rerun isn't adopted"""
    entries = [(step, "OK") for step in ALL_STEPS[: ALL_STEPS.index("checks")]]
    entries.append(("fiberNorms", "OK"))  # Rerun after the steps that depend on it
    writeTimings(state, entries)
    state.run("initState false")
    run, kept = state.plan()
    assert run == DOWNSTREAM_OF_FIBERNORMS[1:]
    assert "fiberNorms" in kept


def testAdoptNeedsDependencies(state):
    """A step is not adopted if a step it depends on wasn't"""
    writeTimings(state, [(step, "FAIL" if step == "dark" else "OK") for step in ALL_STEPS[:-1]])
    state.run("initState false")
    run, kept = state.plan()
    assert kept == ["repo", "ingest", "flat", "nirCalibs", "bias"]


def testNoAdoptWhenFresh(state):
    """A fresh run doesn't adopt, and adoption happens only without state"""
    writeTimings(state, [(step, "OK") for step in ALL_STEPS[:-1]])
    assert "adopting" not in state.run("initState true")
    assert state.plan()[0] == ALL_STEPS
    # Once there is state (e.g., a step run with -s), there's no adoption
    state.stampAll(["repo"])
    assert "adopting" not in state.run("initState false")


def testMissingDatastore(state):
    """If the repo has gone, everything runs"""
    state.stampAll()
    os.remove(os.path.join(state.work, "WEEKLY", "butler.yaml"))
    assert state.plan()[0] == ALL_STEPS


def testDefinitions(state):
    """A change to the visits or groups reruns everything, from a new repo"""
    state.stampAll()
    run, kept = state.plan(env={"FP_definitions": "changed"})
    assert run == ALL_STEPS
    assert kept == []
    assert "--definitions ingest" in state.run("manifestSections ingest")


def testDrpQa(state):
    """The drp_qa steps are stale if drp_qa wasn't set up for them"""
    state.stampAll(env={"DRP_QA_DIR": ""})
    run, kept = state.plan(env={"DRP_QA_DIR": "/path/to/drp_qa"})
    assert run == [step for step in ALL_STEPS if step.endswith("Qa")] + ["checks"]


def testStampInputs(state):
    """The inputs recorded are those given (computed when the step started)"""
    state.stampAll(["repo"])
    state.run("writeStamp ingest abcdef")
    assert state.run("stampField ingest inputs").strip() == "abcdef"
    assert "ingest" not in state.plan(["ingest"])[1]


def testChangedCode(state):
    """Packages whose versions changed since a step are reported"""
    state.stampAll(["repo"])
    assert state.run("changedCode repo").strip() == ""
    with open(os.path.join(state.work, "eups.txt"), "w") as fd:
        fd.write("afw  g5678  current setup\nnewpkg  1.0  setup\n")
    assert state.run("recordCodeVersions; changedCode repo").split() == ["afw", "drp_stella", "newpkg"]


def testReportChangedCode(state):
    """Kept steps done with different code are reported, grouped"""
    state.stampAll(["repo", "ingest", "flat"])
    state.run("reportChangedCode repo ingest flat")
    assert state.stderr == ""
    with open(os.path.join(state.work, "eups.txt"), "w") as fd:
        fd.write("afw  g5678  current setup\ndrp_stella  LOCAL:/nonexistent  setup\n")
    state.run('recordCodeVersions; writeStamp flat; writeStamp bias "" adopted')
    state.run("reportChangedCode repo ingest flat bias")
    lines = state.stderr.splitlines()
    assert lines[0].startswith("WARNING: Keeping steps done with different code")
    assert lines[1:] == [
        "    afw changed: repo ingest",
        "    code not recorded (adopted from the timings): bias",
    ]


def testCodeVersionsGit(state, tmp_path):
    """A package set up from a git working directory records its revision"""
    repo = tmp_path / "pkg"
    repo.mkdir()
    env = {
        "GIT_AUTHOR_NAME": "x",
        "GIT_AUTHOR_EMAIL": "x@x",
        "GIT_COMMITTER_NAME": "x",
        "GIT_COMMITTER_EMAIL": "x@x",
    }
    for command in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo)] + command, check=True, env={**os.environ, **env})
    with open(os.path.join(state.work, "eups.txt"), "w") as fd:
        fd.write(f"pkg  LOCAL:{repo}  setup\n")
    output = state.run("codeVersions")
    assert re.match(rf"^pkg LOCAL:{re.escape(str(repo))}@[0-9a-f]{{12}}$", output.strip()), output


def testWriteStampFailure(state):
    """A stamp that can't be written doesn't stop the run"""
    output = state.run('manifest() { return 1; }\nwriteStamp repo\necho "status $?"')
    assert output.strip() == "status 0"
    assert "Unable to record the state of step repo" in state.stderr
    assert not os.path.exists(os.path.join(state.work, "state", "repo"))


@pytest.mark.parametrize(
    "args, expected",
    [
        (["/path/to/run.sh", "-j", "4", "/work dir"], "/path/to/run.sh -R -j 4 /work\\ dir"),
        (["run.sh", "-R", "-s", "a,b", "work"], "run.sh -R -s a\\,b work"),
    ],
)
def testResumeCommandLine(state, args, expected):
    output = state.run("resumeCommandLine " + " ".join(shlex.quote(arg) for arg in args))
    assert output.strip() == expected
    # The quoting works
    assert shlex.split(output) == [args[0], "-R"] + [arg for arg in args[1:] if arg != "-R"]
