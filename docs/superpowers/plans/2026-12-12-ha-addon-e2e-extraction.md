# ha-addon-e2e Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extract the generic bashio-level Docker e2e harness from ha-ghost into a versioned Python package (`ha-addon-e2e`) plus a reusable CI workflow in the `crazyrokr/gha-workflows` repository, and switch ha-ghost to consume both.

**Architecture:** The generic harness core (container lifecycle, fake-supervisor companion, launch/finalizer discipline, teardown helpers, pytest gate + failure hook, mysql server fixture) moves to `gha-workflows/ha-addon-e2e/` as a stdlib-only Python package consumed via a git-tag-pip dependency. ha-ghost keeps everything Ghost-specific (ports, log-format parsers, option defaults, scenario tests) in a thin adapter. A reusable workflow `ha-addon-e2e.yaml` runs the gated suite for any add-on repo that has a `tests/e2e/` directory.

**Tech Stack:** Python 3.13 (stdlib only in the package), pytest, Docker CLI via subprocess, GitHub Actions reusable workflows.

**Spec:** No separate spec document — the design record is the ADR (`docs/adr/0001-ghost-addon-architecture.md`, e2e record) and the predecessor plan (`docs/superpowers/plans/2026-12-11-docker-e2e-tests.md`). Executors must read both; this plan is the design authority.

## Global Constraints

- All code, comments and identifiers: Latin characters, English only (CLAUDE.md).
- Tests follow Given-When-Then; every new behavior gets a test watched failing first (TDD).
- The package `ha_addon_e2e` must depend on the Python standard library only (no PyYAML — option-file reading stays consumer-side).
- The add-on runtime (`ghost/`) is never touched by this work; only test and CI files change.
- gha-workflows conventions: default branch `master`; its own workflows use floating action tags (`actions/checkout@v6`, `actions/setup-python@v6`) — follow that repo's style there.
- ha-ghost conventions: third-party actions pinned to full commit SHAs; commits via `git commit -F /tmp/<timestamp>-commit-msg.txt` ending with the Co-Authored-By line.
- Local test runs in ha-ghost use `uv run --with pytest -r tests/requirements.txt python -m pytest ...` (the user-level pytest binary is broken); in gha-workflows use `python -m pytest` after `pip install -e ha-addon-e2e`.
- Gate env var becomes `HA_ADDON_E2E` everywhere (replacing `GHOST_E2E`), owned by the package plugin.
- Prerequisite before Task 5: the gha-workflows PR (Tasks 1–4) is merged to `master` and tagged `ha-addon-e2e-v0.1.0`; the ha-ghost PR #22 (e2e suite) is merged so this work builds on `develop` containing `tests/e2e/`.

## File Structure

**gha-workflows repo (`/home/mk/github/gha-workflows`, branch `feature/ha-addon-e2e`):**
- Create: `ha-addon-e2e/pyproject.toml` — package metadata, version `0.1.0`.
- Create: `ha-addon-e2e/ha_addon_e2e/__init__.py` — re-exports the public API.
- Create: `ha-addon-e2e/ha_addon_e2e/fsutil.py` — `chown`, `reclaim`, `remove_tree`.
- Create: `ha-addon-e2e/ha_addon_e2e/supervisor.py` — `FAKE_SUPERVISOR_JS`.
- Create: `ha-addon-e2e/ha_addon_e2e/container.py` — `Response`, `LAUNCHED`, `AddonContainer`.
- Create: `ha-addon-e2e/ha_addon_e2e/launch.py` — `launch()`.
- Create: `ha-addon-e2e/ha_addon_e2e/plugin.py` — pytest plugin: `docker`, `e2e_network` fixtures, `HA_ADDON_E2E` gate, failure-log hook.
- Create: `ha-addon-e2e/ha_addon_e2e/mysql.py` — `MysqlServer` + session `mysql` fixture.
- Create: `ha-addon-e2e/tests/test_container.py`, `test_plugin.py`, `test_mysql.py` — hermetic tests (fake docker CLI, no daemon).
- Create: `.github/workflows/ha-addon-e2e.yaml` — reusable workflow consumers call.
- Create: `.github/workflows/ha-addon-e2e-tests.yaml` — runs the package's hermetic tests on push/PR to `master`.
- Modify: `README.md` — document the package and the reusable workflow.

**ha-ghost repo (branch `feature/ha-addon-e2e-consume` from `develop`):**
- Modify: `tests/requirements.txt` — add the git-pinned package dependency.
- Modify: `tests/e2e/harness.py` — shrink to the Ghost adapter (ports, log parsers, `default_options`, `build_image`, `launch` wrapper).
- Modify: `tests/e2e/conftest.py` — `pytest_plugins` for the package modules; keep `ghost_image`, `start_addon`, `booted_addon`.
- Modify: `tests/e2e/test_e2e_boot_sqlite.py`, `test_e2e_options.py`, `test_e2e_mysql.py`, `test_e2e_legacy_volume.py`, `test_e2e_ingress.py` — `addon.blog_dir` → `addon.volume / "ghost"`, env-var rename in comments.
- Delete: `tests/test_e2e_harness.py` — its tests move to the package.
- Modify: `.github/workflows/cicd.yaml` — `e2e` job becomes a `uses:` call of the reusable workflow.
- Modify: `tests/test_ci_config.py` — e2e job shape test rewritten for the `uses:` form.
- Modify: `README.md`, `docs/adr/0001-ghost-addon-architecture.md` — record the extraction.

## Review Focus

Failure modes this extraction can introduce that no single task's happy-path test catches — each gets a test in the task named:

1. **Gate mis-scope across repos**: the package gate must skip only items whose path contains a directory named `e2e`, and only when `HA_ADDON_E2E` is unset — a gate that skips everything (or nothing) silently disables or forces e2e in every consumer's hermetic run (Task 2).
2. **Lost teardown contract**: the constructor-removes-companion and finalizer-before-construction guarantees (fixed in ha-ghost `ff1810f` after a CI leak) must survive the move as package tests — a dropped test silently reintroduces the container/network leak (Task 1).
3. **uid-1000 mount-point trap**: every host directory the package creates for a container mount must be mode 0o755 (99-ghost chowns the `/config` mount point to uid 1000; CI runners run as uid 1001) — a regression locks the host out of its own volumes on any consumer whose uid ≠ 1000 (Task 1).
4. **Port publishing regression**: `launch(ports=...)` must publish every requested port loopback-only (`127.0.0.1::`); dropping a port breaks consumer ingress tests, publishing on 0.0.0.0 exposes a test container on the LAN (Task 1).
5. **Daemon-missing contract survives the move**: with the gate on and no daemon, the run must fail loudly, never skip — pinned by Task 2's `docker`-fixture tests; a consumer without a `tests/e2e/` directory must no-op — pinned by Task 4's detect step gating every run step on `has_e2e` (mirrors the proven `ha-addon-test.yaml` pattern; actionlint + review check the shape).

---

### Task 1: Package skeleton + core container/launch

**Files:**
- Create: `ha-addon-e2e/pyproject.toml`, `ha-addon-e2e/ha_addon_e2e/__init__.py`, `fsutil.py`, `supervisor.py`, `container.py`, `launch.py` (under `/home/mk/github/gha-workflows/`)
- Test: `ha-addon-e2e/tests/test_container.py`

**Interfaces:**
- Consumes: the proven code in ha-ghost `tests/e2e/harness.py` (lines 1–172 constants/parsers stay; 114–347 move with changes).
- Produces (imported by Tasks 2–4 and by ha-ghost Task 5):
  - `ha_addon_e2e.fsutil.chown(path, uid, gid) -> bool`, `reclaim(path) -> bool`, `remove_tree(path) -> None` — same semantics as ha-ghost's (docker-run chown with 120 s timeout, warning on failure).
  - `ha_addon_e2e.supervisor.FAKE_SUPERVISOR_JS: str` — verbatim from ha-ghost harness.py.
  - `ha_addon_e2e.container.Response = namedtuple("Response", ["status", "headers", "body"])`; `LAUNCHED: list`.
  - `ha_addon_e2e.container.AddonContainer(image: str, network: str, data_dir, volume, options: dict, ports: Sequence[int])` — same behavior as ha-ghost's `AddonContainer` plus: publishes each port loopback-only; container names `ha-addon-e2e-<hex>` / companion `ha-addon-e2e-sup-<hex>`; exposes `.volume` (Path) and `.data_dir`; **no** `blog_dir`; companion `--add-host supervisor:<ip>`, `--tmpfs /tmp`, constructor removes the companion and re-raises on any failure after companion start (the `ff1810f` guarantee). Methods unchanged: `port`, `get` (no-redirect opener, ProxyHandler({}), HTTPError→Response), `logs`, `exec`, `read_file`, `set_options`, `state_running`, `exit_code`, `wait_ready(deadline_s=120)`, `wait_stopped(deadline_s=60)`, `restart(deadline_s=60)`, `graceful_stop`, `stop`.
  - `ha_addon_e2e.launch.launch(image, network, options, addfinalizer, ports, data_dir=None, volume=None, wait=True) -> AddonContainer` — same semantics as ha-ghost's (mkdtemp + chmod 0o755 for created dirs, finalizer registered **before** construction, `LAUNCHED.append` after), with `ports` required and forwarded.

- [ ] **Step 1: Create the package skeleton**

`pyproject.toml`: `[project]` name `ha-addon-e2e`, version `0.1.0`, `requires-python = ">=3.13"`, no dependencies; setuptools backend with `packages = ["ha_addon_e2e"]` under the `ha-addon-e2e/` directory. `__init__.py` re-exports `Response`, `LAUNCHED`, `AddonContainer`, `launch`, `chown`, `reclaim`, `remove_tree`.

- [ ] **Step 2: Write the failing container/launch tests**

Port the two failure-path tests from ha-ghost `tests/test_e2e_harness.py` verbatim (imports become `from ha_addon_e2e import ...`; `AddonContainer(...)` calls gain `ports=(2368, 2369)`; `harness.launch(...)` → `launch(..., ports=(2368, 2369))`). Add:

```python
def test_launch_publishes_requested_ports_loopback(monkeypatch, tmp_path):
    # Given a fake docker CLI recording the run command
    # When launch() starts a container with ports=(2368, 2369)
    # Then each port is published on 127.0.0.1 only
    ...
    assert "-p" in addon_run and all(
        arg.startswith("127.0.0.1::") for arg in port_args(addon_run))
    assert {arg.split("::")[1] for arg in port_args(addon_run)} == {"2368", "2369"}

def test_created_dirs_are_world_traversable(monkeypatch, tmp_path):
    # Given launch() creates its own data and volume dirs
    # When the container is constructed
    # Then both dirs have mode 0o755 (survives the container's chown of
    # /config to uid 1000 on hosts whose uid differs, e.g. CI runner 1001)
    ...
    assert created_dir.stat().st_mode & 0o777 == 0o755
```

- [ ] **Step 3: Run to verify they fail**

Run: `cd /home/mk/github/gha-workflows && pip install -e ha-addon-e2e && python -m pytest ha-addon-e2e/tests -v`
Expected: FAIL (module not found / missing names).

- [ ] **Step 4: Move the code**

Copy `fsutil`/supervisor/container/launch code from ha-ghost `tests/e2e/harness.py` into the four modules with the interface changes above (ports parameter, `.volume`, renamed container prefixes, no `blog_dir`). Keep every timeout, the no-redirect opener, the tmpfs comment, and the constructor try/except verbatim.

- [ ] **Step 5: Run to verify they pass**

Run: `python -m pytest ha-addon-e2e/tests -v`
Expected: PASS (4 tests).

- [ ] **Step 6: Commit**

`feat(ha-addon-e2e): container lifecycle and launch with port publishing`

---

### Task 2: pytest plugin — fixtures, gate, failure hook

**Files:**
- Create: `ha-addon-e2e/ha_addon_e2e/plugin.py`
- Test: `ha-addon-e2e/tests/test_plugin.py`

**Interfaces:**
- Consumes: Task 1's `LAUNCHED`, `AddonContainer`.
- Produces (consumed by Task 4's workflow and ha-ghost Task 5):
  - `ha_addon_e2e.plugin` — pytest plugin module usable via `pytest_plugins = ("ha_addon_e2e.plugin",)`.
  - fixtures: `docker` (session; `pytest.fail` when `HA_ADDON_E2E=1` and daemon missing, `pytest.skip` otherwise), `e2e_network` (session; `ha-addon-e2e-<pid>`, created/removed via docker CLI with timeouts).
  - `pytest_collection_modifyitems`: when `HA_ADDON_E2E != "1"`, skip every item whose `item.path.parts` contains `"e2e"`; items elsewhere are never touched.
  - `pytest_runtest_makereport` hookwrapper: on setup/call failure, append `logs()[-20000:]` of every `LAUNCHED` container to `report.sections`, swallowing exceptions.

- [ ] **Step 1: Write the failing plugin tests**

Use stub items (no daemon): a tiny class with `.path` (a `PurePath`) and `add_marker` recording marks, plus a stub config.

```python
def test_gate_skips_only_e2e_items_without_env(monkeypatch):
    # Given items under .../tests/e2e/ and .../tests/ (hermetic)
    # When the gate runs with HA_ADDON_E2E unset
    # Then only the e2e item carries the skip mark
    ...

def test_gate_releases_e2e_items_with_env(monkeypatch):
    # Given the same items and HA_ADDON_E2E=1
    # When the gate runs
    # Then no item is marked
    ...

def test_docker_fixture_fails_loudly_with_gate_on(pytester, monkeypatch):
    # Given a mini test session requesting the docker fixture, gate on,
    # and PATH cleared so the docker CLI is absent
    # When the session runs
    # Then the test FAILS (never skips) — a gated run without a daemon
    # must not look green
    ...

def test_docker_fixture_skips_without_gate(pytester, monkeypatch):
    # Given the same session with the gate off
    # When it runs
    # Then the test is skipped
    ...
```

(The pytester tests enable the `pytester` plugin via `pytest_plugins = ["pytester"]` in the test file and point the mini-run's `PYTHONPATH` at the package.)

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest ha-addon-e2e/tests/test_plugin.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `plugin.py`**

Move the gate, `docker`/`e2e_network` fixtures and the makereport hook from ha-ghost `tests/e2e/conftest.py`, with two changes: the env var is `HA_ADDON_E2E`, and the gate's directory test is `"e2e" in item.path.parts` instead of `is_relative_to(E2E_DIR)`.

- [ ] **Step 4: Run to verify they pass**

Run: `python -m pytest ha-addon-e2e/tests -v`
Expected: PASS (8 tests).

- [ ] **Step 5: Commit**

`feat(ha-addon-e2e): pytest plugin with HA_ADDON_E2E gate and failure log dump`

---

### Task 3: mysql module

**Files:**
- Create: `ha-addon-e2e/ha_addon_e2e/mysql.py`
- Test: `ha-addon-e2e/tests/test_mysql.py`

**Interfaces:**
- Consumes: Task 2's `e2e_network` fixture.
- Produces:
  - `ha_addon_e2e.mysql.MysqlServer(name)` — `.host`, `.create_database(name)`, `.count_tables(schema) -> int`, `.count_named_tables(schema, names) -> int`, `.logs() -> str`; all via `docker exec <name> mysql -h127.0.0.1 -uroot -pe2e-root -N -e "<sql>"` with 60 s timeouts; SQL schema-scoped exactly as ha-ghost's (information_schema.tables WHERE table_schema = '<schema>' [AND table_name IN (...)]).
  - session fixture `mysql` (module `ha_addon_e2e.mysql`, usable via `pytest_plugins`): pull `mysql:8.4` (timeout 300, one retry), run `ha-ghost`-style container named `ha-addon-e2e-mysql-<pid>` on `e2e_network`, TCP `mysqladmin ping -h127.0.0.1` readiness (120 s deadline), `docker rm -f` teardown.

- [ ] **Step 1: Write the failing test**

```python
def test_count_named_tables_sql_is_schema_scoped(monkeypatch):
    # Given a fake docker exec recording the SQL
    # When count_named_tables("s", ["posts", "users"]) runs
    # Then the SQL filters on table_schema = 's' AND table_name IN ('posts', 'users')
    ...
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest ha-addon-e2e/tests/test_mysql.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Move `MysqlServer` and the `mysql` fixture** from ha-ghost `tests/e2e/conftest.py` unchanged except the container name prefix and the import of `e2e_network` being plugin-provided.

- [ ] **Step 4: Run to verify they pass**

Run: `python -m pytest ha-addon-e2e/tests -v`
Expected: PASS (9 tests).

- [ ] **Step 5: Commit**

`feat(ha-addon-e2e): mysql server fixture with schema-scoped query helpers`

---

### Task 4: Reusable workflow, package CI, README

**Files:**
- Create: `.github/workflows/ha-addon-e2e.yaml`, `.github/workflows/ha-addon-e2e-tests.yaml` (gha-workflows)
- Modify: `README.md` (gha-workflows)

**Interfaces:**
- Consumes: the tagged package (tag created after merge — the workflow installs from the consumer's `tests/requirements.txt`, so no package ref is needed here).
- Produces: reusable workflow `ha-addon-e2e.yaml`, `workflow_call` inputs: `e2e_dir` (string, default `"tests/e2e"`), `requirements` (string, default `"tests/requirements.txt"`), `python_version` (string, default `"3.13"`). Job `e2e`: `ubuntu-latest`, `timeout-minutes: 45`, `permissions: {contents: read}`, `concurrency: {group: "e2e-${{ github.ref }}", cancel-in-progress: true}`; steps: checkout `@v6` (`persist-credentials: false`), setup-python `@v6`, detect step (output `has_e2e` from `[ -d "${{ inputs.e2e_dir }}" ]`), pip install `-r <requirements>` (gated on `has_e2e`), run step `HA_ADDON_E2E=1 python -m pytest <e2e_dir> -v` (gated on `has_e2e`).

- [ ] **Step 1: Write `ha-addon-e2e.yaml`** per the interface above (mirror `ha-addon-test.yaml`'s detect-step style).

- [ ] **Step 2: Write `ha-addon-e2e-tests.yaml`** — on push/PR to `master` touching `ha-addon-e2e/**`: checkout, setup-python 3.13, `pip install -e ha-addon-e2e pytest`, `python -m pytest ha-addon-e2e/tests -v`.

- [ ] **Step 3: Validate**

Run: `actionlint .github/workflows/ha-addon-e2e.yaml .github/workflows/ha-addon-e2e-tests.yaml`
Expected: no findings.

- [ ] **Step 4: README section** — how a consumer adopts the package (requirements line with tag pin, `pytest_plugins` line, gate env var) and calls the workflow.

- [ ] **Step 5: Commit**

`feat(ci): ha-addon-e2e reusable workflow and package test pipeline`

---

### Task 5: ha-ghost consumes the package

**Files:**
- Modify: `tests/requirements.txt`, `tests/e2e/harness.py`, `tests/e2e/conftest.py`, all five `tests/e2e/test_e2e_*.py`
- Delete: `tests/test_e2e_harness.py`

**Interfaces:**
- Consumes: `ha-addon-e2e==0.1.0` via `ha-addon-e2e @ git+https://github.com/crazyrokr/gha-workflows.git@ha-addon-e2e-v0.1.0#subdirectory=ha-addon-e2e` (tag exists — prerequisite met).
- Produces: ha-ghost suite green against the package; `harness.py` keeps `GHOST_PORT`, `INGRESS_PORT`, `INGRESS_TOKEN`, `INGRESS_PATH`, `IMAGE_TAG`, `build_image()`, `default_options()`, `console_levels`, `console_error_lines`, `file_levels`, and `launch(image, network, options, addfinalizer, data_dir=None, volume=None, wait=True)` = package `launch(..., ports=(GHOST_PORT, INGRESS_PORT))`; re-exports `LAUNCHED`, `Response`, `chown`, `reclaim`, `remove_tree` so existing test imports keep working.

- [ ] **Step 1: Pin the dependency and delete the moved test file**

Add the git line to `tests/requirements.txt`; `git rm tests/test_e2e_harness.py` (its tests now live in the package).

- [ ] **Step 2: Rewrite `harness.py` as the Ghost adapter** per the Produces block; delete the moved code.

- [ ] **Step 3: Rewrite `conftest.py`**

`pytest_plugins = ("ha_addon_e2e.plugin", "ha_addon_e2e.mysql")` at module top; keep `ghost_image`, `start_addon`, `booted_addon`; delete the local `docker`/`e2e_network`/`mysql` fixtures, the gate and the makereport hook (now package-owned).

- [ ] **Step 4: Mechanical test edits**

Replace `addon.blog_dir` with `addon.volume / "ghost"` in the five test files; replace `GHOST_E2E` with `HA_ADDON_E2E` in comments; the legacy fixture keeps its `volume.chmod(0o755)` and its comment (caller-supplied volumes are the caller's responsibility).

- [ ] **Step 5: Run the full suite**

Run: `HA_ADDON_E2E=1 uv run --with pytest -r tests/requirements.txt python -m pytest tests -q`
Expected: `143 passed` (117 hermetic + 26 e2e — the two harness self-tests moved to the package, so the count drops from 147).
Run: `uv run --with pytest -r tests/requirements.txt python -m pytest tests -q`
Expected: `117 passed, 26 skipped`.

- [ ] **Step 6: Commit**

`test(e2e): consume the shared ha-addon-e2e harness package`

---

### Task 6: ha-ghost CI job, docs

**Files:**
- Modify: `.github/workflows/cicd.yaml`, `tests/test_ci_config.py`, `README.md`, `docs/adr/0001-ghost-addon-architecture.md`

**Interfaces:**
- Consumes: the merged gha-workflows `ha-addon-e2e.yaml` (full commit SHA known after merge).
- Produces: `e2e` job as `uses: crazyrokr/gha-workflows/.github/workflows/ha-addon-e2e.yaml@<40-hex-sha>` with `with: {}` (defaults) and `permissions: {contents: read}`; timeout/concurrency now live inside the reusable workflow.

- [ ] **Step 1: Rewrite the e2e job-shape test first**

```python
def test_cicd_runs_e2e_suite():
    # Given the workflow delegates the e2e job to the shared workflow
    # When the job is checked
    # Then it calls ha-addon-e2e.yaml pinned to a full commit SHA
    e2e = workflow["jobs"]["e2e"]
    assert "ha-addon-e2e.yaml@" in e2e.get("uses", "")
    assert re.fullmatch(r"[0-9a-f]{40}", e2e["uses"].split("@", 1)[1])
```

Run: `uv run --with pytest --with PyYAML==6.0.3 python -m pytest tests/test_ci_config.py -k e2e -v`
Expected: FAIL (job still has inline steps).

- [ ] **Step 2: Replace the e2e job** with the `uses:` form (SHA copied from the merged gha-workflows commit), then re-run Step 1's command — Expected: PASS.

- [ ] **Step 3: Docs** — README: gate env var is now `HA_ADDON_E2E`, harness comes from the shared package; ADR: append a dated record to the existing ADR (single-ADR rule) stating the harness moved to `crazyrokr/gha-workflows` as the `ha-addon-e2e` package + reusable workflow, why (second add-on adoption path, single home for bashio e2e invariants), and that per-add-on scenarios stay in-repo.

- [ ] **Step 4: Full suite + actionlint**

Run: `uv run --with pytest -r tests/requirements.txt python -m pytest tests -q` → all pass, e2e skipped; `actionlint .github/workflows/cicd.yaml` → clean.

- [ ] **Step 5: Commit**

`ci: run the e2e suite through the shared ha-addon-e2e workflow`

---

## Verification (after Task 6)

1. ha-ghost: `HA_ADDON_E2E=1 uv run --with pytest -r tests/requirements.txt python -m pytest tests -q` → 143 passed; without the env → 117 passed, 26 skipped.
2. ha-ghost PR CI: the `e2e` job runs via the reusable workflow and passes on a real runner (the uid-1001 environment that caught the original bug).
3. gha-workflows: `ha-addon-e2e-tests.yaml` green on the merged master.
4. No leaked docker state after local runs (`docker ps -a --filter name=ha-addon-e2e`, `docker network ls --filter name=ha-addon-e2e`).
5. Manual steps between Tasks 4 and 5: merge the gha-workflows PR, `git tag ha-addon-e2e-v0.1.0 && git push origin ha-addon-e2e-v0.1.0`, note the merge commit SHA for Task 6.

## Out of Scope

- Migrating any other add-on repo to the package (first consumer stays ha-ghost; the API is proven there).
- Fixing gha-workflows `lint.yaml`'s stale `main` branch trigger (unrelated; note for the repo owner).
- Publishing the package to PyPI (git-tag pin matches the repo's existing SHA-pin philosophy).
- Playwright/SMTP e2e (unchanged hermetic-only status).
