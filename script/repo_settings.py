#!/usr/bin/env python3
"""Apply settings/repos.yaml to every non-archived repository under an owner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

# Every key in settings/repos.yaml is also the REST field name on repos/{owner}/{repo}.
MANAGED_SETTINGS = (
    "delete_branch_on_merge",
    "allow_update_branch",
    "allow_auto_merge",
)
TRUE_VALUES = {"true", "yes", "1"}
FALSE_VALUES = {"false", "no", "0"}

UPDATED = "updated"
UNCHANGED = "unchanged"
UNSUPPORTED = "unsupported"
FAILED = "failed"


class GitHub(Protocol):
    def list_active_repos(self, owner: str) -> list[str]: ...

    def fetch_repo(self, full_name: str) -> dict[str, Any]: ...

    def patch_repo(
        self, full_name: str, changes: dict[str, bool]
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Outcome:
    kind: str
    message: str = ""


def parse_bool(key: str, value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in TRUE_VALUES:
        return True
    if lowered in FALSE_VALUES:
        return False
    raise SystemExit(f"error: {key} must be true/false, got {value!r}")


def parse_settings(path: Path) -> dict[str, bool]:
    desired: dict[str, bool] = {}
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip() or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in MANAGED_SETTINGS:
            desired[key] = parse_bool(key, value)
    missing = [key for key in MANAGED_SETTINGS if key not in desired]
    if missing:
        raise SystemExit(f"error: set {', '.join(missing)} in {path}")
    return desired


def current_settings(repo: dict[str, Any]) -> dict[str, bool]:
    return {key: bool(repo.get(key)) for key in MANAGED_SETTINGS}


def differences(
    current: dict[str, bool], desired: dict[str, bool]
) -> dict[str, bool]:
    return {key: want for key, want in desired.items() if current[key] != want}


def describe(changes: dict[str, bool], current: dict[str, bool]) -> str:
    return ", ".join(
        f"{key}={want} (was {current[key]})" for key, want in changes.items()
    )


def silently_ignored(
    changes: dict[str, bool], applied: dict[str, bool]
) -> list[str]:
    return [key for key, want in changes.items() if applied[key] != want]


def apply_to_repo(
    github: GitHub,
    full_name: str,
    desired: dict[str, bool],
    dry_run: bool,
) -> Outcome:
    repo = github.fetch_repo(full_name)
    current = current_settings(repo)
    changes = differences(current, desired)
    if not changes:
        return Outcome(UNCHANGED)
    if dry_run:
        return Outcome(UPDATED, f"would set {describe(changes, current)} on {full_name}")
    applied = current_settings(github.patch_repo(full_name, changes))
    ignored = silently_ignored(changes, applied)
    if ignored and repo.get("private"):
        # Private repos on a free plan cannot use auto-merge; GitHub ignores it.
        return Outcome(
            UNSUPPORTED,
            f"skipped {', '.join(ignored)} on private repo {full_name} "
            "(not supported on this plan)",
        )
    if ignored:
        return Outcome(FAILED, f"{full_name}: GitHub ignored {', '.join(ignored)}")
    return Outcome(UPDATED, f"set {describe(changes, current)} on {full_name}")


def summary_line(counts: Counter[str]) -> str:
    return (
        f"done: {counts[UPDATED]} updated, {counts[UNCHANGED]} already correct, "
        f"{counts[UNSUPPORTED]} unsupported on private repos, "
        f"{counts[FAILED]} not applied"
    )


def sync(
    github: GitHub,
    owner: str,
    desired: dict[str, bool],
    dry_run: bool,
) -> Counter[str]:
    names = github.list_active_repos(owner)
    print(f"Checking {len(names)} non-archived repositories under {owner}…")
    counts: Counter[str] = Counter()
    for name in names:
        outcome = apply_to_repo(github, f"{owner}/{name}", desired, dry_run)
        counts[outcome.kind] += 1
        if outcome.kind == FAILED:
            print(f"warning: {outcome.message}", file=sys.stderr)
        elif outcome.message:
            print(outcome.message)
    print(summary_line(counts))
    return counts


class GitHubCli:
    """GitHub access through the gh CLI."""

    def _run(self, args: list[str], payload: dict[str, bool] | None = None) -> Any:
        result = subprocess.run(
            ["gh", *args],
            check=True,
            capture_output=True,
            text=True,
            input=json.dumps(payload) if payload is not None else None,
        )
        return json.loads(result.stdout) if result.stdout.strip() else None

    def list_active_repos(self, owner: str) -> list[str]:
        # App installation tokens cannot use `gh repo list`.
        jq = (
            f'.repositories[] | select(.archived == false and '
            f'.owner.login == "{owner}") | .name'
        )
        installation = subprocess.run(
            ["gh", "api", "--paginate", "/installation/repositories", "--jq", jq],
            check=False,
            capture_output=True,
            text=True,
        )
        if installation.returncode == 0:
            names = [line for line in installation.stdout.splitlines() if line]
            return sorted(names, key=str.lower)
        repos = self._run(
            ["repo", "list", owner, "--limit", "1000", "--json", "name,isArchived"]
        )
        names = [repo["name"] for repo in repos if not repo.get("isArchived")]
        return sorted(names, key=str.lower)

    def fetch_repo(self, full_name: str) -> dict[str, Any]:
        return self._run(["api", f"repos/{full_name}"])

    def patch_repo(
        self, full_name: str, changes: dict[str, bool]
    ) -> dict[str, Any]:
        return self._run(
            ["api", "-X", "PATCH", f"repos/{full_name}", "--input", "-"], changes
        )


def main(environ: dict[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    desired = parse_settings(Path(env["REPO_SETTINGS_CONFIG"]))
    counts = sync(
        GitHubCli(),
        env["REPO_SETTINGS_OWNER"],
        desired,
        dry_run=env.get("REPO_SETTINGS_DRY_RUN", "0") == "1",
    )
    return 1 if counts[FAILED] else 0


if __name__ == "__main__":
    sys.exit(main())
