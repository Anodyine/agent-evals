"""Test helpers for the adapters that run their tool in bubblewrap.

Most tests run a native stand-in through ``_bwrap``, a pass-through stand-in
for ``bwrap``; the tests that check the sandbox itself use the host's
bubblewrap (``BWRAP``), marked ``needs_bwrap`` so they skip without it.
"""

import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest


def _executable(path, *command):
    path.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(part) for part in command)
                    + ' "$@"\n', encoding="utf-8")
    path.chmod(0o700)
    return path


def _bwrap(tmp_path):
    """A stand-in for `bwrap` that logs its arguments and runs the command after `--` unconfined."""
    directory = tmp_path / "sandbox-bin"
    directory.mkdir(exist_ok=True)
    log = tmp_path / "bwrap.log"
    sandbox = directory / "bwrap"
    sandbox.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
        'while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
        "shift\n"
        'exec "$@"\n', encoding="utf-8")
    sandbox.chmod(0o700)
    return sandbox


def _usable_bwrap():
    found = shutil.which("bwrap")
    if found is None:
        return None
    try:
        probe = subprocess.run([found, "--ro-bind", "/", "/", "--unshare-pid", "--", "true"],
                               capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(found) if probe.returncode == 0 else None


BWRAP = _usable_bwrap()
needs_bwrap = pytest.mark.skipif(BWRAP is None, reason="needs a usable bubblewrap (bwrap)")


@pytest.fixture
def outside_tmp():
    """A directory outside ``/tmp``, which the sandbox replaces: the stand-in must run from it."""
    with tempfile.TemporaryDirectory(prefix="ahe-", dir="/var/tmp") as directory:
        yield Path(directory)


def _running_with(argument):
    """The host's processes with ``argument`` among their command-line arguments."""
    found = []
    for process in Path("/proc").iterdir():
        try:
            arguments = (process / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argument.encode() in arguments:
            found.append(process.name)
    return found
