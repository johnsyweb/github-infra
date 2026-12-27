"""Parse renovate/rulesets.yaml and build GitHub ruleset PUT/POST bodies."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_BRANCH = "~DEFAULT_BRANCH"

DEFAULT_BYPASS_ACTORS: list[dict[str, Any]] = [
    {
        "actor_id": None,
        "actor_type": "DeployKey",
        "bypass_mode": "always",
    }
]


def parse_rulesets(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text()) or {}
    bypass = raw.get("bypass_actors")
    repos_raw = raw.get("repos") or {}

    repos: dict[str, Any] = {}
    for name, cfg in repos_raw.items():
        cfg = cfg or {}
        repos[name] = {
            "checks": list(cfg.get("checks") or []),
            "skip": bool(cfg.get("skip", False)),
            "aube_lock": bool(cfg.get("aube_lock", True)),
        }

    return {
        "ruleset_name": raw.get("ruleset_name") or "require-ci-clean-build",
        "target_branch": raw.get("target_branch") or DEFAULT_BRANCH,
        "bypass_actors": (
            [dict(actor) for actor in DEFAULT_BYPASS_ACTORS]
            if bypass is None
            else [_normalise_bypass_actor(actor) for actor in bypass]
        ),
        "repos": repos,
    }


def missing_verify_gate(cfg: dict[str, Any]) -> bool:
    """True when an aube-lock repo omits the renovate-verify required check."""
    return cfg["aube_lock"] and "renovate-verify" not in cfg["checks"]


def _normalise_bypass_actor(actor: dict[str, Any]) -> dict[str, Any]:
    return {
        "actor_id": actor.get("actor_id"),
        "actor_type": actor["actor_type"],
        "bypass_mode": actor.get("bypass_mode", "always"),
    }


def ref_name_pattern(target_branch: str) -> str:
    if target_branch == DEFAULT_BRANCH:
        return target_branch
    return f"refs/heads/{target_branch}"


def ruleset_body(plan: dict[str, Any], checks: list[str]) -> dict[str, Any]:
    return {
        "name": plan["ruleset_name"],
        "target": "branch",
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": [ref_name_pattern(plan["target_branch"])],
                "exclude": [],
            }
        },
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "do_not_enforce_on_create": False,
                    "required_status_checks": [{"context": c} for c in checks],
                },
            }
        ],
        "bypass_actors": plan["bypass_actors"],
    }
