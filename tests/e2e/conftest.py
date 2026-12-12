"""Fixtures for the Ghost Docker e2e suite.

The gate, the docker/e2e_network/mysql fixtures and the failure log dump
come from the shared ha_addon_e2e plugins (declared in the root
conftest.py); this file keeps what is Ghost-specific: building the image
and the add-on container fixtures.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402


@pytest.fixture(scope="session")
def ghost_image(docker):
    harness.build_image()
    return harness.IMAGE_TAG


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
