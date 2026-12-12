# Docker End-to-End Test Suite Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A scripted, opt-in pytest suite that builds the add-on image, boots it under the real s6 init against a fake supervisor, and verifies the runtime behaviors a dependency upgrade can break — so every Ghost/pnpm/Node bump gets automated proof, not just the hermetic stubs.

**Architecture:** New `tests/e2e/` package, skipped unless `GHOST_E2E=1` (so the external CI test job that runs `pytest tests -v` keeps passing unchanged). A session-scoped fixture builds `ghost/Dockerfile` once; per-test fixtures start a container with host-mounted `/data` (options.json = the fake supervisor) and `/config` (the blog volume), plus a `mysql:8.4` and helpers for restart, logs and HTTP. Scenarios mirror the manual e2e record in the ADR: fresh SQLite boot, restart, option changes through the container environment, MySQL migration and revert, legacy-volume migration, ingress rewriting through the real proxy.

**Tech Stack:** Python 3.13, pytest (stdlib only otherwise: `subprocess`, `urllib`, `http.client`, `json`, `uuid`, `tempfile`, `platform`, `shutil`, `gzip`, `re`, `sqlite3`), Docker CLI, `mysql:8.4`.

**Spec:** `docs/adr/0001-ghost-addon-architecture.md` — the "End-to-end in Docker" and per-release e2e paragraphs (lines ~588–640) enumerate the behaviors this plan automates.

## Global Constraints

- All code/comments: Latin characters, English only (CLAUDE.md).
- No new Python dependencies: stdlib + pytest + PyYAML only; `tests/requirements.txt` stays as-is.
- The suite must be invisible to `pytest tests -v` without `GHOST_E2E=1`: every test collected from `tests/e2e/` is skipped, not errored. Test files are named `test_e2e_*.py` so they can never collide (prepend-import mode) with the hermetic `tests/test_*.py` basenames. Test modules import the harness as a plain `import harness` (no `__init__.py`; pytest puts `tests/e2e/` on `sys.path`).
- With `GHOST_E2E=1` a missing Docker daemon is a hard failure (`pytest.fail`), never a skip — the CI job must never go green having run zero tests.
- Every docker resource a test creates is removed on teardown with `docker rm -f` (no 10 s s6 stop grace) and every host directory with `harness.remove_tree` (the container writes as root/ghost; a plain `shutil.rmtree` fails on Linux for nested root-owned dirs). `remove_tree` is idempotent (missing path is a no-op).
- Ports inside the container: Ghost `2368`, ingress proxy `2369`. Host ports are random (`-p 127.0.0.1::PORT`) and resolved on every call, never cached.
- Ghost boot deadline: 120 s to first HTTP 200 on `/` (fresh boot runs migrations); restart deadline: 60 s by default, 120 s when the restart triggers a fresh migration (mysql→sqlite revert).
- Log assertions parse bunyan JSON: `console_levels` extracts the `level` of every line that contains a `{` (parsing from the first `{`, so a prefixed line still parses) and ignores lines with no JSON. Never substring-match `"level":50`.
- Every `subprocess.run` in the harness carries `timeout=`: 60 s for routine docker calls, 1200 s for the image build, 300 s for the mysql image pull — so no hung docker call can eat the CI job timeout, and neither the build nor the first pull dies under a routine cap.
- Commits: message written to `/tmp/<timestamp>-commit-msg.txt`, committed with `git commit -F`, ending with the `Co-Authored-By: Claude Code <noreply@anthropic.com>` line.
- Out of scope (deliberate): SMTP/mail e2e and browser (Playwright) sessions. Mail option plumbing is covered by the hermetic script tests; the browser flows are covered by the hermetic proxy/theme tests. Record this in the ADR entry (Task 6).

## File Structure

```
tests/e2e/
  conftest.py                 # GHOST_E2E skip gate (path-filtered), docker/image/network/mysql fixtures,
                              # _launch helper, start_addon/booted_addon, failure-log-dump hook
  harness.py                  # AddonContainer, build_image, default_options, console_levels,
                              # reclaim/remove_tree
  test_e2e_boot_sqlite.py     # fresh boot, restart, console log (Task 1)
  test_e2e_options.py         # url option apply/clear, log_console off, options.json with missing keys (Task 2)
  test_e2e_mysql.py           # mysql migration, revert to sqlite, incomplete mysql options fail loudly (Task 3)
  test_e2e_legacy_volume.py   # legacy in-volume app layout migrated in place (Task 4)
  test_e2e_ingress.py         # real proxy: rewrite, Content-Length/Location, passthrough, spoofs (Task 5)
Modify: .github/workflows/cicd.yaml        # new e2e job + PR trigger fix (Task 6)
Modify: tests/test_ci_config.py            # pin the new job (Task 6)
Modify: docs/adr/0001-ghost-addon-architecture.md  # append e2e-suite record (Task 6)
Modify: README.md                          # "Running the e2e suite" section (Task 6)
```

## Review Focus

Failure modes a Ghost/pnpm bump can introduce that are easy to forget when writing the happy-path boot test — each gets a test in the task named:

1. **options.json missing keys entirely** (bashio returns the literal string `"null"` for absent options, unlike the empty strings the schema defaults produce): a container started with `{}` must still boot on SQLite with console logging (Task 2); `db_type: mysql` with the other db keys absent must fail loudly, not treat `"null"` as a set value (Task 3).
2. **Stale container-environment variables after an option is reverted** (the options live in `/run/s6/container_environment/database__*` etc., rewritten on every boot): after a mysql→sqlite revert, no `database__connection__{host,port,user,password,database}` file may remain and `database__client` must read `sqlite3` — Task 3.
3. **Incomplete mysql options must fail loudly, not crash-loop**: `db_type: mysql` without host/user/name (absent or empty) → container exits non-zero, log names `db_host` — Task 3.
4. **Near-valid spoofed `X-Ingress-Path` must not rewrite anything**: the proxy accepts exactly `^/api/hassio_ingress/[A-Za-z0-9_-]+$`; trailing slash, empty token, `..`, inner whitespace, quotes/angle-brackets must all pass through byte-identical (note: Node's HTTP parser strips *outer* whitespace from header values, so only inner whitespace is a real spoof) — Task 5.
5. **Direct (non-ingress) traffic must stay byte-identical after any proxy change**, including non-HTML responses (asset and JSON) with a valid header; and rewritten responses must carry a `Content-Length` matching the rewritten body, with rewritten `Location` headers on redirects — Task 5.

---

### Task 1: Harness + fresh SQLite boot

**Files:**
- Create: `tests/e2e/conftest.py`
- Create: `tests/e2e/harness.py`
- Create: `tests/e2e/test_e2e_boot_sqlite.py`

**Interfaces:**
- Consumes: nothing (first task).
- Produces (used by Tasks 2–5):
  - `harness.IMAGE_TAG = "ha-ghost-e2e:local"`, `harness.GHOST_PORT = 2368`, `harness.INGRESS_PORT = 2369`, `harness.INGRESS_TOKEN = "ZmFrZS1pbmdyZXNzLXRva2VuLWZvci1lMmUtdGVzdHM"` (43 URL-safe chars, realistic Supervisor token length), `harness.INGRESS_PATH = f"/api/hassio_ingress/{INGRESS_TOKEN}"`
  - `harness.default_options() -> dict` — the `options:` mapping parsed from `ghost/config.yaml` (PyYAML).
  - `harness.build_image()` — `docker build -t ha-ghost-e2e:local --build-arg BUILD_ARCH=<arch> <REPO_ROOT>/ghost` with `timeout=1200`, printing the output tail on failure; `<arch>` maps `platform.machine()`: `x86_64→amd64`, `AMD64→amd64`, `aarch64→aarch64`, `arm64→aarch64` (the Dockerfile's FROM lines are digest-pinned absolutes; only `BUILD_ARCH` is needed).
  - `harness.console_levels(text: str, name: str = "ghost") -> list[int]` — for each line containing `{`, `json.loads(line[line.index("{"):])` in a try/except; collect `level` only from objects whose `name` equals `name` (Ghost's bunyan logger stamps every record; the ingress proxy logs plain text only — verified in source — so the filter pins assertions to Ghost's own log and no other service can satisfy them). Non-JSON lines (s6/bashio chatter) are ignored.
  - `harness.chown(path: Path, uid: int, gid: int) -> bool` — `docker run --rm --network none --entrypoint chown -v <path>:/x ha-ghost-e2e:local -R <uid>:<gid> /x`; on failure `warnings.warn` and return `False` (callers then rely on `ignore_errors` paths — a silent fallback that leaks root-owned dirs must be visible). `harness.reclaim(path)` is `chown(path, os.getuid(), os.getgid())`.
  - `harness.remove_tree(path: Path)` — `reclaim(path)` then `shutil.rmtree(path, ignore_errors=True)`; missing path is a no-op.
  - `harness.Response` — namedtuple `(status: int, headers: dict, body: bytes)`; `headers` keys are lower-cased (case-insensitive lookups by convention).
  - `harness.AddonContainer(image: str, network: str, data_dir: Path, volume: Path, options: dict)` — the constructor writes `options.json` into `data_dir` and runs `docker run -d --name ha-ghost-e2e-<uuid4hex> --network <network> -v <data_dir>:/data -v <volume>:/config -p 127.0.0.1::2368 -p 127.0.0.1::2369 <image>`. It does **not** wait for readiness (so a failed boot still yields the object and its cleanup). Methods:
    - `port(inner: int) -> int` — parses `docker port <name> <inner>/tcp` on every call (never cached); raises `subprocess.CalledProcessError` if the container is gone
    - `get(inner_port: int, path: str, headers: dict | None = None) -> Response` — `urllib.request` with a no-redirect opener built with `ProxyHandler({})` (the default opener honors `http_proxy`/`HTTP_PROXY` and would route localhost through a dev/corporate proxy) and `timeout=10`; catches `urllib.error.HTTPError` and returns `Response(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read())`
    - `logs() -> str` — combined `docker logs` output
    - `exec(cmd: list[str]) -> subprocess.CompletedProcess` — `capture_output=True, text=True`
    - `read_file(container_path: str) -> bytes` — `docker exec <name> cat <path>` stdout; host-side reads of container-written files can hit `PermissionError` on Linux CI (container uids, possibly 0600 modes), so tests read container-owned content through this
    - `set_options(options: dict) -> None` — rewrites `<data_dir>/options.json`
    - `state_running() -> bool` and `exit_code() -> int` (via `docker inspect -f '{{.State.Running}}'` / `{{.State.ExitCode}}`)
    - `wait_ready(deadline_s: int = 120)` — each iteration: if not `state_running()`, raise with the log tail (fail fast on a crashed container); else poll `GET /` on `GHOST_PORT` until 200, swallowing `OSError`, `http.client.HTTPException` (docker-proxy holds the published port before Ghost listens, so expect resets/empty replies, not only refusals) and `subprocess.CalledProcessError` from `port()` (container may die between the running check and the port lookup); on deadline expiry raise with the log tail too, so slow-boot failures are diagnosable from the exception alone
    - `wait_stopped(deadline_s: int = 60) -> bool`
    - `restart(deadline_s: int = 60)` — `docker restart` then `wait_ready(deadline_s)`
    - `stop()` — `docker rm -f` (teardown)
    - `graceful_stop()` — `docker stop` (a real add-on stop; lets Ghost close the SQLite journal cleanly)
    - `blog_dir: Path` — `volume / "ghost"` (the in-container `/config/ghost`)
  - fixtures in `conftest.py`:
    - `docker` (session) — runs `docker version`; on failure `pytest.fail` when `GHOST_E2E=1`, else `pytest.skip`. `ghost_image`, `e2e_network` and `mysql` all depend on it.
    - `ghost_image` (session) — calls `build_image()`, returns the tag string `harness.IMAGE_TAG`.
    - `e2e_network` (session) — creates `ha-ghost-e2e-<pid>`, returns the network name string; removed on teardown.
    - `harness.LAUNCHED: list[AddonContainer]` + `harness.launch(image, network, options, addfinalizer, data_dir=None, volume=None, wait=True) -> AddonContainer` — the single construction path, living in `harness` (test modules cannot import `conftest`): `if options is None: options = default_options()` (an explicit `{}` must stay `{}`); creates host tmp dirs for `data_dir`/`volume` when not given and `chmod`s them `0o755` (mkdtemp's 0700 is stricter than a real HA root-owned mount and needlessly blocks unprivileged container writes); constructs the container and appends it to `harness.LAUNCHED` **before** waiting; calls `addfinalizer(...)` for `docker rm -f` plus `remove_tree` of factory-created dirs only (a caller-supplied volume is never removed by the factory); then `wait_ready()` unless `wait=False`.
    - `start_addon(options=None, volume=None, wait=True)` (function-scoped factory; requests `ghost_image` and `e2e_network` so container teardown is ordered before `docker network rm`) — `harness.launch(..., addfinalizer=request.addfinalizer)`.
    - `booted_addon` (session-scoped; requests `ghost_image` and `e2e_network`) — `harness.launch` with default options; after `wait_ready` snapshots `addon.boot_log = addon.logs()` so boot-log assertions speak only for boot regardless of test order; one boot shared by all read-only tests (Tasks 1 and 5); torn down at session end.
    - skip gate: `pytest_collection_modifyitems` — when `GHOST_E2E != "1"`, add `pytest.mark.skip(reason="Docker e2e suite: set GHOST_E2E=1")` **only to items whose `item.path` is under `tests/e2e/`** (`item.path.is_relative_to(E2E_DIR)`; `item.fspath` is deprecated and pytest is unpinned in CI). The hook receives every session item; without the path filter it would skip the whole hermetic suite.
    - failure hook: `pytest_runtest_makereport` (hookwrapper) — when `report.when in ("setup", "call")` and the report failed, for every container in `harness.LAUNCHED` append `report.sections.append((f"docker logs {c.name}", c.logs()[-20000:]))`. The registry is the point: `item.funcargs` holds the `start_addon` factory (not the containers it made), nothing at all when a fixture's boot times out, and a wrapper object for `mysql` — the registry catches all of them. A `print` inside `makereport` is not captured into the report — use `sections`.

- [ ] **Step 1: Write `harness.py` and `conftest.py`**

Implement exactly the Interfaces block above.

- [ ] **Step 2: Write the fresh-boot tests**

`tests/e2e/test_e2e_boot_sqlite.py` — imports: `import harness`, `import pytest` (fixture comes from conftest). All three tests take the session-scoped `booted_addon` (one boot, three assertions):

```python
def test_fresh_boot_serves_blog_and_admin(booted_addon):
    # Given a fresh volume and default options
    # When the container finishes first boot
    # Then the blog and the admin both answer 200
    assert booted_addon.get(harness.GHOST_PORT, "/").status == 200
    assert booted_addon.get(harness.GHOST_PORT, "/ghost/").status == 200

def test_fresh_boot_creates_sqlite_database_and_seeds_content(booted_addon):
    # Given a fresh volume
    # When the container finishes first boot
    # Then the built-in database file exists, the content tree is seeded
    # from the image, and no legacy app layout is present
    assert (booted_addon.blog_dir / "content" / "data" / "ghost.db").is_file()
    assert (booted_addon.blog_dir / "content" / "settings").is_dir()
    assert (booted_addon.blog_dir / "config.production.json").is_file()
    assert not (booted_addon.blog_dir / "versions").exists()

def test_console_carries_app_log_without_errors(booted_addon):
    # Given a fresh boot with the default log_console option
    # When the boot-time console snapshot is parsed (not the live log:
    # tests in other modules may have added request logs by now)
    # Then it carries bunyan INFO and no bunyan ERROR levels
    # (this is also the positive control for console_levels parsing)
    levels = harness.console_levels(booted_addon.boot_log)
    assert 30 in levels
    assert 50 not in levels
```

- [ ] **Step 3: Verify collection is clean and the gate skips**

Run: `python -m pytest tests --collect-only -q` — Expected: zero collection errors (this catches any import-mode basename collision here, not at the end).
Run: `python -m pytest tests/e2e -v` (no `GHOST_E2E`) — Expected: all e2e tests SKIPPED, exit 0.

- [ ] **Step 4: Run the e2e suite for real**

Run: `GHOST_E2E=1 python -m pytest tests/e2e -v`
Expected: first run builds the image (several minutes), then all tests PASS. Fixture bugs get fixed in harness/conftest — the tests are the spec.

- [ ] **Step 5: Verify the whole suite together**

Run: `python -m pytest tests -v`
Expected: all existing hermetic tests pass, e2e tests SKIPPED.

- [ ] **Step 6: Commit**

Message: `test(e2e): add Docker e2e harness and fresh SQLite boot scenarios`

---

### Task 2: Restart and option changes through the container environment

**Files:**
- Create: `tests/e2e/test_e2e_options.py`

**Interfaces:**
- Consumes: Task 1's `start_addon`, `harness.default_options`, `harness.console_levels`, `AddonContainer` (`restart`, `set_options`, `get`, `logs`, `blog_dir`).
- Produces: nothing new for later tasks.

- [ ] **Step 1: Write the tests**

Imports: `import harness`, `import pytest`.

```python
def test_restart_boots_fast_without_errors(start_addon):
    # Given a booted container
    # When it restarts (no migration on this path)
    # Then it serves 200 within the default restart deadline
    # (the no-ERROR assertion covers the container's whole lifetime,
    # first boot included — a stronger claim than restart-only)
    addon = start_addon()
    addon.restart()
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert 50 not in harness.console_levels(addon.logs())

def test_url_option_applies_and_clears_on_restart(start_addon):
    # Given a booted container
    # When the url option is set and the container restarts
    # Then the blog references the configured origin
    # And when the option is cleared and it restarts again
    # Then the origin reference is gone (no stale 'url' variable)
    addon = start_addon()
    addon.set_options(harness.default_options() | {"url": "http://blog.test:2368/"})
    addon.restart()
    assert b"blog.test" in addon.get(harness.GHOST_PORT, "/").body
    addon.set_options(harness.default_options() | {"url": ""})
    addon.restart()
    assert b"blog.test" not in addon.get(harness.GHOST_PORT, "/").body

def test_log_console_off_keeps_files_but_not_console(start_addon):
    # Given a container booted with log_console false
    # When the console and the volume are read
    # Then the console carries no bunyan INFO lines, but the main log file
    # exists AND carries INFO lines (silence from a broken logger must not
    # pass). Ghost writes ghost.log plus ghost.error.log / ghost.http.log
    # siblings; the error log has no INFO by design, so exclude it.
    addon = start_addon(options=harness.default_options() | {"log_console": False})
    assert 30 not in harness.console_levels(addon.logs())
    # names are listed from the host (dirs are traversable), contents read
    # through the container (files are container-owned, host read may be denied)
    names = [p.name for p in (addon.blog_dir / "content" / "logs").glob("*.log")
             if not p.name.endswith(".error.log")]
    assert names
    assert any(30 in harness.console_levels(
        addon.read_file(f"/config/ghost/content/logs/{n}").decode()) for n in names)

def test_empty_options_json_boots_on_defaults(start_addon):
    # Given options.json is an empty object (bashio reports every option as "null")
    # When the container boots
    # Then it runs on SQLite with console logging
    addon = start_addon(options={})
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert (addon.blog_dir / "content" / "data" / "ghost.db").is_file()
    assert 30 in harness.console_levels(addon.logs())
```

- [ ] **Step 2: Run to verify they pass**

Run: `GHOST_E2E=1 python -m pytest tests/e2e/test_e2e_options.py -v`
Expected: PASS (image cached from Task 1).

- [ ] **Step 3: Commit**

Message: `test(e2e): cover restart, url and log_console options through the container environment`

---

### Task 3: MySQL migration, revert, and loud failure

**Files:**
- Create: `tests/e2e/test_e2e_mysql.py`
- Modify: `tests/e2e/conftest.py` (add the `mysql` fixture)

**Interfaces:**
- Consumes: Task 1's `start_addon` (incl. `wait=False`), `e2e_network`, `AddonContainer.exec/exit_code/wait_stopped`, `harness.default_options`.
- Produces: `mysql` fixture (used only by this task) — session-scoped container `ha-ghost-e2e-mysql-<pid>` on `e2e_network`, image `mysql:8.4` pulled explicitly first (`timeout=300`, retried once — anonymous Docker Hub pulls can hit rate limits, and an implicit pull inside `docker run` would fall under the routine 60 s cap), env `MYSQL_ROOT_PASSWORD=e2e-root`; depends on `docker`; ready only when **TCP** ping succeeds — `docker exec <name> mysqladmin ping -h127.0.0.1 -uroot -pe2e-root` exits 0 (poll, 120 s deadline; a socket ping would also answer from the image's temporary `--skip-networking` init server before the real restart). Exposes:
  - `mysql.host` — the container name `"ha-ghost-e2e-mysql-<pid>"`
  - `mysql.create_database(name: str)` — `CREATE DATABASE <name>`
  - `mysql.count_tables(schema: str) -> int`, `mysql.count_named_tables(schema: str, names: list[str]) -> int` (schema-scoped like `count_tables` — an unscoped count could be satisfied by another test's schema) — both via `docker exec <name> mysql -h127.0.0.1 -uroot -pe2e-root -N -e "<SELECT ...>"`
  - `mysql.logs() -> str` — so the failure hook and debugging can read the server log
  Each test uses **its own schema** (`create_database` with a per-test name) so a killed run's half-migrated schema (Ghost's `migrations_lock` row) can never poison another test.
- Also in the test file: `mysql_options(mysql, db_name)` helper returning `harness.default_options() | {"db_type": "mysql", "db_host": mysql.host, "db_user": "root", "db_password": "e2e-root", "db_name": db_name}`.

- [ ] **Step 1: Add the `mysql` fixture to `conftest.py`**

Per the Interfaces block (pid-suffixed name so a killed run's leftover never collides; teardown `docker rm -f`).

- [ ] **Step 2: Write the tests**

Imports: `import harness`, `import pytest`.

```python
def test_mysql_boot_migrates_and_skips_sqlite(start_addon, mysql):
    # Given a fresh volume and a fresh mysql schema
    # When the container finishes first boot
    # Then the blog serves 200, Ghost's tables exist in mysql,
    # and no SQLite file was created in the volume
    mysql.create_database("e2e_boot")
    addon = start_addon(options=mysql_options(mysql, "e2e_boot"))
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert mysql.count_tables("e2e_boot") >= 50  # sanity bound that migrations ran
    # (ADR records 102 tables on Ghost 6, but the named-table check does the real work)
    assert mysql.count_named_tables("e2e_boot", ["posts", "users", "settings", "migrations"]) == 4
    assert not (addon.blog_dir / "content" / "data" / "ghost.db").exists()

def test_reverting_to_sqlite_clears_stale_database_vars(start_addon, mysql):
    # Given a container that booted on its own fresh mysql schema
    # When the options revert to sqlite and the container restarts
    # Then the blog serves 200 on a fresh SQLite file (fresh migrations:
    # allow the 120 s deadline)
    # And the published environment holds no mysql connection variables
    mysql.create_database("e2e_revert")
    addon = start_addon(options=mysql_options(mysql, "e2e_revert"))
    addon.set_options(harness.default_options())
    addon.restart(deadline_s=120)
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert (addon.blog_dir / "content" / "data" / "ghost.db").is_file()
    env_listing = addon.exec(["ls", "/run/s6/container_environment"]).stdout.split()
    assert "database__client" in env_listing
    assert addon.exec(
        ["cat", "/run/s6/container_environment/database__client"]).stdout.strip() == "sqlite3"
    for leftover in ("host", "port", "user", "password", "database"):
        assert f"database__connection__{leftover}" not in env_listing

# parametrized over case ids only: parametrize arguments are evaluated at
# import time, so calling default_options() in the decorator would read
# ghost/config.yaml during plain `pytest tests` collection — a collection
# error would break the invisible-without-the-gate constraint
@pytest.mark.parametrize("case", ["missing-keys", "empty-strings"])
def test_incomplete_mysql_options_fail_loudly(start_addon, case):
    # Given db_type mysql without the required host/user/name
    # (absent entirely — bashio reports the literal "null" — or empty strings)
    # When the container boots
    # Then it exits non-zero and names the missing options
    options = {"db_type": "mysql"} if case == "missing-keys" \
        else harness.default_options() | {"db_type": "mysql"}
    addon = start_addon(options=options, wait=False)
    assert addon.wait_stopped(60)
    assert addon.exit_code() != 0
    assert "must all be set" in addon.logs()
    assert "db_host" in addon.logs()
```

- [ ] **Step 3: Run to verify they pass**

Run: `GHOST_E2E=1 python -m pytest tests/e2e/test_e2e_mysql.py -v`
Expected: PASS (mysql first-boot init is inside the fixture's 120 s readiness poll).

- [ ] **Step 4: Commit**

Message: `test(e2e): cover mysql migration, sqlite revert and loud option failure`

---

### Task 4: Legacy volume migration

**Files:**
- Create: `tests/e2e/test_e2e_legacy_volume.py`

**Interfaces:**
- Consumes: Task 1's `start_addon(volume=...)`, `harness.AddonContainer` (`graceful_stop`, `wait_ready`), `harness.reclaim`, `harness.remove_tree`, `ghost_image`, `e2e_network`.
- Produces: nothing new.

- [ ] **Step 1: Write the fixture and the test**

The `legacy_volume` fixture (module-scoped) builds the seed from a **real first boot**, then overlays the legacy layout and user-data sentinels, so the test proves preservation, not just cleanup. After the first boot the volume tree is owned by the container's user, so the host must `reclaim` it before writing. Imports: `import harness`, `import json`, `import sqlite3`, `import tempfile`, `import os`, `import pytest`, `from pathlib import Path`.

```python
@pytest.fixture(scope="module")
def legacy_volume(request, ghost_image, e2e_network):
    # Given a container that completed a real first boot on a fresh volume
    # (launched through harness.launch so a failed boot still has a finalizer;
    # launch does not remove a caller-supplied volume — the fixture owns it)
    volume = Path(tempfile.mkdtemp())
    request.addfinalizer(lambda: harness.remove_tree(volume))
    first = harness.launch(ghost_image, e2e_network, harness.default_options(),
                           addfinalizer=request.addfinalizer, volume=volume)
    first.graceful_stop()  # a real add-on stop: Ghost closes the SQLite journal
    # When the volume is reclaimed to the host user and overlaid with the
    # legacy layout plus user-data sentinels
    blog = volume / "ghost"
    owner = (blog.stat().st_uid, blog.stat().st_gid)  # the container's ghost user
    harness.reclaim(volume)
    (blog / "versions" / "5.0.0").mkdir(parents=True)
    (blog / ".ghost-cli").write_text('{"dir": "/config/ghost"}')
    config_path = blog / "config.production.json"
    config = json.loads(config_path.read_text())
    config["database"] = {"client": "sqlite3",
                          "connection": {"filename": "/config/ghost/content/data/ghost.db"}}
    config_path.write_text(json.dumps(config))
    (blog / "content" / "images" / "e2e-sentinel.txt").write_text("user upload\n")
    db = sqlite3.connect(blog / "content" / "data" / "ghost.db")
    db.execute("CREATE TABLE e2e_sentinel(x)")
    db.execute("INSERT INTO e2e_sentinel VALUES (42)")
    db.commit()
    db.close()
    # restore container ownership: a real legacy volume is container-owned,
    # and the migration boot must face that (reclaim would be a no-op here —
    # it chowns to the host uid, which is what we are leaving)
    harness.chown(volume, *owner)
    yield volume
```

```python
def test_legacy_volume_is_migrated_in_place(start_addon, legacy_volume):
    # Given a volume carrying an earlier add-on version's in-volume app tree,
    # .ghost-cli marker and a config with the add-on-generated database
    # section, plus user data (an uploaded file and a database row)
    # When the container boots on it
    # Then the legacy app files are gone, the database section is dropped,
    # the user's file and database row survive untouched, and the blog serves 200
    # (all container-owned content read through the container: read_file)
    addon = start_addon(volume=legacy_volume)
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert not (addon.blog_dir / "versions").exists()
    assert not (addon.blog_dir / ".ghost-cli").exists()
    config = json.loads(addon.read_file("/config/ghost/config.production.json"))
    assert "database" not in config
    assert addon.read_file("/config/ghost/content/images/e2e-sentinel.txt") == b"user upload\n"
    # the db is copied out and opened locally: host-side sqlite3 on the live
    # file would need host read permission and WAL sidecars
    fd, tmp = tempfile.mkstemp()
    os.close(fd)
    Path(tmp).write_bytes(addon.read_file("/config/ghost/content/data/ghost.db"))
    db = sqlite3.connect(tmp)
    assert db.execute("SELECT x FROM e2e_sentinel").fetchone()[0] == 42
    db.close()
    os.unlink(tmp)
```

Notes: `start_addon(volume=...)` never removes a caller-supplied volume (Task 1 rule); the module fixture owns cleanup via its own finalizer. The seed shape matches the ADR's description of the old layout (`versions/` tree + `.ghost-cli` marker — exactly what `99-ghost` keys on; the `current` symlink is recreated on every boot, so it needs no seeding). The test file also imports `os`.

- [ ] **Step 2: Run to verify it passes**

Run: `GHOST_E2E=1 python -m pytest tests/e2e/test_e2e_legacy_volume.py -v`
Expected: PASS.

- [ ] **Step 3: Commit**

Message: `test(e2e): cover in-place migration of legacy in-volume app layout`

---

### Task 5: Ingress proxy against the real Ghost

**Files:**
- Create: `tests/e2e/test_e2e_ingress.py`

**Interfaces:**
- Consumes: Task 1's `booted_addon` (session-scoped, shared with Task 1), `harness.INGRESS_PORT`, `harness.INGRESS_PATH`.
- Produces: nothing new.

- [ ] **Step 1: Write the tests**

Imports: `import gzip`, `import re`, `import harness`, `import pytest`.

```python
def test_ingress_request_is_rewritten(booted_addon):
    # Given a booted container
    # When the blog front page is fetched through the ingress port
    # with a valid X-Ingress-Path header
    # Then root-relative asset references carry the ingress prefix
    # and Content-Length matches the rewritten body (a stale length
    # truncates or hangs the page in browsers)
    resp = booted_addon.get(harness.INGRESS_PORT, "/",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert harness.INGRESS_PATH.encode() in resp.body
    if "content-length" in resp.headers:
        assert int(resp.headers["content-length"]) == len(resp.body)

def test_ingress_rewrite_survives_gzip(booted_addon):
    # Given the same front page requested with Accept-Encoding: gzip
    # (browsers send it; urllib does not)
    # When the (possibly gzipped) body is decompressed
    # Then the ingress prefix is present and Content-Length matches
    resp = booted_addon.get(harness.INGRESS_PORT, "/",
                            {"X-Ingress-Path": harness.INGRESS_PATH,
                             "Accept-Encoding": "gzip"})
    body = gzip.decompress(resp.body) if resp.body[:2] == b"\x1f\x8b" else resp.body
    assert harness.INGRESS_PATH.encode() in body
    if "content-length" in resp.headers:
        assert int(resp.headers["content-length"]) == len(resp.body)

def test_redirect_location_carries_ingress_prefix(booted_addon):
    # Given a booted container (the no-redirect opener keeps the 3xx visible)
    # When /ghost is fetched through the ingress port with a valid header
    # Then the redirect Location carries the ingress prefix
    resp = booted_addon.get(harness.INGRESS_PORT, "/ghost",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert resp.status in (301, 302, 307, 308)
    assert harness.INGRESS_PATH in resp.headers["location"]

def test_admin_document_served_through_ingress(booted_addon):
    # Given a booted container
    # When /ghost/ is fetched through the ingress port with a valid header
    # Then it answers 200 and carries the injected admin theme marker
    # (ADMIN_SCRIPT_MARKER in ghost-ingress-proxy, verified in source)
    resp = booted_addon.get(harness.INGRESS_PORT, "/ghost/",
                            {"X-Ingress-Path": harness.INGRESS_PATH})
    assert resp.status == 200
    assert b"data-ha-admin-theme" in resp.body

def test_direct_traffic_is_byte_identical(booted_addon):
    # Given a booted container
    # When the front page is fetched twice directly and once on the ingress
    # port without the header
    # Then all three bodies are byte-identical (the direct-vs-direct pair is
    # the control proving Ghost itself is stable)
    first = booted_addon.get(harness.GHOST_PORT, "/").body
    second = booted_addon.get(harness.GHOST_PORT, "/").body
    via_proxy = booted_addon.get(harness.INGRESS_PORT, "/").body
    assert first == second == via_proxy

@pytest.mark.parametrize("target", ["asset", "json"])
def test_non_html_passes_through_unchanged(booted_addon, target):
    # Given a booted container, an asset path extracted from the front page,
    # and a JSON endpoint (both must answer 200 and pass through untouched:
    # status, content-type and body all compared)
    # When each is fetched on the ingress port with a valid header
    # Then the bytes equal the direct response
    if target == "asset":
        page = booted_addon.get(harness.GHOST_PORT, "/").body.decode()
        match = re.search(r'''(?:src|href)=["'](/assets/[^"']+|/content/[^"']+)["']''', page)
        assert match, f"no asset reference found in front page: {page[:500]}"
        path = match.group(1)
    else:
        path = "/ghost/api/admin/site/"
    direct = booted_addon.get(harness.GHOST_PORT, path)
    via_proxy = booted_addon.get(harness.INGRESS_PORT, path,
                                 {"X-Ingress-Path": harness.INGRESS_PATH})
    # two identical 404s would pass vacuously: the endpoint must actually
    # answer 200 (if /ghost/api/admin/site/ is not public in Ghost 6, that
    # is a finding — pick a verified public JSON endpoint and note it here)
    assert direct.status == 200
    assert (via_proxy.status, via_proxy.headers.get("content-type"), via_proxy.body) \
        == (direct.status, direct.headers.get("content-type"), direct.body)

@pytest.mark.parametrize("spoofed", [
    "/evil",
    "/api/hassio_ingress/",
    "/api/hassio_ingress/e2e/../x",
    '/api/hassio_ingress/ev"il',
    "/api/hassio_ingress/evil<script>",
    "/api/hassio_ingress/ev il",   # inner whitespace survives Node's header trim
    harness.INGRESS_PATH + "/",
], ids=["foreign", "empty-token", "traversal", "quote", "markup", "inner-space", "extra-slash"])
def test_spoofed_ingress_header_is_not_rewritten(booted_addon, spoofed):
    # Given a booted container
    # When the front page is fetched with a near-valid but invalid header
    # Then the body is byte-identical to direct access
    # (outer whitespace is NOT a valid spoof: Node's HTTP parser trims
    # header values, so a trailing space arrives as the valid path)
    direct = booted_addon.get(harness.GHOST_PORT, "/").body
    spoofed_body = booted_addon.get(harness.INGRESS_PORT, "/", {"X-Ingress-Path": spoofed}).body
    assert spoofed_body == direct
```

- [ ] **Step 2: Run to verify they pass**

Run: `GHOST_E2E=1 python -m pytest tests/e2e/test_e2e_ingress.py -v`
Expected: PASS. If `test_redirect_location_carries_ingress_prefix` fails, that is a real proxy finding (Location rewriting is claimed in the proxy header comment and `rewriteLocation`), not a test bug — investigate before touching the assertion.

- [ ] **Step 3: Commit**

Message: `test(e2e): cover ingress rewriting and passthrough against the real Ghost`

---

### Task 6: CI job, config pin, ADR and README

**Files:**
- Modify: `.github/workflows/cicd.yaml`
- Modify: `tests/test_ci_config.py`
- Modify: `docs/adr/0001-ghost-addon-architecture.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: the finished `tests/e2e/` suite.
- Produces: nothing consumed by other tasks.

**Verified facts this task relies on:** the external `ha-addon-cicd.yaml` passes `publish: ${{ github.event_name == 'push' || inputs.force_build }}` to the builder, so a `pull_request` event builds but never publishes images — adding `main` to the PR trigger is safe without job guards. `auto-lock` committing lock updates to bump PRs is its intended purpose. `actions/setup-python` `v6.3.0` (latest v6.x) = `ece7cb06caefa5fff74198d8649806c4678c61a1` — a lightweight tag resolving to a commit (verified via `gh api repos/actions/setup-python/commits/v6.3.0`; `uses:` rejects annotated-tag object SHAs, so this check was required). The patch tag is pinned rather than the floating `v6` so the SHA and the `# v6.3.0` comment cannot drift apart. The checkout SHA must be copied verbatim from `cicd.yaml` (`3d3c42e5aac5ba805825da76410c181273ba90b1`).

- [ ] **Step 1: Write the failing CI-config tests**

Add to `tests/test_ci_config.py`:

```python
def test_cicd_runs_e2e_suite():
    # Given the workflow defines the e2e job
    # When its steps are checked
    # Then it runs the gated e2e suite with GHOST_E2E enabled, with
    # least-privilege permissions and a generous timeout
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    e2e = workflow["jobs"]["e2e"]
    assert e2e["runs-on"] == "ubuntu-latest"
    assert e2e["permissions"] == {"contents": "read"}
    script = "\n".join(step.get("run", "") for step in e2e["steps"])
    assert "GHOST_E2E=1" in script
    assert "pytest tests/e2e" in script

def test_cicd_triggers_on_pull_requests_to_main():
    # Given dependency-bump PRs target the default branch
    # When the pull_request triggers are checked
    # Then main is included, so bumps get e2e before merge, not after
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True, {}))
    assert "main" in triggers.get("pull_request", {}).get("branches", [])
```

- [ ] **Step 2: Run them to verify they fail**

Run: `python -m pytest tests/test_ci_config.py -k "e2e or pull_requests_to_main" -v`
Expected: FAIL (`KeyError: 'e2e'`; missing `main` in PR branches).

- [ ] **Step 3: Edit `cicd.yaml`**

Add `main` to the `pull_request.branches` list (currently only `develop` — bump PRs get no CI until merged; publishing stays push-only via the external workflow's `publish` gate, verified above). Add a top-level `e2e` job (sibling of `auto-lock`/`run-builder`, no `needs` — it verifies, it does not gate the builder): `runs-on: ubuntu-latest`, `timeout-minutes: 45`, `permissions: {contents: read}`, `concurrency: {group: "e2e-${{ github.ref }}", cancel-in-progress: true}` (a re-pushed ref cancels its superseded ~15-minute run), steps: checkout (copy the exact pin verbatim from the file), `actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0` with Python 3.13, `pip install pytest -r tests/requirements.txt`, `GHOST_E2E=1 python -m pytest tests/e2e -v`.

- [ ] **Step 4: Run the full hermetic suite**

Run: `python -m pytest tests -v`
Expected: all pass (new CI-config tests green; e2e tests skipped).

- [ ] **Step 5: Append the ADR record and README section**

ADR (`docs/adr/0001-ghost-addon-architecture.md`, append to the existing record — do not create a new ADR): one dated paragraph stating the manual Docker e2e is now scripted in `tests/e2e/` (list the scenarios), gated by `GHOST_E2E=1`, run by the `e2e` CI job on PRs and pushes; record that the job deliberately does not gate `run-builder` via `needs` (publishing is not blocked on the suite's runtime) and that the intended gate is making `e2e` a **required status check** on `main` in branch protection — a repository-settings change to be applied manually (`gh api repos/<owner>/<repo>/branches/main/protection`), noted here as a follow-up, not done by this plan; state that SMTP mail delivery and full browser sessions remain hermetic-test-covered only. README: a "Running the e2e tests" section — `GHOST_E2E=1 python -m pytest tests/e2e -v`, requires a running Docker daemon, first run builds the image.

- [ ] **Step 6: Commit**

Message: `ci: run the Docker e2e suite on every pipeline change`

---

## Verification (after Task 6)

1. `python -m pytest tests --collect-only -q` — zero collection errors.
2. `python -m pytest tests -v` — hermetic suite green, e2e skipped.
3. `docker rmi ha-ghost-e2e:local` then `GHOST_E2E=1 python -m pytest tests/e2e -v` — full e2e green from a cold cache.
4. No leaked docker state: `docker ps -a --filter name=ha-ghost-e2e` and `docker network ls --filter name=ha-ghost-e2e` return nothing after the run.
5. Manual follow-up (outside this plan): mark the `e2e` check required on `main` in branch protection.
