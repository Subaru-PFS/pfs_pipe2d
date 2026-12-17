"""Tests for pfs.pipe2d.sampler"""

import io
import multiprocessing
import os
import site
import subprocess
import sys
import textwrap
import time

import pytest

from pfs.pipe2d.sampler import (
    PROFILE_ENV,
    SUFFIX,
    Sampler,
    readCollapsed,
    readProfiles,
    report,
    shortenFilename,
    stripLine,
    summarize,
)

PROFILING_DIR = os.path.join(os.path.dirname(__file__), os.pardir, "etc", "profiling")


def busy(seconds):
    """Spin for some time"""
    start = time.monotonic()
    total = 0
    while time.monotonic() - start < seconds:
        total += 1
    return total


class FakeTask:
    """Something that looks like a pipeline task"""

    def runQuantum(self, seconds):
        return busy(seconds)


def testShortenFilename():
    assert shortenFilename("/a/b/drp_stella/python/pfs/drp/stella/foo.py") == "pfs/drp/stella/foo.py"
    assert shortenFilename("/x/lib/python3.13/site-packages/numpy/core.py") == "numpy/core.py"
    assert shortenFilename("/x/lib/python3.13/importlib/__init__.py") == "importlib/__init__.py"
    assert shortenFilename("foo.py") == "foo.py"


def testSampler():
    """The sampler attributes time to the stack, labelled by task"""
    sampler = Sampler(0.005)
    sampler.startSampling()
    try:
        busy(0.3)
        FakeTask().runQuantum(0.3)
    finally:
        sampler.stopSampling()
    stream = io.StringIO()
    sampler.write(stream)
    stacks = readCollapsed(stream.getvalue().splitlines())
    labels, inclusive, exclusive, lines = summarize(stacks)
    assert 0.2 < labels["FakeTask"] < 0.45
    assert 0.5 < sum(labels.values()) < 1.0
    task = [name for name in inclusive if name.startswith("FakeTask: ") and "FakeTask.runQuantum" in name]
    assert len(task) == 1
    assert 0.2 < inclusive[task[0]] < 0.45
    busyTime = sum(seconds for name, seconds in exclusive.items() if ": busy (" in name)
    assert busyTime > 0.45
    assert all(";" not in frame for stack in stacks for frame in stack[1:])


def testCollapsed():
    """Reading and summarizing collapsed stacks"""
    lines = [
        "prog;main (a.py:1);f (b.py:2);g (b.py:10) 1500",
        "prog;main (a.py:1);f (b.py:3) 500",
        "Task;run (c.py:5) 250",
        "",
    ]
    stacks = readCollapsed(lines)
    assert stacks[("prog", "main (a.py:1)", "f (b.py:3)")] == 0.5
    labels, inclusive, exclusive, lineTimes = summarize(stacks)
    assert labels == {"prog": 2.0, "Task": 0.25}
    assert inclusive["prog: f (b.py)"] == 2.0
    assert inclusive["prog: g (b.py)"] == 1.5
    assert exclusive["prog: f (b.py)"] == 0.5
    assert lineTimes["prog: g (b.py:10)"] == 1.5
    assert stripLine("weird name") == "weird name"
    assert stripLine("Class.method (pfs/x.py:123)") == "Class.method (pfs/x.py)"


def testReport(tmp_path):
    """Profiles are read and reported by directory"""
    profiles = dict(
        bias="pipetask;main (a.py:1);f (b.py:2) 2000\n",
        dark="Dark;run (c.py:5) 1000\n",
    )
    for step, text in profiles.items():
        (tmp_path / step).mkdir()
        (tmp_path / step / f"pipetask.1{SUFFIX}").write_text(text)
    profiles = readProfiles(str(tmp_path))
    assert set(profiles) == {"bias", "dark"}
    stream = io.StringIO()
    report(str(tmp_path), fd=stream)
    text = stream.getvalue()
    assert "## bias: 2.0s sampled" in text
    assert "## dark: 1.0s sampled" in text
    assert text.index("## bias") < text.index("## dark")  # Sorted by time
    stream = io.StringIO()
    report(str(tmp_path), label="Dark", fd=stream)
    assert "## bias" not in stream.getvalue()
    stream = io.StringIO()
    report(str(tmp_path / "nothing"), fd=stream)
    assert "No profiles" in stream.getvalue()


CHILD_SCRIPT = """
import multiprocessing
import sys
import time


def busy(seconds):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        pass


class FakeTask:
    def runQuantum(self, seconds):
        busy(seconds)


def work():
    FakeTask().runQuantum(0.5)


if __name__ == "__main__":
    process = multiprocessing.get_context(sys.argv[1]).Process(target=work)
    process.start()
    process.join()
    busy(0.2)
"""


@pytest.mark.skipif(not site.ENABLE_USER_SITE, reason="user site customization is disabled")
@pytest.mark.parametrize("method", ["spawn", "forkserver"])
def testEnvironment(tmp_path, method):
    """Setting the environment profiles every process, including children

    Children may be spawned, or forked by a forkserver (in which case they
    exit without running atexit handlers).
    """
    if method not in multiprocessing.get_all_start_methods():
        pytest.skip(f"Start method {method} is not available")
    script = tmp_path / "script.py"
    script.write_text(textwrap.dedent(CHILD_SCRIPT))
    profiles = tmp_path / "profiles"
    env = dict(os.environ)
    env[PROFILE_ENV] = str(profiles)
    env["PYTHONPATH"] = os.pathsep.join(
        [os.path.abspath(PROFILING_DIR)] + [path for path in sys.path if path]
    )
    subprocess.run([sys.executable, str(script), method], env=env, check=True, timeout=60)
    files = sorted(os.listdir(profiles))
    # Not the multiprocessing resource tracker or forkserver: they're only idle
    assert len(files) == 2, files
    assert any(name.startswith("script.py.") for name in files)
    assert any(name.startswith("multiprocessing.") for name in files)
    stacks = readProfiles(str(profiles))["."]
    labels, inclusive, exclusive, lines = summarize(stacks)
    assert 0.35 < labels["FakeTask"] < 0.8
    assert labels["script.py"] > 0.4  # Waiting for the child, then busy

    # Without the environment variable, nothing is written
    del env[PROFILE_ENV]
    subprocess.run([sys.executable, str(script), method], env=env, check=True, timeout=60)
    assert sorted(os.listdir(profiles)) == files


def testSameCodeDifferentFiles():
    """Identical functions in different files are distinguished"""
    sampler = Sampler()
    source = "def func(callback):\n    return callback()\n"
    names = []
    for filename in ("first.py", "second.py"):
        namespace = {}
        exec(compile(source, filename, "exec"), namespace)
        names.append(namespace["func"](lambda: sampler._frameName(sys._getframe(1))))
    assert names == ["func (first.py:2)", "func (second.py:2)"]
