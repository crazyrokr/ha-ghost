"""Repository-wide pytest configuration.

The shared ha_addon_e2e plugins must be declared at the top level —
pytest rejects pytest_plugins in nested conftest files. They provide
the HA_ADDON_E2E gate, the docker/e2e_network/mysql fixtures and the
container log dump on failure; everything Ghost-specific stays in
tests/e2e/.
"""

pytest_plugins = ("ha_addon_e2e.plugin", "ha_addon_e2e.mysql")
