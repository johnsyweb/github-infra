"""Check that fleet repos' workflows honour the merge gates in renovate/rulesets.yaml.

GitHub treats a skipped required check as passing, so a required job that does
not run — on Renovate pull requests, or because a needed job failed — can let a
pull request merge while CI is red. A copy of a required check published before
the real CI has finished does the same, so aube-lock must let the pull
request's own CI run instead.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_rulesets import parse_rulesets  # noqa: E402

VERIFY_CHECK = "renovate-verify"
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
PINNED_ACTION = re.compile(r"\buses:\s*(\S+?)@[0-9a-f]{40}\s*#\s*(\S+)")
FULL_SEMVER = re.compile(r"v?\d+\.\d+\.\d+")
AUBE_LOCK_WORKFLOW = "/aube-lock.yml@"
RETIRED_AUBE_LOCK_INPUTS = ("status_check_names", "ci_workflows")

SKIPPED_ON_RENOVATE = "skipped-on-renovate"
SKIPPED_WHEN_NEEDED = "skipped-when-needed-fails"
UNPUBLISHED_CHECK = "unpublished-check"
OUTDATED_AUBE_LOCK = "outdated-aube-lock"
MISSING_TWIN = "missing-verify-twin"
UNPROTECTED = "unprotected"
PUBLIC_SKIP = "public-repo-skipped"
FLOATING_PIN = "floating-action-pin"


@dataclass(frozen=True)
class Job:
    key: str
    name: str
    condition: str
    needs: tuple[str, ...]
    uses: str
    retired_inputs: tuple[str, ...]


@dataclass(frozen=True)
class Finding:
    repo: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.repo}: [{self.rule}] {self.message}"


class Source(Protocol):
    def workflows(self, repo: str) -> dict[str, str]: ...

    def is_private(self, repo: str) -> bool: ...


def parse_workflow(workflow_text: str) -> tuple[Job, ...]:
    raw = yaml.safe_load(workflow_text) or {}
    jobs = raw.get("jobs") or {}
    return tuple(_parse_job(key, body or {}) for key, body in jobs.items())


def _parse_job(key: str, body: dict[str, Any]) -> Job:
    inputs = body.get("with") or {}
    return Job(
        key=key,
        name=str(body.get("name") or key),
        condition=str(body.get("if") or ""),
        needs=tuple(_as_list(body.get("needs"))),
        uses=str(body.get("uses") or ""),
        retired_inputs=tuple(name for name in RETIRED_AUBE_LOCK_INPUTS if name in inputs),
    )


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def name_pattern(job_name: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in EXPRESSION.split(job_name)]
    return re.compile(".*".join(parts))


def produces(job: Job, check: str) -> bool:
    return any(name_pattern(name).fullmatch(check) for name in (job.key, job.name))


def required_jobs(jobs: list[Job], checks: list[str]) -> list[Job]:
    return [j for j in jobs if any(produces(j, c) for c in checks)]


def with_dependencies(jobs: list[Job], roots: list[Job]) -> list[Job]:
    by_key = {j.key: j for j in jobs}
    seen: dict[str, Job] = {}
    pending = list(roots)
    while pending:
        job = pending.pop()
        if job.key in seen:
            continue
        seen[job.key] = job
        pending.extend(by_key[k] for k in job.needs if k in by_key)
    return list(seen.values())


def guards_renovate(job: Job) -> bool:
    return "renovate" in job.condition.lower()


def runs_even_if_needed_failed(job: Job) -> bool:
    return "always()" in job.condition


def needed_job_is_required(needed: Job, checks: list[str]) -> bool:
    return any(produces(needed, check) for check in checks)


def check_skipped_when_needed_fails(
    repo: str, jobs: list[Job], checks: list[str]
) -> list[Finding]:
    by_key = {job.key: job for job in jobs}
    findings: list[Finding] = []
    for job in required_jobs(jobs, checks):
        if runs_even_if_needed_failed(job):
            continue
        for need_key in job.needs:
            needed = by_key.get(need_key)
            if needed is None or needed_job_is_required(needed, checks):
                continue
            findings.append(
                Finding(
                    repo,
                    SKIPPED_WHEN_NEEDED,
                    f"required job '{job.key}' needs '{need_key}', which is not a "
                    "required check; if that job fails, GitHub skips "
                    f"'{job.key}' and treats the skipped check as passing",
                )
            )
    return findings


def check_skipped_on_renovate(repo: str, jobs: list[Job], checks: list[str]) -> list[Finding]:
    gated = [c for c in checks if c != VERIFY_CHECK]
    chain = with_dependencies(jobs, required_jobs(jobs, gated))
    return [
        Finding(
            repo,
            SKIPPED_ON_RENOVATE,
            f"job '{job.key}' is skipped on Renovate pull requests but a required "
            "check depends on it; GitHub treats a skipped check as passing",
        )
        for job in chain
        if guards_renovate(job)
    ]


def check_published(repo: str, jobs: list[Job], checks: list[str]) -> list[Finding]:
    return [
        Finding(repo, UNPUBLISHED_CHECK, f"required check '{check}' is not produced by any job")
        for check in checks
        if check != VERIFY_CHECK and not any(produces(job, check) for job in jobs)
    ]


def calls_aube_lock(job: Job) -> bool:
    return AUBE_LOCK_WORKFLOW in job.uses


def check_outdated_aube_lock(repo: str, jobs: list[Job]) -> list[Finding]:
    return [
        Finding(
            repo,
            OUTDATED_AUBE_LOCK,
            f"'{job.key}' passes {', '.join(job.retired_inputs)} to aube-lock, so it pins "
            "a release whose CI cannot satisfy the pull request's required checks; "
            "bump the pin and remove those inputs",
        )
        for job in jobs
        if calls_aube_lock(job) and job.retired_inputs
    ]


def check_verify_twin(repo: str, jobs: list[Job], cfg: dict[str, Any]) -> list[Finding]:
    if not cfg["aube_lock"] or any(produces(j, VERIFY_CHECK) for j in jobs):
        return []
    return [
        Finding(
            repo,
            MISSING_TWIN,
            f"no '{VERIFY_CHECK}' job for non-Renovate pull requests; they could never merge",
        )
    ]


def floating_pins(workflow_text: str) -> set[tuple[str, str]]:
    pins = PINNED_ACTION.findall(workflow_text)
    return {(action, tag) for action, tag in pins if not FULL_SEMVER.fullmatch(tag)}


def check_floating_pins(repo: str, workflow_texts: list[str]) -> list[Finding]:
    pins = set().union(*(floating_pins(text) for text in workflow_texts))
    return [
        Finding(
            repo,
            FLOATING_PIN,
            f"{action} is pinned with the floating tag '{tag}'; Renovate sees only a "
            "digest change with no release date, so minimumReleaseAge never passes",
        )
        for action, tag in sorted(pins)
    ]


def check_repo(
    repo: str, cfg: dict[str, Any], workflow_texts: dict[str, str]
) -> list[Finding]:
    jobs = [job for text in workflow_texts.values() for job in parse_workflow(text)]
    return (
        check_skipped_on_renovate(repo, jobs, cfg["checks"])
        + check_skipped_when_needed_fails(repo, jobs, cfg["checks"])
        + check_published(repo, jobs, cfg["checks"])
        + check_outdated_aube_lock(repo, jobs)
        + check_verify_twin(repo, jobs, cfg)
        + check_floating_pins(repo, list(workflow_texts.values()))
    )


def check_coverage(
    fleet: list[str], rulesets: dict[str, Any], source: Source
) -> list[Finding]:
    return [
        finding
        for repo in fleet
        for finding in _coverage_of(repo, rulesets.get(repo), source)
    ]


def _coverage_of(repo: str, cfg: dict[str, Any] | None, source: Source) -> list[Finding]:
    if cfg is None:
        return [Finding(repo, UNPROTECTED, "in repos.yaml but has no entry in rulesets.yaml")]
    if cfg["skip"] and not source.is_private(repo):
        return [Finding(repo, PUBLIC_SKIP, "is public but skipped in rulesets.yaml")]
    return []


def check_fleet(
    fleet: list[str], rulesets: dict[str, Any], source: Source
) -> list[Finding]:
    findings = check_coverage(fleet, rulesets, source)
    for repo, cfg in sorted(rulesets.items()):
        if not cfg["skip"]:
            findings += check_repo(repo, cfg, source.workflows(repo))
    return findings


def summary(findings: list[Finding]) -> str:
    by_rule: dict[str, int] = defaultdict(int)
    for finding in findings:
        by_rule[finding.rule] += 1
    detail = ", ".join(f"{count} {rule}" for rule, count in sorted(by_rule.items()))
    return f"{len(findings)} finding(s): {detail}" if findings else "fleet guard: all clear"


class GitHubCli:
    def __init__(self, owner: str) -> None:
        self.owner = owner

    def workflows(self, repo: str) -> dict[str, str]:
        listing = self._api(f"repos/{self.owner}/{repo}/contents/.github/workflows")
        if listing is None:
            return {}
        return {
            item["name"]: self._file_text(item["url"])
            for item in listing
            if item["name"].endswith((".yml", ".yaml"))
        }

    def is_private(self, repo: str) -> bool:
        return bool(self._api(f"repos/{self.owner}/{repo}")["private"])

    def _file_text(self, url: str) -> str:
        content = self._api(url.removeprefix("https://api.github.com/"))["content"]
        return base64.b64decode(content).decode()

    def _api(self, path: str) -> Any:
        result = subprocess.run(
            ["gh", "api", path], capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        if "HTTP 404" in result.stderr:
            return None
        raise RuntimeError(f"gh api {path}: {result.stderr.strip()}")


def load_fleet(path: Path) -> list[str]:
    return list((yaml.safe_load(path.read_text()) or {}).get("repos") or [])


def main(
    environ: dict[str, str] | None = None,
    source_factory: Callable[[str], Source] = GitHubCli,
) -> int:
    env = os.environ if environ is None else environ
    owner = env.get("GITHUB_REPOSITORY_OWNER", "johnsyweb")
    plan = parse_rulesets(Path(env.get("RULESET_CONFIG", "renovate/rulesets.yaml")))
    fleet = load_fleet(Path(env.get("FLEET_CONFIG", "renovate/repos.yaml")))
    findings = check_fleet(fleet, plan["repos"], source_factory(owner))
    for finding in findings:
        print(finding, file=sys.stderr)
    print(summary(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
