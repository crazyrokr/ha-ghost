"""Fixtures for the Docker e2e suite.

The whole package is skipped unless GHOST_E2E=1, so the regular test run
stays fast and hermetic; with the gate on, a missing Docker daemon is a
hard failure, never a silent green.
"""

import os
import subprocess
import sys
import time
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


MYSQL_ROOT_PASSWORD = "e2e-root"


class MysqlServer:
    """Handle on the session mysql container; queries run via docker exec."""

    def __init__(self, name):
        self.name = name
        self.host = name

    def _mysql(self, sql):
        result = subprocess.run(
            ["docker", "exec", self.name, "mysql", "-h127.0.0.1", "-uroot",
             f"-p{MYSQL_ROOT_PASSWORD}", "-N", "-e", sql],
            capture_output=True, text=True, timeout=60, check=True,
        )
        return result.stdout

    def create_database(self, name):
        self._mysql(f"CREATE DATABASE {name}")

    def count_tables(self, schema):
        return int(self._mysql(
            "SELECT COUNT(*) FROM information_schema.tables "
            f"WHERE table_schema = '{schema}'"
        ).strip())

    def count_named_tables(self, schema, names):
        quoted = ", ".join(f"'{name}'" for name in names)
        return int(self._mysql(
            "SELECT COUNT(*) FROM information_schema.tables "
            f"WHERE table_schema = '{schema}' AND table_name IN ({quoted})"
        ).strip())

    def logs(self):
        result = subprocess.run(
            ["docker", "logs", self.name], capture_output=True, text=True,
            timeout=60,
        )
        return result.stdout + result.stderr


@pytest.fixture(scope="session")
def mysql(docker, e2e_network):
    name = f"ha-ghost-e2e-mysql-{os.getpid()}"
    # Explicit pull (timeout=300, one retry): anonymous Docker Hub pulls can
    # hit rate limits, and an implicit pull inside `docker run` would fall
    # under the routine 60 s cap.
    for attempt in (1, 2):
        pull = subprocess.run(["docker", "pull", "mysql:8.4"],
                              capture_output=True, text=True, timeout=300)
        if pull.returncode == 0:
            break
        if attempt == 2:
            pytest.fail(f"could not pull mysql:8.4: {pull.stderr[-2000:]}")
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--network", e2e_network,
         "-e", f"MYSQL_ROOT_PASSWORD={MYSQL_ROOT_PASSWORD}", "mysql:8.4"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    try:
        # TCP ping only: the image's temporary --skip-networking init server
        # answers a socket ping before the real server restarts.
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            ping = subprocess.run(
                ["docker", "exec", name, "mysqladmin", "ping", "-h127.0.0.1",
                 "-uroot", f"-p{MYSQL_ROOT_PASSWORD}"],
                capture_output=True, text=True, timeout=60,
            )
            if ping.returncode == 0:
                break
            time.sleep(2)
        else:
            pytest.fail(f"mysql did not become ready:\n"
                        f"{MysqlServer(name).logs()[-4000:]}")
        yield MysqlServer(name)
    finally:
        subprocess.run(["docker", "rm", "-f", name],
                       capture_output=True, text=True, timeout=60)


@pytest.fixture(scope="session")
def booted_addon(request, ghost_image, e2e_network):
    addon = harness.launch(ghost_image, e2e_network, None,
                           addfinalizer=request.addfinalizer)
    addon.boot_log = addon.logs()
    return addon
