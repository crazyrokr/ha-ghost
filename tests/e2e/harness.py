"""Ghost-specific e2e helpers on top of the shared ha-addon-e2e harness.

The generic container lifecycle, fake-supervisor companion and teardown
helpers live in the ha_addon_e2e package (crazyrokr/gha-workflows);
this module binds them to Ghost: the ports the add-on listens on, the
option defaults from ghost/config.yaml, and the log parsers for Ghost's
pretty-printed console and bunyan file transports.
"""

import json
import platform
import re
import subprocess
from pathlib import Path

import yaml
from ha_addon_e2e import LAUNCHED, Response, chown, launch as _core_launch  # noqa: F401
from ha_addon_e2e import reclaim, remove_tree  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

IMAGE_TAG = "ha-ghost-e2e:local"
GHOST_PORT = 2368
INGRESS_PORT = 2369
INGRESS_TOKEN = "ZmFrZS1pbmdyZXNzLXRva2VuLWZvci1lMmUtdGVzdHM"
INGRESS_PATH = f"/api/hassio_ingress/{INGRESS_TOKEN}"

_ARCH_BY_MACHINE = {
    "x86_64": "amd64",
    "AMD64": "amd64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
}


def default_options():
    config = yaml.safe_load(
        (REPO_ROOT / "ghost" / "config.yaml").read_text(encoding="utf-8")
    )
    return dict(config["options"])


def build_image():
    arch = _ARCH_BY_MACHINE[platform.machine()]
    result = subprocess.run(
        ["docker", "build", "-t", IMAGE_TAG, "--build-arg", f"BUILD_ARCH={arch}",
         str(REPO_ROOT / "ghost")],
        capture_output=True, text=True, timeout=1200,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"docker build failed (exit {result.returncode}):\n"
            f"{(result.stderr or result.stdout)[-4000:]}"
        )


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Ghost's stdout transport is pretty-printed: '[2026-12-11 20:26:06] INFO msg';
# bashio logs '[20:26:05] ERROR: msg'. The bunyan JSON lives in the log files.
# Levels count Ghost lines only (date-stamped) — bashio's own INFO lines are
# the add-on scripts, not the application log the log_console option toggles.
# Errors count both shapes: any ERROR on the console is a finding.
_GHOST_PRETTY_LEVEL = re.compile(r"^\[\d{4}-\d{2}-\d{2} [\d:]+\] ([A-Z]+)")
_ANY_PRETTY_LEVEL = re.compile(r"^\[(?:[\d\-]+ [\d:]+|[\d:]+)\] ([A-Z]+)")
_LEVEL_NUMBERS = {"trace": 10, "debug": 20, "info": 30, "warn": 40,
                  "error": 50, "fatal": 60}


def console_levels(text):
    levels = []
    for line in _ANSI.sub("", text).splitlines():
        match = _GHOST_PRETTY_LEVEL.match(line)
        if match and match.group(1).lower() in _LEVEL_NUMBERS:
            levels.append(_LEVEL_NUMBERS[match.group(1).lower()])
    return levels


def console_error_lines(text):
    errors = []
    for line in _ANSI.sub("", text).splitlines():
        match = _ANY_PRETTY_LEVEL.match(line)
        if match and match.group(1).lower() == "error":
            errors.append(line)
    return errors


def file_levels(text, name="Log"):
    """Bunyan levels of the JSON lines the file transport writes.

    Ghost names its bunyan logger group "Log", not "ghost".
    """
    levels = []
    for line in text.splitlines():
        if "{" not in line:
            continue
        try:
            record = json.loads(line[line.index("{"):])
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("name") == name and "level" in record:
            levels.append(record["level"])
    return levels


def launch(image, network, options=None, addfinalizer=None, data_dir=None,
           volume=None, wait=True):
    if options is None:
        options = default_options()
    return _core_launch(image, network, options, addfinalizer,
                        ports=(GHOST_PORT, INGRESS_PORT),
                        data_dir=data_dir, volume=volume, wait=wait)
