"""Docker e2e harness for the Ghost add-on.

Boots the built add-on image under its real s6 init with host-mounted
/data (options.json stands in for the Supervisor) and /config (the blog
volume), and speaks HTTP to it. Every docker call carries a timeout; host
directories the container wrote are chowned back before removal because
the container runs as root.
"""

import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import warnings
from collections import namedtuple
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

IMAGE_TAG = "ha-ghost-e2e:local"
GHOST_PORT = 2368
INGRESS_PORT = 2369
INGRESS_TOKEN = "ZmFrZS1pbmdyZXNzLXRva2VuLWZvci1lMmUtdGVzdHM"
INGRESS_PATH = f"/api/hassio_ingress/{INGRESS_TOKEN}"

LAUNCHED = []

Response = namedtuple("Response", ["status", "headers", "body"])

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


def chown(path, uid, gid):
    try:
        subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--entrypoint", "chown",
             "-v", f"{path}:/x", IMAGE_TAG, "-R", f"{uid}:{gid}", "/x"],
            capture_output=True, text=True, timeout=120, check=True,
        )
        return True
    except (subprocess.SubprocessError, OSError) as error:
        warnings.warn(f"e2e: could not reclaim {path} ({error}); leaving as-is")
        return False


def reclaim(path):
    return chown(path, os.getuid(), os.getgid())


def remove_tree(path):
    path = Path(path)
    if not path.exists():
        return
    reclaim(path)
    shutil.rmtree(path, ignore_errors=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(
    _NoRedirect(), urllib.request.ProxyHandler({})
)


FAKE_SUPERVISOR_JS = """
const http = require("http"), fs = require("fs");
const ok = (res, data) => {
    res.writeHead(200, {"content-type": "application/json"});
    res.end(JSON.stringify({result: "ok", data: data}));
};
http.createServer((req, res) => {
    const path = req.url.split("?")[0];
    if (path === "/addons/self/options/config") {
        let data = {};
        try { data = JSON.parse(fs.readFileSync("/data/options.json", "utf8")); } catch (e) {}
        ok(res, data);
    } else if (path === "/supervisor/ping") {
        ok(res, "pong");
    } else if (path === "/addons/self/info" || path === "/info"
               || path === "/supervisor/info" || path === "/core/info") {
        ok(res, {});
    } else {
        res.writeHead(404, {"content-type": "application/json"});
        res.end(JSON.stringify({result: "error", message: "not found"}));
    }
}).listen(80);
"""


class AddonContainer:
    def __init__(self, image, network, data_dir, volume, options):
        self.name = f"ha-ghost-e2e-{uuid.uuid4().hex}"
        self.supervisor_name = f"ha-ghost-e2e-sup-{uuid.uuid4().hex}"
        self.data_dir = Path(data_dir)
        self.volume = Path(volume)
        self.set_options(options)
        # The base image's bashio reads the add-on options from the
        # Supervisor API (GET /addons/self/options/config), not from the
        # file, so every container gets a companion that serves the mounted
        # options.json under the hostname `supervisor`. It is read per
        # request, so set_options + restart picks new options up.
        try:
            subprocess.run(
                ["docker", "run", "-d", "--name", self.supervisor_name,
                 "--network", network, "-v", f"{self.data_dir}:/data",
                 "--entrypoint", "node", image, "-e", FAKE_SUPERVISOR_JS],
                capture_output=True, text=True, timeout=120, check=True,
            )
            supervisor_ip = subprocess.run(
                ["docker", "inspect", "-f",
                 "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                 self.supervisor_name],
                capture_output=True, text=True, timeout=60, check=True,
            ).stdout.strip()
            time.sleep(1)
            # The real add-on runs with tmpfs /tmp (config.yaml); plain docker
            # run would keep bashio's /tmp/.bashio options cache across
            # `docker restart`, so a restart would not pick up new options.
            subprocess.run(
                ["docker", "run", "-d", "--name", self.name, "--network", network,
                 "--tmpfs", "/tmp",
                 "--add-host", f"supervisor:{supervisor_ip}",
                 "-v", f"{self.data_dir}:/data", "-v", f"{self.volume}:/config",
                 "-p", f"127.0.0.1::{GHOST_PORT}", "-p", f"127.0.0.1::{INGRESS_PORT}",
                 image],
                capture_output=True, text=True, timeout=120, check=True,
            )
        except Exception:
            # launch() has no finalizer for this object yet — never leave the
            # companion running (it would also block the network's teardown).
            subprocess.run(["docker", "rm", "-f", self.supervisor_name],
                           capture_output=True, text=True, timeout=60)
            raise

    @property
    def blog_dir(self):
        return self.volume / "ghost"

    def set_options(self, options):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "options.json").write_text(
            json.dumps(options), encoding="utf-8"
        )

    def port(self, inner):
        out = subprocess.run(
            ["docker", "port", self.name, f"{inner}/tcp"],
            capture_output=True, text=True, timeout=60, check=True,
        )
        return int(out.stdout.splitlines()[0].rsplit(":", 1)[1])

    def get(self, inner_port, path, headers=None):
        url = f"http://127.0.0.1:{self.port(inner_port)}{path}"
        request = urllib.request.Request(url, headers=headers or {})
        try:
            with _OPENER.open(request, timeout=10) as response:
                return Response(
                    response.status,
                    {k.lower(): v for k, v in response.headers.items()},
                    response.read(),
                )
        except urllib.error.HTTPError as error:
            return Response(
                error.code,
                {k.lower(): v for k, v in error.headers.items()},
                error.read(),
            )

    def logs(self):
        result = subprocess.run(
            ["docker", "logs", self.name],
            capture_output=True, text=True, timeout=60,
        )
        return result.stdout + result.stderr

    def exec(self, cmd):
        return subprocess.run(
            ["docker", "exec", self.name, *cmd],
            capture_output=True, text=True, timeout=60,
        )

    def read_file(self, container_path):
        result = subprocess.run(
            ["docker", "exec", self.name, "cat", container_path],
            capture_output=True, timeout=60, check=True,
        )
        return result.stdout

    def state_running(self):
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", self.name],
            capture_output=True, text=True, timeout=60,
        )
        return result.stdout.strip() == "true"

    def exit_code(self):
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.ExitCode}}", self.name],
            capture_output=True, text=True, timeout=60,
        )
        return int(result.stdout.strip())

    def wait_ready(self, deadline_s=120):
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            if not self.state_running():
                raise RuntimeError(
                    f"{self.name} exited before becoming ready:\n{self.logs()[-4000:]}"
                )
            try:
                if self.get(GHOST_PORT, "/").status == 200:
                    return
            except (OSError, http.client.HTTPException, subprocess.CalledProcessError):
                pass
            time.sleep(1)
        raise RuntimeError(
            f"{self.name} not ready within {deadline_s}s:\n{self.logs()[-4000:]}"
        )

    def wait_stopped(self, deadline_s=60):
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            if not self.state_running():
                return True
            time.sleep(1)
        return False

    def restart(self, deadline_s=60):
        subprocess.run(
            ["docker", "restart", self.name],
            capture_output=True, text=True, timeout=120, check=True,
        )
        self.wait_ready(deadline_s)

    def stop(self):
        for name in (self.name, self.supervisor_name):
            subprocess.run(
                ["docker", "rm", "-f", name],
                capture_output=True, text=True, timeout=60,
            )

    def graceful_stop(self):
        subprocess.run(
            ["docker", "stop", self.name],
            capture_output=True, text=True, timeout=60, check=True,
        )


def launch(image, network, options, addfinalizer, data_dir=None, volume=None,
           wait=True):
    if options is None:
        options = default_options()
    created = []
    if data_dir is None:
        data_dir = Path(tempfile.mkdtemp())
        data_dir.chmod(0o755)
        created.append(data_dir)
    if volume is None:
        volume = Path(tempfile.mkdtemp())
        volume.chmod(0o755)
        created.append(volume)
    started = []

    def cleanup():
        if started:
            started[0].stop()
        for directory in created:
            remove_tree(directory)

    # Registered before construction: a constructor that fails halfway must
    # still get its temp directories cleaned up.
    addfinalizer(cleanup)
    container = AddonContainer(image, network, data_dir, volume, options)
    started.append(container)
    LAUNCHED.append(container)
    if wait:
        container.wait_ready()
    return container
