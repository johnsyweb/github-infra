#!/usr/bin/env python3
"""Make Mend Renovate installation membership match renovate/repos.yaml."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Protocol

import yaml


class GitHub(Protocol):
    def list_owner_repos(self, owner: str) -> list[str]: ...

    def repo_id(self, owner: str, name: str) -> int: ...

    def add_to_installation(self, installation_id: str, repo_id: int) -> None: ...

    def remove_from_installation(self, installation_id: str, repo_id: int) -> bool: ...


def parse_fleet(path: Path) -> tuple[str, list[str]]:
    data = yaml.safe_load(path.read_text()) or {}
    installation_id = data.get("installation_id")
    repos = data.get("repos") or []
    if installation_id in (None, ""):
        raise SystemExit("error: set installation_id in renovate/repos.yaml")
    if not isinstance(repos, list):
        raise SystemExit("error: repos in renovate/repos.yaml must be a list")
    return str(installation_id), [str(name) for name in repos]


def extras(desired: list[str], present: list[str]) -> list[str]:
    wanted = set(desired)
    return [name for name in present if name not in wanted]


def sync(
    github: GitHub, owner: str, installation_id: str, desired: list[str]
) -> None:
    if installation_id == "0":
        print(
            "installation_id is still 0 — install Mend Renovate and set the id "
            "(see README). Skipping sync."
        )
        return
    if not desired:
        raise SystemExit("error: repos list is empty")

    present = github.list_owner_repos(owner)
    print(f"Installation: {installation_id}")
    print(f"Desired repos ({len(desired)}): {' '.join(desired)}")
    print(f"Owner repos ({len(present)}): {' '.join(present) or '(none)'}")

    for name in desired:
        github.add_to_installation(installation_id, github.repo_id(owner, name))
        print(f"ensure: {name}")

    for name in extras(desired, present):
        repo_id = github.repo_id(owner, name)
        if github.remove_from_installation(installation_id, repo_id):
            print(f"remove: {name}")

    print("sync complete")


class GitHubCli:
    """GitHub access through the gh CLI."""

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["gh", *args], check=False, capture_output=True, text=True
        )

    def _ok(self, args: list[str]) -> str:
        result = self._run(args)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"gh {' '.join(args)}: {detail}")
        return result.stdout

    def list_owner_repos(self, owner: str) -> list[str]:
        jq = f'.repositories[] | select(.owner.login == "{owner}") | .name'
        installation = self._run(
            ["api", "--paginate", "/installation/repositories", "--jq", jq]
        )
        if installation.returncode == 0:
            names = [line for line in installation.stdout.splitlines() if line]
            return sorted(set(names), key=str.lower)
        repos = json.loads(
            self._ok(
                ["repo", "list", owner, "--limit", "1000", "--json", "name"]
            )
        )
        return sorted({repo["name"] for repo in repos}, key=str.lower)

    def repo_id(self, owner: str, name: str) -> int:
        return int(self._ok(["api", f"repos/{owner}/{name}", "--jq", ".id"]).strip())

    def add_to_installation(self, installation_id: str, repo_id: int) -> None:
        self._ok(
            [
                "api",
                "--method",
                "PUT",
                f"user/installations/{installation_id}/repositories/{repo_id}",
            ]
        )

    def remove_from_installation(self, installation_id: str, repo_id: int) -> bool:
        result = self._run(
            [
                "api",
                "--method",
                "DELETE",
                f"user/installations/{installation_id}/repositories/{repo_id}",
            ]
        )
        if result.returncode == 0:
            return True
        if "HTTP 404" in result.stderr:
            return False
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"remove installation repo {repo_id}: {detail}"
        )


def main(environ: dict[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    installation_id, desired = parse_fleet(Path(env["RENOVATE_FLEET_CONFIG"]))
    try:
        sync(GitHubCli(), env["RENOVATE_FLEET_OWNER"], installation_id, desired)
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        print(
            "hint: the fleet admin App needs Administration, Metadata, and "
            "GitHub App installation repository access",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
