"""Checks for repository CI/CD configuration.

The original template was copied from another project; these tests pin
the configuration to what this repository actually is (default branch
'main', Ghost base image pin, no leftovers from the copied Obsidian
template).

Every test follows Given-When-Then.
"""

import fnmatch
import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CICD = REPO_ROOT / ".github" / "workflows" / "cicd.yaml"
RENOVATE = REPO_ROOT / ".github" / "renovate.json"
DOCKER_LOCK = REPO_ROOT / ".github" / "docker-lock.json"


def test_cicd_is_valid_yaml():
    # Given the CI workflow file exists
    # When it is parsed
    # Then it is valid YAML with a job definition
    assert CICD.is_file(), f"missing workflow: {CICD}"
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    assert workflow.get("jobs"), "workflow must define jobs"


def test_cicd_triggers_on_default_branch():
    # Given the repository default branch is 'main'
    # When the workflow push triggers are checked
    # Then they target 'main' so CI actually runs
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    # YAML 1.1 (PyYAML) parses the bare key `on:` as the boolean True
    triggers = workflow.get("on", workflow.get(True, {}))
    push_branches = triggers.get("push", {}).get("branches", [])
    assert "main" in push_branches, f"push must trigger on main, got: {push_branches}"
    assert "master" not in push_branches, "stale 'master' trigger: this repo has no master branch"


def test_docker_lock_pins_the_base_image():
    # Given the add-on builds on the hassio debian-base image
    # When docker-lock.json is checked against the Dockerfile's FROM line
    # Then the image is recorded there, and when the FROM carries the
    # digest the auto-locker appends, both digests agree (the lock keys by
    # 'image:tag', so the FROM's '@sha256:...' suffix is not part of the key)
    assert DOCKER_LOCK.is_file(), f"missing lock file: {DOCKER_LOCK}"
    lock = json.loads(DOCKER_LOCK.read_text(encoding="utf-8"))
    dockerfile = (REPO_ROOT / "ghost" / "Dockerfile").read_text(encoding="utf-8")
    from_match = re.search(r"FROM (\S+)", dockerfile)
    assert from_match, "Dockerfile must declare a base image"
    image, _, digest = from_match.group(1).partition("@")
    assert image in lock, f"base image {image} is not pinned in docker-lock.json"
    if digest:
        assert digest == lock[image], (
            f"docker-lock.json pins {image} to {lock[image]}, the Dockerfile uses {digest}"
        )


def test_no_obsidian_template_leftovers():
    # Given the repository template was copied from an Obsidian add-on
    # When the build files are checked
    # Then no Obsidian image references remain anywhere
    for path in (DOCKER_LOCK, RENOVATE, REPO_ROOT / "ghost" / "Dockerfile"):
        content = path.read_text(encoding="utf-8").lower()
        assert "obsidian" not in content, f"stale obsidian reference in {path.name}"


def test_renovate_targets_existing_images():
    # Given renovate.json declares image pinning rules
    # When its matchPackageNames are checked
    # Then they reference image families this repository actually uses
    renovate = json.loads(RENOVATE.read_text(encoding="utf-8"))
    rules = renovate.get("packageRules", [])
    for rule in rules:
        for pattern in rule.get("matchPackageNames", []):
            if "linuxserver" in pattern:
                raise AssertionError(f"stale linuxserver rule: {pattern}")


def dockerfile_pins():
    dockerfile = (REPO_ROOT / "ghost" / "Dockerfile").read_text(encoding="utf-8")
    node = re.search(r"ARG NODE_VERSION=v(\d+\.\d+\.\d+)", dockerfile)
    cli = re.search(r"ghost-cli@(\d+\.\d+\.\d+)", dockerfile)
    pnpm = re.search(r"pnpm@(\d+\.\d+\.\d+)", dockerfile)
    app = re.search(r"ghost install (\d+\.\d+\.\d+) local", dockerfile)
    assert node and cli and pnpm and app, (
        "Dockerfile must pin Node, Ghost CLI, pnpm and the Ghost app"
    )
    return node.group(1), cli.group(1), pnpm.group(1), app.group(1)


def test_renovate_manages_dockerfile_pins():
    # Given renovate.json declares regex custom managers for the Ghost
    # Dockerfile (Node, Ghost CLI, pnpm, Ghost application version)
    # When each manager's matchString is run against the actual Dockerfile
    # Then the extracted values equal the real pins, so Renovate updates
    # them in place (the Node pin appears once, in the shared node stage)
    renovate = json.loads(RENOVATE.read_text(encoding="utf-8"))
    node_pin, cli_pin, pnpm_pin, app_pin = dockerfile_pins()
    dockerfile = (REPO_ROOT / "ghost" / "Dockerfile").read_text(encoding="utf-8")

    def managers_for(dep_name, expected_pin):
        matches = [
            m
            for m in renovate.get("customManagers", [])
            if m.get("depNameTemplate") == dep_name
        ]
        assert matches, f"no custom manager manages {dep_name}"
        assert m_files_match_dockerfile(matches), (
            f"{dep_name} manager must target ghost/Dockerfile"
        )
        # The pattern is written in JS syntax (Renovate); translate the
        # named-group syntax for Python's re module.
        pattern = matches[0]["matchStrings"][0].replace("(?<", "(?P<")
        found = [m.group("currentValue") for m in re.finditer(pattern, dockerfile)]
        assert found and set(found) == {expected_pin}, (
            f"{dep_name} matchString {pattern!r} extracts {found}, expected {expected_pin!r}"
        )
        return matches

    def m_files_match_dockerfile(managers):
        # Renovate treats a bare entry as a glob and only slash-wrapped
        # entries as regular expressions (its matchRegexOrGlob); a bare
        # regex is therefore a glob that never selects the file.
        def matches(pattern):
            if len(pattern) > 2 and pattern.startswith("/") and pattern.endswith("/"):
                return re.search(pattern[1:-1], "ghost/Dockerfile") is not None
            return any(
                fnmatch.fnmatch(candidate, pattern)
                for candidate in ("ghost/Dockerfile", "/ghost/Dockerfile")
            )

        return any(
            matches(p)
            for m in managers
            for p in m.get("managerFilePatterns", [])
        )

    node_manager = managers_for("node", node_pin)
    node_pattern = node_manager[0]["matchStrings"][0].replace("(?<", "(?P<")
    assert len(re.findall(node_pattern, dockerfile)) == 1, (
        "the Node pin must appear once, in the shared node stage"
    )
    managers_for("ghost-cli", cli_pin)
    managers_for("pnpm", pnpm_pin)
    managers_for("ghost", app_pin)


def test_renovate_node_rule_is_limited_to_node_22():
    # Given Ghost requires Node 22 LTS
    # When the node package rule is checked
    # Then only 22.x updates are proposed (no jumps to other majors)
    renovate = json.loads(RENOVATE.read_text(encoding="utf-8"))
    rules = [
        r for r in renovate.get("packageRules", []) if "node" in r.get("matchPackageNames", [])
    ]
    assert rules, "no package rule for node"
    for rule in rules:
        assert rule.get("allowedVersions") in ("^22", "22.x", "22.*"), (
            f"node must be limited to the 22 line, got {rule.get('allowedVersions')!r}"
        )


def test_renovate_ghost_app_rule_is_limited_to_ghost_6():
    # Given the image ships Ghost 6, whose release is installed with pnpm
    # (the build stage provides a pinned pnpm 12)
    # When the ghost package rule is checked
    # Then only 6.x updates are proposed (a major jump is a reviewed change)
    renovate = json.loads(RENOVATE.read_text(encoding="utf-8"))
    rules = [
        r for r in renovate.get("packageRules", []) if "ghost" in r.get("matchPackageNames", [])
    ]
    assert rules, "no package rule for the ghost application"
    for rule in rules:
        assert rule.get("allowedVersions") in ("^6", "6.x", "6.*"), (
            f"the ghost application must be limited to the 6 line, got {rule.get('allowedVersions')!r}"
        )


def test_gha_workflows_references_share_one_commit_pin():
    # Given CI reuses the shared gha-workflows action and reusable workflow
    # When the builder refs are collected
    # Then every builder ref is the same full commit SHA (a branch or tag
    # could move and change the pipeline behind the repository's back).
    # The e2e workflow may pin a different ref while its workflow lives on
    # an unmerged gha-workflows branch; test_cicd_runs_e2e_suite pins it
    # to a full SHA, and it converges to the builder pin once the branch
    # merges and both refs are re-pinned together.
    workflow = CICD.read_text(encoding="utf-8")
    refs = set(
        re.findall(
            r"crazyrokr/gha-workflows/(?:ha-addon-auto-locker|"
            r"\.github/workflows/ha-addon-cicd\.yaml)@([0-9a-f]+)",
            workflow,
        )
    )
    assert refs, "CI must reuse gha-workflows"
    for ref in refs:
        assert re.fullmatch(r"[0-9a-f]{40}", ref), f"not a full commit SHA: {ref}"
    assert len(refs) == 1, f"gha-workflows builder references drift across commits: {sorted(refs)}"


def test_cicd_runs_e2e_suite():
    # Given the workflow delegates the e2e job to the shared workflow
    # When the job is checked
    # Then it calls ha-addon-e2e.yaml pinned to a full commit SHA and
    # grants the job least-privilege read-only contents access
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    e2e = workflow["jobs"]["e2e"]
    assert "ha-addon-e2e.yaml@" in e2e.get("uses", "")
    assert re.fullmatch(r"[0-9a-f]{40}", e2e["uses"].split("@", 1)[1])
    assert e2e["permissions"] == {"contents": "read"}


def test_unmerged_gha_workflows_pins_carry_repin_todo():
    # Given the e2e package and workflow pins point at an unmerged
    # gha-workflows branch head
    # When both pin sites are inspected
    # Then each carries a re-pin TODO next to the pin, so the follow-up
    # cannot silently outlive the branch it waits on
    sites = (
        (CICD.read_text(encoding="utf-8"), "ha-addon-e2e.yaml@"),
        ((REPO_ROOT / "tests" / "requirements.txt").read_text(encoding="utf-8"),
         "ha-addon-e2e @"),
    )
    for text, marker in sites:
        lines = text.splitlines()
        idx = next(i for i, line in enumerate(lines) if marker in line)
        context = " ".join(lines[max(0, idx - 1):idx + 1])
        assert "TODO" in context and "re-pin" in context, (
            f"pin site for {marker!r} must carry a re-pin TODO: {context!r}"
        )


def test_cicd_triggers_on_pull_requests_to_main():
    # Given dependency-bump PRs target the default branch
    # When the pull_request triggers are checked
    # Then main is included, so bumps get e2e before merge, not after
    workflow = yaml.safe_load(CICD.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True, {}))
    assert "main" in triggers.get("pull_request", {}).get("branches", [])


def test_test_dependencies_are_declared():
    # Given the Python test suite imports PyYAML
    # When CI installs tests/requirements.txt before running pytest
    # Then PyYAML is declared there so the tests can import it
    requirements = REPO_ROOT / "tests" / "requirements.txt"
    assert requirements.is_file(), f"missing test requirements: {requirements}"
    packages = {
        line.split("==", 1)[0].strip().lower()
        for line in requirements.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "pyyaml" in packages, f"PyYAML not declared, got: {sorted(packages)}"
