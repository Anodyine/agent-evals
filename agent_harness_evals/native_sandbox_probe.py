"""Inspect the sandbox-tools server and stop a native agent, from inside the agent container.

The native stream runs this file's source with the container's `python` over
a plain sandbox exec (docker exec), never through the sandbox-tools server it
inspects. It must run on any task image's Python, which can be as old as 3.6.

- `identify` records the server and job identities right after the job
  starts: the pid in the server's pid file and each process's start time.
- `stop` runs after a native sandbox failure. It first records the server's
  state (whether the original server is still alive, the current server, the
  state directory listing and the tail of the server's stderr), then stops
  every process the agent started and reports whether that was confirmed.

The agent's processes are every process in the container started since the
job, or, after a failed start, since the current server: whatever session or
parent they ended up with, including a `setsid` child init has adopted. Only
pid 1, the probe itself and the identified servers are spared; the container's
own command started before the agent. Every target is stopped before any is
killed, so nothing forks while it is signalled. With no start to date the
agent, or outside a container's own PID namespace, nothing is signalled and the
stop is not confirmed.
"""
import argparse
import json
import os
import signal
import tempfile
import time

# Resolved as Inspect's sandbox-tools resolves its server directory, from the
# container's environment: the agent user's sandbox sets it to /run/sandbox-tools.
STATE_DIR = os.environ.get("INSPECT_SANDBOX_TOOLS_DIR", os.path.join(tempfile.gettempdir(), "sandbox-tools"))
STDERR_TAIL_BYTES = 8192
MAX_ENTRIES = 64
MAX_PIDS = 256
GONE = ("Z", "X")
STOP_ROUNDS = 20
EXIT_WAIT_SECONDS = 5


def process_stat(pid):
    """Name, state, parent and start time, or None once gone."""
    try:
        with open("/proc/%d/stat" % pid) as stream:
            text = stream.read()
        name, rest = text.split("(", 1)[1].rsplit(")", 1)
        fields = rest.split()
    except (OSError, IndexError, ValueError):
        return None
    return {"name": name, "state": fields[0], "ppid": int(fields[1]), "start_id": fields[19]}


def in_container():
    """The host's own PID namespace shows its kernel threads; a container's never does."""
    observed = process_stat(2)
    return not (observed is not None and observed["ppid"] == 0 and observed["name"] == "kthreadd")


def is_server(pid):
    """A sandbox-tools server runs as `<tools> server`."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as stream:
            return stream.read(4096).split(b"\0")[-2:-1] == [b"server"]
    except OSError:
        return False


def processes():
    found = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            observed = process_stat(int(name))
            if observed is not None:
                found[int(name)] = observed
    return found


def server_identity(state_dir):
    """The pid the server's pid file names, with that process's start time."""
    try:
        with open(os.path.join(state_dir, "server.pid")) as stream:
            pid = json.loads(stream.read(4096))["pid"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"error": type(error).__name__}
    if type(pid) is not int or pid <= 1:
        return {"error": "invalid server pid"}
    observed = process_stat(pid)
    return {"pid": pid, "start_id": observed["start_id"] if observed else None}


def identified(pid, start_id=None):
    """A process still running, and as the recorded one when its start is given."""
    observed = process_stat(pid)
    return (observed is not None and observed["state"] not in GONE
            and (start_id is None or observed["start_id"] == start_id))


def server_state(state_dir, original, original_start):
    entries = None
    try:
        names = sorted(os.listdir(state_dir))
    except OSError:
        names = None
    if names is not None:
        entries = []
        for name in names[:MAX_ENTRIES]:
            try:
                status = os.lstat(os.path.join(state_dir, name))
            except OSError:
                continue
            kind = ("socket" if status.st_mode & 0o170000 == 0o140000 else
                    "directory" if os.path.isdir(os.path.join(state_dir, name)) else "file")
            entries.append({"name": name, "type": kind, "bytes": status.st_size})
    current = server_identity(state_dir)
    record = {"state_dir": state_dir, "entries": entries, "current": current, "stderr": None}
    if original is not None:
        record["original"] = {"pid": original, "alive": identified(original, original_start)}
        record["replaced"] = current.get("pid") != original
    try:
        with open(os.path.join(state_dir, "server-stderr.log"), "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - STDERR_TAIL_BYTES))
            tail = stream.read(STDERR_TAIL_BYTES)
    except OSError:
        pass
    else:
        text = tail.decode("utf-8", "replace")
        while len(text.encode("utf-8")) > STDERR_TAIL_BYTES:
            text = text[1:]
        record["stderr"] = {"text": text, "truncated": size > STDERR_TAIL_BYTES}
    return record


def stop(epoch, spared):
    """Stop every running process started at or after `epoch` (clock ticks since boot)."""
    record = {"epoch": epoch, "signalled": 0, "remaining": [], "confirmed": False}
    if not in_container():
        return dict(record, reason="not in a container PID namespace")
    if epoch is None:
        return dict(record, reason="the agent start is unknown")
    protected = set([1]) | set(spared)
    pid = os.getpid()
    while pid > 1 and pid not in protected:
        protected.add(pid)
        observed = process_stat(pid)
        pid = observed["ppid"] if observed else 0

    def agent():
        return set(pid for pid, observed in processes().items()
                   if pid not in protected and observed["state"] not in GONE
                   and int(observed["start_id"]) >= epoch)

    stopped, denied = set(), False
    for _ in range(STOP_ROUNDS):
        found = agent() - stopped
        if not found:
            break
        for pid in found:
            try:
                os.kill(pid, signal.SIGSTOP)
            except ProcessLookupError:
                pass
            except PermissionError:
                denied = True
            stopped.add(pid)
    for pid in stopped:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            denied = True
    deadline = time.monotonic() + EXIT_WAIT_SECONDS
    while time.monotonic() < deadline and any(identified(pid) for pid in stopped):
        time.sleep(0.05)
    remaining = sorted(pid for pid in stopped | agent() if identified(pid))
    return dict(record, signalled=len(stopped), remaining=remaining[:MAX_PIDS],
                confirmed=not remaining and not denied)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["identify", "stop"])
    parser.add_argument("--state-dir", default=STATE_DIR)
    parser.add_argument("--job", type=int)
    parser.add_argument("--job-start")
    parser.add_argument("--original-server", type=int)
    parser.add_argument("--original-server-start")
    args = parser.parse_args()
    if args.mode == "identify":
        job = process_stat(args.job) if args.job else None
        print(json.dumps({"server": server_identity(args.state_dir),
                          "job": {"pid": args.job, "start_id": job["start_id"] if job else None}}))
        return
    record = {"server": server_state(args.state_dir, args.original_server, args.original_server_start)}
    # The servers stay: a replacement started after the job, and the
    # original may still be alive. Their jobs and helpers are the agent's.
    spared = [pid for pid, start in ((args.original_server, args.original_server_start),
                                     (record["server"]["current"].get("pid"), None))
              if pid and identified(pid, start) and is_server(pid)]
    current = record["server"]["current"]
    if args.job_start is not None:
        epoch = int(args.job_start)
    elif current.get("start_id") is not None and identified(current["pid"], current["start_id"]):
        # A failed start: any job it began was started by the current server.
        epoch = int(current["start_id"])
    else:
        epoch = None
    record["stop"] = stop(epoch, spared)
    print(json.dumps(record))


if __name__ == "__main__":
    main()
