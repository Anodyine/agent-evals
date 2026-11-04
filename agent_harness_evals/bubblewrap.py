"""The bubblewrap sandbox that native adapters without a sandbox of their own run their tool in.

A native tool runs on the host as the current user. Under bubblewrap the host
is read-only, the services listening under ``/run`` are hidden, and only the
paths an adapter names, with a fresh ``/tmp``, stay writable. OpenCode, Claude
Code, and Pi run this way.
"""

from __future__ import annotations

import os
from pathlib import Path

# Where the host's services listen. The sandbox hides it, or a command could
# ask one of them, such as the user's service manager, to run outside it. A
# directory on the search path that holds no socket, pipe, or directory stays,
# read-only, as some hosts keep their commands there; it is checked when the
# command is built, so a socket created there later would be reachable.
SERVICES = Path("/run")
# The resolver configuration, kept with every link it takes into SERVICES.
RESOLVER = Path("/etc/resolv.conf")
# The most links followed from RESOLVER, or through a path's directories, as
# the kernel follows at most 40.
LINK_LIMIT = 40


def sandboxed(sandbox: Path, writable: tuple[Path, ...], directory: Path,
              command: list[str]) -> list[str]:
    """``command`` under bubblewrap: the host read-only, ``writable`` and a fresh ``/tmp`` not.

    The host's services under ``SERVICES`` are hidden, but not the resolver
    configuration or a search-path directory without a socket, pipe, or
    directory in it. The command and everything it starts share a new PID
    namespace, which ends when bubblewrap does, so stopping bubblewrap stops
    them all. The network is the host's: the native tool itself must reach
    its provider.
    """
    arguments = [str(sandbox), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                 "--tmpfs", "/tmp", "--tmpfs", str(SERVICES)]
    arguments += _resolver_under_services()
    for entry in dict.fromkeys(os.environ.get("PATH", os.defpath).split(os.pathsep)):
        tools = _in_services(Path(entry)) if Path(entry).is_absolute() else None
        if tools is not None and _holds_no_socket(tools):
            arguments += ["--ro-bind", str(tools), str(tools)]
    for path in writable:
        arguments += ["--bind", str(path), str(path)]
    return [*arguments, "--unshare-pid", "--die-with-parent", "--new-session",
            "--chdir", str(directory), "--", *command]


def _resolver_under_services() -> list[str]:
    """Bubblewrap arguments that recreate each link ``RESOLVER`` takes into ``SERVICES``."""
    arguments: list[str] = []
    path = RESOLVER
    try:
        for _ in range(LINK_LIMIT):
            hidden = _in_services(path)
            path = path if hidden is None else hidden
            if not path.is_symlink():
                if hidden is not None and path.is_file():
                    arguments += ["--ro-bind", str(path), str(path)]
                break
            if hidden is not None:
                arguments += ["--symlink", os.readlink(path), str(path)]
            path = _link_target(path)
    except OSError:
        pass  # a link this user cannot follow leads nowhere the sandbox must keep
    return arguments


def _in_services(path: Path) -> Path | None:
    """Where absolute ``path`` lies under ``SERVICES``, through the directory links
    that lead there, or ``None`` when it does not lead there.

    Links are followed one at a time, and the first name under ``SERVICES`` is
    kept as it is, with the path's last component, as the sandbox must hold
    each of them at its own name. A directory this user cannot search leads
    nowhere.
    """
    try:
        for _ in range(LINK_LIMIT):
            current, rest = Path(path.anchor), path.parts[1:]
            for index, part in enumerate(rest):
                current = current / part
                if current.is_relative_to(SERVICES):
                    return current.joinpath(*rest[index + 1:])
                if index < len(rest) - 1 and current.is_symlink():
                    path = _link_target(current).joinpath(*rest[index + 1:])
                    break
            else:
                return None
    except OSError:
        return None
    return None


def _link_target(link: Path) -> Path:
    """Where the link ``link`` points, as an absolute path its own links may still lead on from."""
    return Path(os.path.normpath(link.parent / os.readlink(link)))


def _holds_no_socket(directory: Path) -> bool:
    """Whether ``directory`` holds no socket, pipe, or directory that could hold one."""
    try:
        return directory.is_dir() and not any(
            entry.is_dir() or entry.is_socket() or entry.is_fifo()
            for entry in directory.iterdir())
    except OSError:
        return False
