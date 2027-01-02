#!/usr/bin/env python3
"""Apply each repository's .github/repo-metadata.yaml to GitHub."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from collections import Counter
from typing import Any, Protocol
from urllib.parse import urlparse

import yaml

METADATA_PATH = ".github/repo-metadata.yaml"
UPDATED = "updated"
UNCHANGED = "unchanged"
SKIPPED = "skipped"
FAILED = "failed"


class GitHub(Protocol):
    def list_syncable_repos(self, owner: str) -> list[str]: ...

    def fetch_repo(self, full_name: str) -> dict[str, Any]: ...

    def fetch_metadata_text(self, full_name: str) -> str | None: ...

    def patch_repo(self, full_name: str, changes: dict[str, str]) -> dict[str, Any]: ...

    def replace_topics(
        self, full_name: str, topics: list[str]
    ) -> dict[str, Any]: ...


class Outcome:
    def __init__(self, kind: str, message: str = "") -> None:
        self.kind = kind
        self.message = message


def parse_metadata(text: str, source: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SystemExit(f"error: invalid YAML in {source}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"error: {source} must be a mapping")
    missing = [key for key in ("description", "homepage", "topics") if key not in data]
    if missing:
        raise SystemExit(f"error: set {', '.join(missing)} in {source}")
    description = data["description"]
    homepage = data["homepage"]
    topics = data["topics"]
    if not isinstance(description, str) or not description.strip():
        raise SystemExit(f"error: description in {source} must be a non-empty string")
    if not isinstance(homepage, str) or urlparse(homepage).scheme != "https":
        raise SystemExit(f"error: homepage in {source} must start with https://")
    if not isinstance(topics, list) or not all(
        isinstance(topic, str) and topic.strip() for topic in topics
    ):
        raise SystemExit(f"error: topics in {source} must be a list of strings")
    if len(topics) != len(set(topics)):
        raise SystemExit(f"error: topics in {source} must be unique")
    return {
        "description": description.strip(),
        "homepage": homepage.strip(),
        "topics": [topic.strip() for topic in topics],
    }


def current_metadata(repo: dict[str, Any]) -> dict[str, Any]:
    topics = repo.get("topics") or []
    return {
        "description": repo.get("description") or "",
        "homepage": repo.get("homepage") or "",
        "topics": list(topics),
    }


def metadata_matches(desired: dict[str, Any], current: dict[str, Any]) -> bool:
    return (
        desired["description"] == current["description"]
        and desired["homepage"] == current["homepage"]
        and sorted(desired["topics"]) == sorted(current["topics"])
    )


def describe(desired: dict[str, Any], current: dict[str, Any]) -> str:
    parts = []
    for key in ("description", "homepage"):
        if desired[key] != current[key]:
            parts.append(f"{key}={desired[key]!r} (was {current[key]!r})")
    if sorted(desired["topics"]) != sorted(current["topics"]):
        parts.append(f"topics={desired['topics']!r} (was {current['topics']!r})")
    return ", ".join(parts)


def apply_to_repo(github: GitHub, full_name: str, dry_run: bool) -> Outcome:
    text = github.fetch_metadata_text(full_name)
    if text is None:
        return Outcome(SKIPPED, f"{full_name} has no {METADATA_PATH}")
    try:
        desired = parse_metadata(text, full_name)
    except SystemExit as exc:
        return Outcome(FAILED, str(exc).removeprefix("error: "))
    current = current_metadata(github.fetch_repo(full_name))
    if metadata_matches(desired, current):
        return Outcome(UNCHANGED)
    summary = describe(desired, current)
    if dry_run:
        return Outcome(UPDATED, f"would set {summary} on {full_name}")
    field_changes = {
        key: desired[key]
        for key in ("description", "homepage")
        if desired[key] != current[key]
    }
    if field_changes:
        github.patch_repo(full_name, field_changes)
    if sorted(desired["topics"]) != sorted(current["topics"]):
        github.replace_topics(full_name, desired["topics"])
    return Outcome(UPDATED, f"set {summary} on {full_name}")


def summary_line(counts: Counter[str]) -> str:
    return (
        f"done: {counts[UPDATED]} updated, {counts[UNCHANGED]} already correct, "
        f"{counts[SKIPPED]} missing YAML, {counts[FAILED]} not applied"
    )


def sync(github: GitHub, owner: str, dry_run: bool) -> Counter[str]:
    names = github.list_syncable_repos(owner)
    print(f"Checking {len(names)} syncable repositories under {owner}…")
    counts: Counter[str] = Counter()
    for name in names:
        full_name = f"{owner}/{name}"
        try:
            outcome = apply_to_repo(github, full_name, dry_run)
        except RuntimeError as err:
            outcome = Outcome(FAILED, str(err))
        counts[outcome.kind] += 1
        if outcome.kind in {FAILED, SKIPPED}:
            print(f"warning: {outcome.message}", file=sys.stderr)
        elif outcome.message:
            print(outcome.message)
    print(summary_line(counts))
    return counts


class GitHubCli:
    """GitHub access through the gh CLI."""

    def _run(self, args: list[str], payload: dict[str, Any] | None = None) -> Any:
        result = subprocess.run(
            ["gh", *args],
            check=False,
            capture_output=True,
            text=True,
            input=json.dumps(payload) if payload is not None else None,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"gh {' '.join(args)}: {detail}")
        return json.loads(result.stdout) if result.stdout.strip() else None

    def list_syncable_repos(self, owner: str) -> list[str]:
        # App installation tokens cannot use `gh repo list`.
        jq = (
            f'.repositories[] | select(.archived == false and .fork == false and '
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
            [
                "repo",
                "list",
                owner,
                "--limit",
                "1000",
                "--json",
                "name,isArchived,isFork",
            ]
        )
        names = [
            repo["name"]
            for repo in repos
            if not repo.get("isArchived") and not repo.get("isFork")
        ]
        return sorted(names, key=str.lower)

    def fetch_repo(self, full_name: str) -> dict[str, Any]:
        return self._run(["api", f"repos/{full_name}"])

    def fetch_metadata_text(self, full_name: str) -> str | None:
        result = subprocess.run(
            ["gh", "api", f"repos/{full_name}/contents/{METADATA_PATH}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            err = result.stderr
            if "HTTP 404" in err or "Not Found" in err:
                return None
            raise RuntimeError(
                f"could not read {METADATA_PATH} from {full_name}: {err.strip()}"
            )
        payload = json.loads(result.stdout)
        return base64.b64decode(payload["content"]).decode()

    def patch_repo(self, full_name: str, changes: dict[str, str]) -> dict[str, Any]:
        return self._run(
            ["api", "-X", "PATCH", f"repos/{full_name}", "--input", "-"], changes
        )

    def replace_topics(self, full_name: str, topics: list[str]) -> dict[str, Any]:
        return self._run(
            ["api", "-X", "PUT", f"repos/{full_name}/topics", "--input", "-"],
            {"names": topics},
        )


def main(environ: dict[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    try:
        counts = sync(
            GitHubCli(),
            env["REPO_METADATA_OWNER"],
            dry_run=env.get("REPO_METADATA_DRY_RUN", "0") == "1",
        )
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 1 if counts[FAILED] else 0


if __name__ == "__main__":
    sys.exit(main())
