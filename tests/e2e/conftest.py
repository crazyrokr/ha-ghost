"""Fixtures for the Docker e2e suite.

The whole package is skipped unless GHOST_E2E=1, so the regular test run
stays fast and hermetic; with the gate on, a missing Docker daemon is a
hard failure, never a silent green.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402

E2E_DIR = Path(__file__).resolve().parent


def pytest_collection_modifyitems(config, items):
    if os.environ.get("GHOST_E2E") == "1":
        return
    skip = pytest.mark.skip(reason="Docker e2e suite: set GHOST_E2E=1")
    for item in items:
        if item.path.is_relative_to(E2E_DIR):
            item.add_marker(skip)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when in ("setup", "call") and report.failed:
        for container in harness.LAUNCHED:
            try:
                tail = container.logs()[-20000:]
            except Exception as error:  # diagnostics must never mask the failure
                tail = f"logs unavailable: {error}"
            report.sections.append((f"docker logs {container.name}", tail))
    return report


@pytest.fixture(scope="session")
def docker():
    try:
        subprocess.run(["docker", "version"], capture_output=True, timeout=30,
                       check=True)
    except (subprocess.SubprocessError, OSError):
        if os.environ.get("GHOST_E2E") == "1":
            pytest.fail("GHOST_E2E=1 but the Docker daemon is not available")
        pytest.skip("Docker is not available")


@pytest.fixture(scope="session")
def ghost_image(docker):
    harness.build_image()
    return harness.IMAGE_TAG


@pytest.fixture(scope="session")
def e2e_network(docker):
    name = f"ha-ghost-e2e-{os.getpid()}"
    subprocess.run(["docker", "network", "create", name],
                   capture_output=True, text=True, timeout=60, check=True)
    yield name
    subprocess.run(["docker", "network", "rm", name],
                   capture_output=True, text=True, timeout=60)


@pytest.fixture
def start_addon(request, ghost_image, e2e_network):
    def factory(options=None, volume=None, wait=True):
        return harness.launch(ghost_image, e2e_network, options,
                              addfinalizer=request.addfinalizer,
                              volume=volume, wait=wait)

    return factory


@pytest.fixture(scope="session")
def booted_addon(request, ghost_image, e2e_network):
    addon = harness.launch(ghost_image, e2e_network, None,
                           addfinalizer=request.addfinalizer)
    addon.boot_log = addon.logs()
    return addon
