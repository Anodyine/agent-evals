"""The bubblewrap sandbox that OpenCode, Claude Code, and Pi run their tool in.

These tests build the sandbox's command and need no bubblewrap, except the
last, which runs the host's bubblewrap and is skipped without it.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from agent_harness_evals import bubblewrap
from agent_harness_evals.bubblewrap import sandboxed
from tests.bwrap_helpers import BWRAP, needs_bwrap


def test_the_sandbox_keeps_a_resolver_configuration_that_links_into_the_hidden_services(
        tmp_path, monkeypatch):
    services = tmp_path / "run"
    stub = services / "resolve" / "stub-resolv.conf"
    stub.parent.mkdir(parents=True)
    stub.write_text("nameserver 127.0.0.53\n")
    (tmp_path / "resolv.conf").symlink_to(stub)
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 5] == ["--tmpfs", str(services),
                                          "--ro-bind", str(stub), str(stub)]


def test_the_sandbox_keeps_each_link_the_resolver_configuration_takes_through_them(
        tmp_path, monkeypatch):
    services = tmp_path / "run"
    managed = services / "NetworkManager" / "resolv.conf"
    hop = services / "resolvconf" / "resolv.conf"
    for path in (managed, hop):
        path.parent.mkdir(parents=True)
    managed.write_text("nameserver 192.0.2.53\n")
    hop.symlink_to("../NetworkManager/resolv.conf")
    (tmp_path / "resolv.conf").symlink_to(hop)
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 8] == [
        "--tmpfs", str(services), "--symlink", "../NetworkManager/resolv.conf", str(hop),
        "--ro-bind", str(managed), str(managed)]


def test_the_sandbox_follows_a_resolver_link_through_a_linked_directory_into_the_services(
        tmp_path, monkeypatch):
    services = tmp_path.resolve() / "run"
    managed = services / "NetworkManager" / "resolv.conf"
    managed.parent.mkdir(parents=True)
    managed.write_text("nameserver 192.0.2.53\n")
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "run").symlink_to("../run")
    (tmp_path / "resolv.conf").symlink_to(tmp_path / "var" / "run" / "NetworkManager" / "resolv.conf")
    tools = services / "bin"
    tools.mkdir()
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", str(tmp_path / "var" / "run" / "bin"))

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 8] == ["--tmpfs", str(services),
                                          "--ro-bind", str(managed), str(managed),
                                          "--ro-bind", str(tools), str(tools)]


def test_the_sandbox_stops_at_the_first_link_into_the_services_a_linked_directory_takes(
        tmp_path, monkeypatch):
    base = tmp_path.resolve()
    services = base / "run"
    (services / "c" / "bin").mkdir(parents=True)
    (services / "c" / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    (services / "b").symlink_to("c")
    (base / "alt").symlink_to(services / "b")
    (base / "resolv.conf").symlink_to(base / "alt" / "resolv.conf")
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", base / "resolv.conf")
    monkeypatch.setenv("PATH", str(base / "alt" / "bin"))

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    # Kept at the name the host's links reach first, so /alt still leads there.
    hidden = command.index("--tmpfs", command.index("/tmp"))
    kept, tools = services / "b" / "resolv.conf", services / "b" / "bin"
    assert command[hidden:hidden + 8] == ["--tmpfs", str(services),
                                          "--ro-bind", str(kept), str(kept),
                                          "--ro-bind", str(tools), str(tools)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_a_search_path_or_resolver_behind_a_directory_it_cannot_search_is_not_kept(
        tmp_path, monkeypatch):
    services, locked = tmp_path / "run", tmp_path / "locked"
    (locked / "x" / "bin").mkdir(parents=True)
    (locked / "x" / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    (tmp_path / "resolv.conf").symlink_to(locked / "x" / "resolv.conf")
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", str(locked / "x" / "bin"))
    locked.chmod(0)
    try:
        command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])
    finally:
        locked.chmod(0o700)

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden + 2] == "--unshare-pid"


@pytest.fixture
def short_directory():
    """A directory with a short path, since a socket's path has a small length limit."""
    with tempfile.TemporaryDirectory(prefix="ahe-", dir="/tmp") as directory:
        yield Path(directory)


def test_the_sandbox_keeps_the_commands_on_the_search_path_under_the_hidden_services(
        tmp_path, short_directory, monkeypatch):
    services, elsewhere = short_directory / "run", tmp_path / "usr" / "bin"
    tools, nested, sockets = (services / "current-system" / "sw" / "bin",
                              services / "nested", services / "u")
    for directory in (tools, nested / "systemd", sockets, elsewhere):
        directory.mkdir(parents=True)
    (tools / "git").write_text("#!/bin/sh\n")
    (tools / "removed").symlink_to(tmp_path / "no-such-command")
    monkeypatch.setattr(bubblewrap, "SERVICES", services)
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", os.pathsep.join(
        [str(tools), str(elsewhere), str(nested), str(sockets), str(services / "missing"),
         "relative"]))

    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(sockets / "bus"))
        command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 5] == ["--tmpfs", str(services),
                                          "--ro-bind", str(tools), str(tools)]
    assert str(elsewhere) not in command
    # A directory that could hold a service's socket is not a directory of commands.
    assert str(nested) not in command and str(sockets) not in command


# The sandbox itself, with the host's bubblewrap.

@needs_bwrap
def test_a_command_in_the_sandbox_sees_none_of_the_hosts_services_under_run(tmp_path):
    listing = ("import json, os; print(json.dumps([sorted(os.listdir('/run')),"
               " open('/etc/resolv.conf').read() if os.path.exists('/etc/resolv.conf') else None]))")

    probe = subprocess.run(sandboxed(BWRAP, (tmp_path,), tmp_path, [sys.executable, "-c", listing]),
                           capture_output=True, text=True, timeout=30, check=True)

    services, resolver = json.loads(probe.stdout)
    # At most what the sandbox may keep on purpose: each link of the resolver
    # configuration, the writable directory, and the search path's directories.
    links, link = [], Path("/etc/resolv.conf")
    for _ in range(bubblewrap.LINK_LIMIT):
        links.append(link)
        if not link.is_symlink():
            break
        link = Path(os.path.normpath(link.parent / os.readlink(link)))
    search_path = [Path(entry) for entry in os.environ["PATH"].split(os.pathsep)]
    allowed = set()
    for path in (*links, tmp_path, *search_path):
        if path.is_absolute():
            for form in (path, Path(os.path.realpath(path.parent)) / path.name):
                if form.is_relative_to("/run"):
                    allowed.update(form.relative_to("/run").parts[:1])
    assert set(services) <= allowed
    if Path("/etc/resolv.conf").is_file():
        assert resolver == Path("/etc/resolv.conf").read_text()
