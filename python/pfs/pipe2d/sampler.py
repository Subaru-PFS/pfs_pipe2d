"""Simple wall-clock sampling profiler

cProfile on Python 3.12 and 3.13 loses the callers of pybind11 methods (the
time spent in ``run``, ``fitDistortion``, etc. goes unattributed), so we use a
simple sampler instead: a thread periodically records the stack of the main
thread, and attributes the wall time since the previous sample to it.

The sampler is enabled for every Python process (including the processes that
``pipetask`` spawns for each quantum) by putting ``etc/profiling`` (which holds
a ``usercustomize`` module that calls `startFromEnvironment`) on the
``PYTHONPATH``, and setting the environment variable ``PFS_PIPE2D_PROFILE`` to
the directory in which to write the profiles::

    export PYTHONPATH=$PFS_PIPE2D_DIR/etc/profiling:$PYTHONPATH
    export PFS_PIPE2D_PROFILE=/path/to/profiles
    pipetask run ...

Python imports ``usercustomize`` only if user site customization is enabled
(not with ``PYTHONNOUSERSITE`` or ``python -s``). A process forked from a
sampled one (e.g., by ``pipetask``'s forkserver) starts its own sampler.

Each process writes a file of "collapsed" stacks (one line per distinct
stack: frames from the root, separated by ``;``, then the number of
milliseconds), which can be viewed with tools like speedscope or
flamegraph.pl, or summarized with ``pfsProfileReport.py``. The root of each
stack is a label: the name of the task class for frames within a pipeline
task's ``runQuantum``, otherwise the name of the program.

Caveats: only the main thread is sampled; and while a C++ call holds the GIL,
the sampler can't run, so the time is attributed to the stack when the
sampler next runs (normally the same stack, or just after the C++ call).
"""

import argparse
import atexit
import glob
import os
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from typing import Iterable, Mapping, TextIO

__all__ = (
    "PROFILE_ENV",
    "INTERVAL_ENV",
    "Sampler",
    "startFromEnvironment",
    "readCollapsed",
    "readProfiles",
    "summarize",
    "main",
)

PROFILE_ENV = "PFS_PIPE2D_PROFILE"
"""Environment variable naming the directory for profiles"""

INTERVAL_ENV = "PFS_PIPE2D_PROFILE_INTERVAL"
"""Environment variable giving the sampling interval (seconds)"""

DEFAULT_INTERVAL = 0.01
"""Default sampling interval (seconds)"""

SUFFIX = ".collapsed"
"""Suffix of profile files"""

FRAME_REGEX = re.compile(r"^(?P<function>.*) \((?P<file>[^()]*):(?P<line>\d+)\)$")
"""Regex for parsing a frame: ``function (file:line)``"""

STDLIB_REGEX = re.compile(r"/lib/python\d+\.\d+/")
"""Regex for the directory of the python standard library"""


def shortenFilename(filename: str) -> str:
    """Shorten a source filename for display

    Everything up to the last ``site-packages/``, ``/python/`` or
    ``/lib/python3.N/`` directory is removed, so
    ``.../drp_stella/python/pfs/drp/stella/foo.py`` becomes
    ``pfs/drp/stella/foo.py``.
    """
    for marker in ("site-packages/", "/python/"):
        index = filename.rfind(marker)
        if index >= 0:
            return filename[index + len(marker):]
    match = STDLIB_REGEX.search(filename)
    if match is not None:
        return filename[match.end():]
    return filename


def getProgramName() -> str:
    """Return a name for the running program

    Processes spawned by `multiprocessing` are named ``multiprocessing``.
    """
    # Get the module from sys.modules rather than importing it: importing in
    # the sampler thread could interfere with the main thread.
    process = sys.modules.get("multiprocessing.process")
    try:
        if process.current_process().name != "MainProcess":
            return "multiprocessing"
    except Exception:  # Not imported, or partially imported
        pass
    argv = getattr(sys, "argv", None)
    if not argv or not argv[0] or argv[0] == "-c":
        return "python"
    return os.path.basename(argv[0])


HELPER_FRAMES = ("main (multiprocessing/resource_tracker.py:", "main (multiprocessing/forkserver.py:")
"""Prefixes of the frames of the main functions of `multiprocessing` helpers"""


def isMultiprocessingHelper(stacks: Mapping[str, float]) -> bool:
    """Is this process a helper of `multiprocessing`?

    The resource tracker and forkserver are started with ``python -c``, and
    sit idle for the life of their parent, so their profiles would only add
    noise.

    Parameters
    ----------
    stacks : `Mapping` [`str`, `float`]
        Collapsed stacks recorded for this process.
    """
    if getattr(sys, "argv", None) != ["-c"]:
        return False
    total = sum(stacks.values())
    helper = sum(
        seconds
        for stack, seconds in stacks.items()
        if any(";" + prefix in stack for prefix in HELPER_FRAMES)
    )
    return total > 0 and helper > 0.5 * total


class Sampler:
    """Wall-clock sampling profiler for the main thread

    Parameters
    ----------
    interval : `float`
        Sampling interval (seconds).
    """

    def __init__(self, interval: float = DEFAULT_INTERVAL):
        self.interval = interval
        self.stacks: Counter[str] = Counter()  # collapsed stack --> seconds
        # (id(code), line) --> (code, frame string); keyed by id because code
        # objects compare by value, ignoring the filename and qualified name.
        # Holding the code object keeps the id from being reused.
        self._codeNames: dict[tuple[int, int], tuple[object, str]] = {}
        self._mainId = threading.main_thread().ident
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.start = time.monotonic()

    def _frameName(self, frame) -> str:
        """Return the string to represent a frame"""
        code = frame.f_code
        key = (id(code), frame.f_lineno)
        cached = self._codeNames.get(key)
        if cached is not None:
            return cached[1]
        function = getattr(code, "co_qualname", code.co_name)
        name = f"{function} ({shortenFilename(code.co_filename)}:{frame.f_lineno})"
        name = name.replace(";", ":")
        self._codeNames[key] = (code, name)
        return name

    def sample(self, frame, seconds: float) -> None:
        """Record a sample of a stack

        Parameters
        ----------
        frame : `frame`
            Innermost frame of the stack.
        seconds : `float`
            Wall time to attribute to the stack.
        """
        names = []
        label = None
        while frame is not None:
            names.append(self._frameName(frame))
            if frame.f_code.co_name == "runQuantum":
                try:
                    label = type(frame.f_locals["self"]).__name__
                except Exception:
                    pass
            frame = frame.f_back
        names.append(label or getProgramName())
        with self._lock:
            self.stacks[";".join(reversed(names))] += seconds

    def _run(self) -> None:
        """Sampling loop"""
        last = time.monotonic()
        while not self._stop.wait(self.interval):
            now = time.monotonic()
            try:
                frame = sys._current_frames().get(self._mainId)
                if frame is not None:
                    self.sample(frame, now - last)
            except Exception:
                pass  # Never break the program being profiled
            finally:
                frame = None
            last = now

    def startSampling(self) -> None:
        """Start sampling in a background thread"""
        self.start = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="pfsSampler", daemon=True)
        self._thread.start()

    def stopSampling(self) -> None:
        """Stop sampling"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def write(self, fd: TextIO) -> None:
        """Write the collapsed stacks

        Each line is the stack (frames from the root, separated by ``;``)
        followed by a space and the number of milliseconds.
        """
        with self._lock:
            stacks = dict(self.stacks)
        for stack, seconds in sorted(stacks.items()):
            milliseconds = int(round(seconds * 1000))
            if milliseconds > 0:
                fd.write(f"{stack} {milliseconds}\n")

    def writeToDirectory(self, directory: str) -> str:
        """Write the collapsed stacks to a file in a directory

        The file is named for the program and process ID.

        Returns
        -------
        filename : `str`
            Name of the file written.
        """
        os.makedirs(directory, exist_ok=True)
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", getProgramName())
        # Include the start time, in case a process ID is reused
        filename = os.path.join(directory, f"{name}.{os.getpid()}.{time.time_ns()}{SUFFIX}")
        temporary = filename + ".tmp"
        with open(temporary, "w") as fd:
            self.write(fd)
        os.replace(temporary, filename)
        return filename


_sampler: Sampler | None = None
"""Sampler started by `startFromEnvironment`"""


def startFromEnvironment() -> Sampler | None:
    """Start sampling if requested by the environment

    If the ``PFS_PIPE2D_PROFILE`` environment variable is set, start a
    `Sampler` (with the interval from ``PFS_PIPE2D_PROFILE_INTERVAL``, if
    set), and write its results to that directory when the process exits.

    Returns
    -------
    sampler : `Sampler` or `None`
        Sampler that was started, or `None` if sampling wasn't requested.
    """
    return _start(forked=False)


def _start(forked: bool) -> Sampler | None:
    """Start sampling if requested by the environment

    Parameters
    ----------
    forked : `bool`
        Are we in a process just forked from a sampled one?

    Returns
    -------
    sampler : `Sampler` or `None`
        Sampler that was started, or `None` if sampling wasn't requested.
    """
    global _sampler, _forkHookRegistered
    directory = os.environ.get(PROFILE_ENV)
    if not directory or _sampler is not None:
        return _sampler
    interval = float(os.environ.get(INTERVAL_ENV) or DEFAULT_INTERVAL)
    sampler = Sampler(interval)
    pid = os.getpid()

    def finish():
        if os.getpid() != pid:
            return  # Inherited through a fork; the child has its own sampler
        sampler.stopSampling()
        if not forked and isMultiprocessingHelper(sampler.stacks):
            return  # Idle for the life of its parent: not interesting
        try:
            sampler.writeToDirectory(directory)
        except Exception as exc:
            print(f"pfs.pipe2d.sampler: unable to write profile to {directory}: {exc}", file=sys.stderr)

    if forked:
        # Processes forked by multiprocessing (e.g., by a forkserver) leave
        # with os._exit, skipping atexit, but only after threading's shutdown
        # (at the end of multiprocessing.Process._bootstrap), which also runs
        # at a normal exit.
        registerAtShutdown = getattr(threading, "_register_atexit", None)
        if registerAtShutdown is None:
            return None
        registerAtShutdown(finish)
    else:
        atexit.register(finish)
    if not _forkHookRegistered and hasattr(os, "register_at_fork"):
        # The sampling thread doesn't survive a fork: start a new sampler
        os.register_at_fork(after_in_child=_afterFork)
        _forkHookRegistered = True
    sampler.startSampling()
    _sampler = sampler
    return sampler


_forkHookRegistered = False
"""Have we registered `_afterFork` to run in forked processes?"""


def _afterFork() -> None:
    """Start sampling in a process just forked from a sampled one"""
    global _sampler
    _sampler = None
    try:
        _start(forked=True)
    except Exception as exc:  # Never break the program being profiled
        print(f"pfs.pipe2d.sampler: unable to start sampler after fork: {exc}", file=sys.stderr)


def readCollapsed(lines: Iterable[str]) -> Counter[tuple[str, ...]]:
    """Read collapsed stacks

    Parameters
    ----------
    lines : iterable of `str`
        Lines of collapsed stacks.

    Returns
    -------
    stacks : `Counter` [`tuple` [`str`], `float`]
        Seconds for each stack (frames from the root).
    """
    stacks: Counter[tuple[str, ...]] = Counter()
    for line in lines:
        line = line.rstrip("\n")
        if not line.strip():
            continue
        stack, _, value = line.rpartition(" ")
        stacks[tuple(stack.split(";"))] += int(value) / 1000
    return stacks


def readProfiles(path: str) -> dict[str, Counter[tuple[str, ...]]]:
    """Read the profiles in a directory, grouped by subdirectory

    Parameters
    ----------
    path : `str`
        Directory containing profiles (``*.collapsed``), directly or in
        subdirectories (e.g., one per integration test step).

    Returns
    -------
    profiles : `dict` [`str`, `Counter`]
        Stacks (see `readCollapsed`) for each group: the path of the
        subdirectory relative to ``path`` (``.`` for ``path`` itself).
    """
    profiles: dict[str, Counter[tuple[str, ...]]] = defaultdict(Counter)
    for filename in sorted(glob.glob(os.path.join(path, "**", "*" + SUFFIX), recursive=True)):
        group = os.path.relpath(os.path.dirname(filename), path)
        with open(filename) as fd:
            profiles[group].update(readCollapsed(fd))
    return dict(profiles)


def stripLine(frame: str) -> str:
    """Remove the line number from a frame, to identify the function"""
    match = FRAME_REGEX.match(frame)
    if match is None:
        return frame
    return f"{match.group('function')} ({match.group('file')})"


def summarize(
    stacks: Mapping[tuple[str, ...], float],
) -> tuple[Counter[str], Counter[str], Counter[str], Counter[str]]:
    """Summarize stacks

    Parameters
    ----------
    stacks : `Mapping` [`tuple` [`str`], `float`]
        Seconds for each stack (frames from the root, starting with the
        label).

    Returns
    -------
    labels : `Counter` [`str`, `float`]
        Seconds for each label (task or program).
    inclusive : `Counter` [`str`, `float`]
        Seconds spent in each function, including its callees (``label:
        function (file)``).
    exclusive : `Counter` [`str`, `float`]
        Seconds spent in each function itself (``label: function (file)``).
    lines : `Counter` [`str`, `float`]
        Seconds spent on each line, itself (``label: function (file:line)``).
    """
    labels: Counter[str] = Counter()
    inclusive: Counter[str] = Counter()
    exclusive: Counter[str] = Counter()
    lines: Counter[str] = Counter()
    for stack, seconds in stacks.items():
        if not stack:
            continue
        label = stack[0]
        labels[label] += seconds
        frames = stack[1:]
        for function in {stripLine(frame) for frame in frames}:
            inclusive[f"{label}: {function}"] += seconds
        if frames:
            exclusive[f"{label}: {stripLine(frames[-1])}"] += seconds
            lines[f"{label}: {frames[-1]}"] += seconds
    return labels, inclusive, exclusive, lines


def formatSeconds(seconds: float) -> str:
    """Format a time for the report"""
    if seconds >= 60:
        return f"{int(seconds // 60)}m{seconds % 60:04.1f}s"
    return f"{seconds:.1f}s"


def report(
    path: str, top: int = 20, minFraction: float = 0.01, label: str | None = None, fd: TextIO = sys.stdout
) -> None:
    """Print a report of the profiles in a directory

    Parameters
    ----------
    path : `str`
        Directory containing profiles, directly or in subdirectories.
    top : `int`
        Maximum number of entries to print in each table.
    minFraction : `float`
        Minimum fraction of a group's time for an entry to be printed.
    label : `str`, optional
        Only report stacks with this label (task or program name).
    fd : file-like
        Stream to which to write.
    """
    profiles = readProfiles(path)
    if label is not None:
        profiles = {
            group: Counter({stack: seconds for stack, seconds in stacks.items() if stack[0] == label})
            for group, stacks in profiles.items()
        }
    totals = {group: sum(stacks.values()) for group, stacks in profiles.items()}
    totals = {group: total for group, total in totals.items() if total > 0}
    if not totals:
        print(f"No profiles ({SUFFIX} files) found in {path}", file=fd)
        return
    grandTotal = sum(totals.values())
    print(f"# Wall-clock profiles in {path}: {formatSeconds(grandTotal)} sampled", file=fd)
    print("(summed over processes, so parallel processes count more than the elapsed time)\n", file=fd)
    for group, total in sorted(totals.items(), key=lambda item: item[1], reverse=True):
        print(f"  {formatSeconds(total):>9s} {100*total/grandTotal:5.1f}%  {group}", file=fd)
    for group, total in sorted(totals.items(), key=lambda item: item[1], reverse=True):
        labels, inclusive, exclusive, lines = summarize(profiles[group])
        # Don't bother reporting wrappers that account for (almost) all of a task's time
        inclusive = Counter(
            {
                name: seconds
                for name, seconds in inclusive.items()
                if seconds < 0.99 * labels[name.split(": ", 1)[0]]
            }
        )
        print(f"\n## {group}: {formatSeconds(total)} sampled\n", file=fd)
        for title, counter in (
            ("Task or program", labels),
            ("Inclusive (function and its callees; excluding wrappers)", inclusive),
            ("Exclusive (function itself)", exclusive),
            ("Lines (exclusive)", lines),
        ):
            print(f"{title}:", file=fd)
            for name, seconds in counter.most_common(top):
                if seconds < minFraction * total:
                    break
                print(f"  {formatSeconds(seconds):>9s} {100*seconds/total:5.1f}%  {name}", file=fd)
            print(file=fd)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point for ``pfsProfileReport.py``"""
    parser = argparse.ArgumentParser(
        description="Summarize wall-clock profiles written by pfs.pipe2d.sampler "
        "(e.g., from 'pfs_integration_test.sh -P')"
    )
    parser.add_argument("path", help="Directory containing profiles, directly or in subdirectories")
    parser.add_argument("--top", type=int, default=20, help="Maximum number of entries per table")
    parser.add_argument(
        "--min-fraction", type=float, default=0.01, help="Minimum fraction of a group's time to report"
    )
    parser.add_argument("--label", help="Only report this task or program")
    args = parser.parse_args(argv)
    report(args.path, args.top, args.min_fraction, args.label)
    return 0
