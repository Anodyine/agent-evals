"""Trusted verifier: score a candidate patch against a task's grader view.

The candidate is applied to a fresh copy of the agent view, then the grader
view's trusted tests run in a separate scoring process that never imports the
candidate's code. Each module the tests import from the agent's files is a
stand-in whose functions are called in a contained candidate process, and only
JSON data and builtin exception types cross between them. Nothing the agent
reports, and no test it wrote or edited, is consulted.
"""

from __future__ import annotations

import ctypes
import hmac
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from agent_harness_evals.task_source import GRADER_VIEW, PublicTask, git, stage_task

STATUSES = frozenset({"passed", "failed", "error"})
# A verifier failure's stable code, and the message its report carries.
ERRORS = {
    "candidate_patch_rejected": "candidate patch did not apply",
    "verifier_timed_out": "trusted tests timed out",
    "verifier_report_unavailable": "trusted tests did not report",
}

# Runs in the contained candidate process: imports the agent's modules from the
# workspace and answers one JSON call per line. Requests and answers use
# private copies of its standard streams, so candidate output and input reach
# neither; its exceptions cross as the builtin classes they are, nearest first.
CANDIDATE_PROGRAM = r'''
import builtins
import importlib
import json
import os
import sys


def _builtin_names(error):
    """The builtin classes the exception is an instance of, nearest first."""
    return [kind.__name__ for kind in type(error).__mro__
            if getattr(builtins, kind.__name__, None) is kind]


MESSAGE_LIMIT_CHARACTERS = 65536


def _text(error):
    try:
        return str(error)[:MESSAGE_LIMIT_CHARACTERS]  # its start, where a test's pattern looks
    except BaseException:
        return ""


def main():
    requests, answers = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)
    sys.path.insert(0, sys.argv[1])
    for line in requests:
        try:
            request = json.loads(line)
            function = getattr(importlib.import_module(request["module"]), request["name"])
            answer = {"value": function(*request["args"], **request["kwargs"])}
        except BaseException as error:
            answer = {"raised": [_builtin_names(error), _text(error)]}
        try:  # only what JSON carries unchanged: no tuple, non-text key, or NaN
            encoded = json.dumps(answer, allow_nan=False)
            if json.loads(encoded) != answer:
                raise ValueError
        except BaseException:
            encoded = json.dumps({"unsendable": True})
        answers.write(encoded.encode() + b"\n")
        answers.flush()


main()
'''

# Runs in the scoring process. Its first stdin line is a key the candidate is
# never given; it signs two lines with it: the trusted tests it loaded, before
# any candidate code runs, and their statuses once every candidate process is
# gone. The trusted tests' directory leads sys.path and the workspace is never
# on it: a module the tests import from the agent's files is a stand-in whose
# functions call into the candidate process. On Linux the process first marks
# itself non-dumpable, so other processes of its user cannot read its memory or
# open its files through /proc, and becomes a subreaper, so every process the
# candidate starts stays its descendant until it is stopped. Once its tests
# have loaded it imports nothing new from files. A skip fails a test, and a
# trusted test that reports no other outcome is an error.
PROGRAM = r'''
import builtins
import ctypes
import hmac
import importlib.abc
import importlib.machinery
import json
import math
import os
import resource
import select
import signal
import subprocess
import sys
import time
import types
import unittest

SEVERITY = ("passed", "failed", "error")
FIXTURE = "class or module fixture"
ANSWER_LIMIT_BYTES = 1024 * 1024


class Result(unittest.TestResult):
    """Each test's worst status, reported by method name; which tests finished, by id."""

    def __init__(self):
        super().__init__()
        self.statuses = {}
        self.finished = set()

    def _record(self, test, status):
        self.finished.add(getattr(test, "test_case", test).id())
        name = _name(test)
        if SEVERITY.index(status) >= SEVERITY.index(self.statuses.get(name, "passed")):
            self.statuses[name] = status

    def addSuccess(self, test):
        self._record(test, "passed")

    def addFailure(self, test, err):
        self._record(test, "failed")

    def addError(self, test, err):
        self._record(test, "error")

    def addSkip(self, test, reason):
        self._record(test, "failed")

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self._record(test, "failed" if issubclass(err[0], test.failureException)
                         else "error")


def _name(test):
    test = getattr(test, "test_case", test)  # a subtest reports under its test
    return getattr(test, "_testMethodName", str(test))


def _tests(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _tests(test)
        else:
            yield test


class CallFailed(BaseException):
    """A call that could not be sent, got no answer, or ended outside an ordinary exception.

    A BaseException, so no assertRaises(Exception) in a trusted test mistakes it
    for the candidate's own exception; unittest records it as an error.
    """


class Candidate:
    """The contained candidate process, restarted after it dies or overruns a call.

    Its calls share one time budget; once it is spent, every later call fails
    at once, so a candidate that never answers cannot outlast scoring.
    """

    def __init__(self, workspace, scratch, budget):
        self.workspace, self.scratch, self.remaining = workspace, scratch, budget
        self.process = None
        self.armed = False  # only once the trusted tests have loaded and imports froze

    def _limits(self):
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        cpu = int(self.remaining) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        for limit, value in ((resource.RLIMIT_AS, 2 * 1024 ** 3),
                             (resource.RLIMIT_FSIZE, 64 * 1024 ** 2),
                             (resource.RLIMIT_NOFILE, 256)):
            hard = resource.getrlimit(limit)[1]
            value = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(limit, (value, hard))

    def _start(self):
        environment = {"PATH": os.defpath, "HOME": self.scratch, "TMPDIR": self.scratch,
                       "LANG": "C.UTF-8"}
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", CANDIDATE_PROGRAM, self.workspace],
            cwd=self.workspace, env=environment, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
            preexec_fn=self._limits)

    def stop(self):
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except OSError:
                pass
            self.process.wait()
            self.process = None

    def request(self, message):
        if not self.armed:  # unittest records an ImportError as that module's own error
            raise ImportError("the candidate cannot be called while the trusted tests load")
        try:  # only what JSON carries unchanged; never the candidate's answer to a test
            line = json.dumps(message, allow_nan=False)
            if json.loads(line) != message:
                raise ValueError
        except (TypeError, ValueError):
            raise CallFailed("the arguments are not JSON data") from None
        line = line.encode() + b"\n"
        if self.remaining <= 0:
            raise CallFailed("the candidate's time budget is spent")
        started = time.monotonic()
        try:
            if self.process is None:
                self._start()
            self.process.stdin.write(line)
            self.process.stdin.flush()
            return json.loads(self._answer(started + self.remaining),
                              parse_constant=_finite, parse_float=_finite)
        except BaseException as error:
            self.stop()
            raise CallFailed(f"the candidate gave no answer: {type(error).__name__}") from None
        finally:
            self.remaining -= time.monotonic() - started

    def _answer(self, deadline):
        stream, answer = self.process.stdout.fileno(), b""
        while not answer.endswith(b"\n"):
            waiting = deadline - time.monotonic()
            if waiting <= 0 or not select.select([stream], [], [], waiting)[0]:
                raise TimeoutError("the candidate did not answer in time")
            chunk = os.read(stream, 65536)
            if not chunk:
                raise RuntimeError("the candidate process exited")
            answer += chunk
            if len(answer) > ANSWER_LIMIT_BYTES or answer.count(b"\n") > 1:
                raise RuntimeError("the candidate's answer was malformed")
        return answer


def _finite(text):
    """A number in an answer, refused unless finite: NaN, Infinity, and 1e999 are not."""
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("not a finite number")
    return number


def _unwrap(reply):
    """The candidate's answer: its return value, or its exception as every builtin it is."""
    if not isinstance(reply, dict) or len(reply) != 1:
        raise CallFailed("the candidate's answer was malformed")
    if "value" in reply:
        return reply["value"]
    if "unsendable" in reply:
        raise CallFailed("the candidate's result is not JSON data")
    raised = reply.get("raised")
    if not (isinstance(raised, list) and len(raised) == 2 and isinstance(raised[0], list)
            and all(isinstance(kind, str) for kind in raised[0])):
        raise CallFailed("the candidate's answer was malformed")
    kinds, message = raised
    if {"StopIteration", "StopAsyncIteration"} & set(kinds):
        # As PEP 479 does in generators: whatever else it is, it must not end a trusted loop.
        raise RuntimeError("the candidate raised StopIteration")
    usable = []
    for kind in kinds:
        exception = getattr(builtins, kind, None)
        if isinstance(exception, type) and issubclass(exception, Exception):
            try:
                exception(str(message))
            except Exception:  # needs more than a message, as UnicodeEncodeError does
                continue
            usable.append(exception)
    # Every most-derived class it is, so an exception that is both a KeyError
    # and a ValueError satisfies a test expecting either.
    leaves = tuple(kind for kind in usable
                   if not any(other is not kind and issubclass(other, kind) for other in usable))
    if not leaves:
        raise CallFailed("the candidate ended outside an ordinary exception")
    try:
        exception = (leaves[0] if len(leaves) == 1
                     else type("CandidateException", leaves, {}))
        error = exception(str(message))
    except TypeError:  # builtins whose layouts cannot combine
        error = leaves[0](str(message))
    raise error


def _remote_function(module, name):
    def call(*args, **kwargs):
        return _unwrap(CANDIDATE.request({"module": module, "name": name,
                                          "args": list(args), "kwargs": kwargs}))
    call.__name__ = call.__qualname__ = name
    return call


class CandidateModule(types.ModuleType):
    """A stand-in for an agent's module: each attribute calls that function in the candidate.

    Nothing is asked of the candidate until a test calls one, so no candidate
    code runs while the trusted tests load.
    """

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _remote_function(self.__name__, name)


class CandidateFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Last on the meta path: claims only modules the agent's files would provide."""

    def __init__(self, names):
        self.names = names

    def find_spec(self, name, path, target=None):
        if name.partition(".")[0] not in self.names:
            return None
        return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        return CandidateModule(spec.name)

    def exec_module(self, module):
        pass


class FrozenImports(importlib.abc.MetaPathFinder):
    """First on the meta path once candidate code may run: nothing new loads from files.

    The candidate's user can write into this process's import path, so a module
    first imported after that could be the candidate's. Loaded, builtin, and
    frozen modules and the candidate's stand-ins still import.
    """

    def __init__(self, candidates):
        self.candidates = candidates

    def find_spec(self, name, path, target=None):
        if (importlib.machinery.BuiltinImporter.find_spec(name) is not None
                or importlib.machinery.FrozenImporter.find_spec(name) is not None):
            return None
        parent = sys.modules.get(name.rpartition(".")[0]) if "." in name else None
        stand_in = self.candidates.find_spec(name, path)
        if stand_in is not None and (parent is None or isinstance(parent, CandidateModule)):
            return stand_in  # never a file of the same name earlier on the path
        raise ImportError(f"{name} was not imported before candidate code could run")


def _agent_modules(workspace):
    names = set()
    for entry in os.scandir(workspace):
        try:
            if entry.is_dir():
                name = entry.name
            elif entry.name.endswith(".py") and entry.is_file():
                name = entry.name.removesuffix(".py")
            else:
                continue
        except OSError:  # a symlink loop, say: not a module, and never a reason not to score
            continue
        # The standard library's names stay its own, so nothing it loads
        # lazily can become the agent's stand-in.
        if name.isidentifier() and name not in sys.stdlib_module_names:
            names.add(name)
    return names


def _prctl(option, value):
    try:
        ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0)
    except (AttributeError, OSError):
        pass


def _stop_descendants():
    """Kill and reap every process left below this one, repeatedly, until none is left."""
    me = str(os.getpid())
    while True:
        children = []
        try:
            entries = os.listdir("/proc")
        except OSError:
            return
        for entry in filter(str.isdigit, entries):
            try:
                with open(f"/proc/{entry}/stat") as stat:
                    if stat.read().rsplit(")", 1)[1].split()[1] == me:
                        children.append(int(entry))
            except (OSError, IndexError):
                continue
        if not children:
            return
        for child in children:
            try:
                os.kill(child, signal.SIGKILL)
                os.waitpid(child, 0)
            except OSError:
                pass


def _sign(key, document):
    text = json.dumps(document, sort_keys=True)
    print(hmac.new(key, text.encode(), "sha256").hexdigest(), text, flush=True)


def main():
    global CANDIDATE
    _prctl(4, 0)  # PR_SET_DUMPABLE: closed to other processes of this user
    _prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: orphaned candidate processes stay below
    key = bytes.fromhex(sys.stdin.readline().strip())
    trusted, workspace, scratch, budget = sys.argv[1:5]
    modules = sys.argv[5:]
    sys.path.insert(0, trusted)
    candidates = CandidateFinder(_agent_modules(workspace))
    sys.meta_path.append(candidates)
    CANDIDATE = Candidate(workspace, scratch, float(budget))
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    loaded = list(_tests(suite))
    _sign(key, {"expected": [_name(test) for test in loaded]})
    sys.meta_path.insert(0, FrozenImports(candidates))
    CANDIDATE.armed = True
    result = Result()
    try:
        suite.run(result)
    except CallFailed:  # from a class or module fixture, which unittest does not catch
        result.statuses[FIXTURE] = "error"
    finally:
        CANDIDATE.stop()
        _stop_descendants()
    for test in loaded:  # by id: a test of the same name elsewhere cannot stand in
        if test.id() not in result.finished:
            result.statuses[_name(test)] = "error"
    _sign(key, {"tests": result.statuses})


CANDIDATE_PROGRAM = sys.argv.pop(1)
main()
'''


_closing = threading.Lock()
# Scorers running now, and whether this process was dumpable before the first.
_closed = {"scorers": 0, "restore": False}


@contextmanager
def _closed_to_other_processes() -> Iterator[None]:
    """On Linux, make this process non-dumpable while a scorer runs, then restore it.

    A non-dumpable process's /proc entries belong to root, so the candidate
    cannot reopen this process's pipes to the scorer through /proc.
    """
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (AttributeError, OSError):
        yield
        return
    with _closing:
        if _closed["scorers"] == 0:
            _closed["restore"] = prctl(3, 0, 0, 0, 0) == 1  # PR_GET_DUMPABLE
            prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE
        _closed["scorers"] += 1
    try:
        yield
    finally:
        with _closing:
            _closed["scorers"] -= 1
            if _closed["scorers"] == 0 and _closed["restore"]:
                prctl(4, 1, 0, 0, 0)


def _kill_tree(root: int) -> None:
    """Stop ``root`` and every process below it, then kill them all.

    Stopped first, ``root`` keeps its descendants, the candidate's detached
    processes among them; reading /proc finds them where it exists.
    """
    tree = {root}
    try:
        os.kill(root, signal.SIGSTOP)
        while True:
            found = set()
            for entry in filter(str.isdigit, os.listdir("/proc")):
                try:
                    stat = Path("/proc", entry, "stat").read_text()
                except OSError:
                    continue
                if int(stat.rsplit(")", 1)[1].split()[1]) in tree and int(entry) not in tree:
                    found.add(int(entry))
            if not found:
                break
            for pid in found:
                try:
                    os.kill(pid, signal.SIGSTOP)
                except OSError:
                    pass
            tree |= found
    except OSError:
        pass
    for pid in tree:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _score(command: list[str], *, cwd: Path, key: bytes,
           timeout: float) -> tuple[str, int, bool]:
    """Run the scorer; return its output, exit status, and whether it overran."""
    scorer = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, errors="replace")
    try:
        output, _ = scorer.communicate(key.hex() + "\n", timeout=timeout)
        return output, scorer.returncode, False
    except subprocess.TimeoutExpired:
        _kill_tree(scorer.pid)
    try:
        output, _ = scorer.communicate(timeout=5)
    except subprocess.TimeoutExpired:  # something still holds the scorer's output open
        scorer.stdout.close()
        output = ""
    return output, scorer.wait(), True


def _signed(output: str, key: bytes) -> list[dict]:
    """The distinct documents in ``output`` whose lines carry a valid signature."""
    signed = set()
    for line in output.splitlines():
        signature, _, text = line.partition(" ")
        digest = hmac.new(key, text.encode(), "sha256").hexdigest()
        if hmac.compare_digest(signature.encode(), digest.encode()):
            signed.add(text)
    return [json.loads(text) for text in signed]


def verify_candidate(task: PublicTask, patch: bytes, *, timeout: float = 60) -> dict:
    """Score ``patch``, a diff from the staged base commit, with the task's trusted tests.

    The candidate's calls share half of ``timeout``; the rest is the scoring
    process's own margin.
    """
    def failure(code: str) -> dict:
        return {"task_id": task.task_id, "passed": False, "error": ERRORS[code]}

    key = secrets.token_bytes(32)
    # A process the candidate detached can still be writing here at cleanup.
    with tempfile.TemporaryDirectory(prefix="agent-harness-verify-",
                                     ignore_cleanup_errors=True) as temporary:
        grader = stage_task(task, Path(temporary) / "grader").workspace
        if patch.strip():
            try:
                git(grader, "apply", "--whitespace=nowarn", "-", input=patch)
            except subprocess.CalledProcessError:
                return failure("candidate_patch_rejected")
        trusted, scratch = Path(temporary) / "trusted", Path(temporary) / "scratch"
        trusted.mkdir()
        scratch.mkdir()
        modules = []
        for test in sorted((task.root / GRADER_VIEW).glob("test_*.py")):
            (trusted / test.name).write_bytes(test.read_bytes())
            modules.append(test.stem)
        # The report is read and its signatures checked before this process
        # opens to others again.
        with _closed_to_other_processes():
            output, returncode, timed_out = _score(
                [sys.executable, "-I", "-B", "-c", PROGRAM, CANDIDATE_PROGRAM, str(trusted),
                 str(grader), str(scratch), str(timeout / 2), *modules],
                cwd=scratch, key=key, timeout=timeout)
            documents = _signed(output, key)
    reports = [document["tests"] for document in documents if "tests" in document]
    loaded = [document["expected"] for document in documents if "expected" in document]
    if len(reports) == 1:
        statuses = reports[0]
    elif not reports and len(loaded) == 1 and (timed_out or returncode < 0):
        # The scorer stopped, or was stopped, after its trusted tests loaded and
        # candidate code could run: with no statuses signed, every test it
        # loaded is an error.
        statuses = dict.fromkeys(loaded[0], "error")
    elif timed_out:
        return failure("verifier_timed_out")
    else:
        statuses = None
    if (not isinstance(statuses, dict) or not statuses
            or not all(isinstance(name, str) and status in STATUSES
                       for name, status in statuses.items())):
        return failure("verifier_report_unavailable")
    return {"task_id": task.task_id,
            "passed": all(status == "passed" for status in statuses.values()),
            "tests": statuses}
