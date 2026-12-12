"""Failure-path tests for the Docker e2e harness (hermetic, no daemon).

The harness promises that every docker resource and temp directory a
launch creates is removed on teardown — including when the container
constructor fails halfway (companion up, add-on start or inspect
failed). These tests fake the docker CLI to force that halfway failure
and assert nothing leaks.
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "e2e"))
import harness  # noqa: E402


def _fake_docker(calls, fail_on_addon_run):
    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        calls.append(cmd)
        name = cmd[cmd.index("--name") + 1] if "--name" in cmd else ""
        if cmd[:3] == ["docker", "run", "-d"] and fail_on_addon_run(name):
            raise subprocess.CalledProcessError(1, cmd, stderr="boom")
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="172.99.99.99\n",
                                               stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return fake_run


def test_container_ctor_failure_removes_companion(monkeypatch, tmp_path):
    # Given a docker CLI whose add-on `docker run` fails after the
    # fake-supervisor companion started
    # When AddonContainer is constructed
    # Then the companion is force-removed and the error propagates
    calls = []
    monkeypatch.setattr(harness.subprocess, "run",
                        _fake_docker(calls, lambda n: not n.startswith("ha-ghost-e2e-sup-")))
    monkeypatch.setattr(harness.time, "sleep", lambda s: None)
    with pytest.raises(subprocess.CalledProcessError):
        harness.AddonContainer("img", "net", tmp_path, tmp_path / "vol", {})
    removals = [c for c in calls if c[:3] == ["docker", "rm", "-f"]]
    assert any(c[3].startswith("ha-ghost-e2e-sup-") for c in removals), \
        f"companion was not removed; calls: {calls}"


def test_launch_registers_cleanup_before_construction(monkeypatch, tmp_path):
    # Given a container factory that fails during construction
    # When launch() is called
    # Then it raises, and the finalizer registered before construction
    # removes the temp directories launch created
    calls = []
    finalizers = []
    created = []

    def fake_mkdtemp():
        directory = tmp_path / f"dir{len(created)}"
        directory.mkdir()
        created.append(directory)
        return directory

    def broken_container(*args, **kwargs):
        raise RuntimeError("constructor failed")

    monkeypatch.setattr(harness.subprocess, "run",
                        _fake_docker(calls, lambda n: False))
    monkeypatch.setattr(harness.tempfile, "mkdtemp", fake_mkdtemp)
    monkeypatch.setattr(harness, "AddonContainer", broken_container)
    with pytest.raises(RuntimeError):
        harness.launch("img", "net", {}, addfinalizer=finalizers.append)
    assert finalizers, "cleanup must be registered before the container is built"
    for finalizer in finalizers:
        finalizer()
    assert not any(directory.exists() for directory in created), \
        "launch leaked its temp directories"
