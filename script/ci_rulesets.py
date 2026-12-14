"""Parse renovate/rulesets.yaml and build GitHub ruleset PUT/POST bodies."""

from __future__ import annotations

from pathlib import Path
from typing import Any

DEFAULT_BYPASS_ACTORS: list[dict[str, Any]] = [
    {
        "actor_id": None,
        "actor_type": "DeployKey",
        "bypass_mode": "always",
    }
]


def parse_rulesets(path: Path) -> dict[str, Any]:
    ruleset_name = "require-ci-clean-build"
    target_branch = "main"
    repos: dict[str, Any] = {}
    current_repo: str | None = None
    in_checks = False
    section: str | None = None
    bypass_actors: list[dict[str, Any]] | None = None
    current_bypass: dict[str, Any] | None = None

    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))

        if stripped.startswith("ruleset_name:"):
            ruleset_name = stripped.split(":", 1)[1].strip().strip("'\"")
            section = None
            current_repo = None
            in_checks = False
            current_bypass = None
            continue
        if stripped.startswith("target_branch:"):
            target_branch = stripped.split(":", 1)[1].strip().strip("'\"")
            section = None
            current_repo = None
            in_checks = False
            current_bypass = None
            continue
        if stripped == "bypass_actors:":
            section = "bypass_actors"
            bypass_actors = []
            current_bypass = None
            current_repo = None
            in_checks = False
            continue
        if stripped == "repos:":
            section = "repos"
            current_repo = None
            in_checks = False
            current_bypass = None
            continue

        if section == "bypass_actors":
            if indent == 2 and stripped.startswith("- "):
                current_bypass = _parse_bypass_item(stripped[2:].strip())
                bypass_actors.append(current_bypass)
                continue
            if current_bypass is not None and indent >= 4 and ":" in stripped:
                key, value = stripped.split(":", 1)
                current_bypass[key.strip()] = _scalar(value)
                continue
            section = None
            current_bypass = None

        if section != "repos":
            continue

        if indent == 2 and stripped.endswith(":"):
            current_repo = stripped[:-1].strip()
            repos[current_repo] = {"checks": [], "skip": False}
            in_checks = False
            continue
        if current_repo is None:
            continue
        if stripped.startswith("skip:"):
            value = stripped.split(":", 1)[1].strip().lower()
            repos[current_repo]["skip"] = value in {"true", "yes", "1"}
            in_checks = False
            continue
        if stripped == "checks:":
            in_checks = True
            continue
        if in_checks and stripped.startswith("- "):
            repos[current_repo]["checks"].append(stripped[2:].strip().strip("'\""))
            continue
        in_checks = False

    return {
        "ruleset_name": ruleset_name,
        "target_branch": target_branch,
        "bypass_actors": (
            DEFAULT_BYPASS_ACTORS if bypass_actors is None else bypass_actors
        ),
        "repos": repos,
    }


def _scalar(raw: str) -> Any:
    value = raw.strip().strip("'\"")
    if value.lower() in {"", "null", "~"}:
        return None
    if value.isdigit():
        return int(value)
    return value


def _parse_bypass_item(item: str) -> dict[str, Any]:
    actor: dict[str, Any] = {"actor_id": None, "bypass_mode": "always"}
    if ":" in item:
        key, value = item.split(":", 1)
        actor[key.strip()] = _scalar(value)
    return actor


def ruleset_body(plan: dict[str, Any], checks: list[str]) -> dict[str, Any]:
    target_branch = plan["target_branch"]
    return {
        "name": plan["ruleset_name"],
        "target": "branch",
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": [f"refs/heads/{target_branch}"],
                "exclude": [],
            }
        },
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                    "required_status_checks": [{"context": c} for c in checks],
                },
            }
        ],
        "bypass_actors": plan["bypass_actors"],
    }
