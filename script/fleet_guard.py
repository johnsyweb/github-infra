"""Check that fleet repos' workflows honour the merge gates in renovate/rulesets.yaml.

GitHub treats a skipped required check as passing, so a required job that does
not run — on Renovate pull requests, on aube-lock's workflow_dispatch after a
lockfile commit, or because a needed job failed — can let a pull request merge
while CI is red. A copy of a required check published before the real CI has
finished does the same, so aube-lock must start the real CI instead.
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
PULL_REQUEST_ONLY = re.compile(r"github\.event_name\s*==\s*['\"]pull_request['\"]")
AUBE_LOCK_WORKFLOW = "/aube-lock.yml@"

SKIPPED_ON_RENOVATE = "skipped-on-renovate"
SKIPPED_ON_DISPATCH = "skipped-on-dispatch"
SKIPPED_WHEN_NEEDED = "skipped-when-needed-fails"
UNPUBLISHED_CHECK = "unpublished-check"
COPIED_CHECKS = "copies-required-checks"
UNDISPATCHED = "not-started-after-lock-commit"
NO_DISPATCH_TRIGGER = "no-workflow-dispatch"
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
    dispatched_workflows: tuple[str, ...]
    copied_checks: tuple[str, ...]


@dataclass(frozen=True)
class Workflow:
    path: str
    triggers: tuple[str, ...]
    jobs: tuple[Job, ...]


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


def parse_workflow(path: str, workflow_text: str) -> Workflow:
    raw = yaml.safe_load(workflow_text) or {}
    jobs = raw.get("jobs") or {}
    return Workflow(
        path=path,
        triggers=tuple(_triggers(raw)),
        jobs=tuple(_parse_job(key, body or {}) for key, body in jobs.items()),
    )


def _triggers(raw: dict[Any, Any]) -> list[str]:
    yaml_1_1_reads_on_as_true = True
    on = raw.get("on", raw.get(yaml_1_1_reads_on_as_true))
    return list(on) if isinstance(on, dict) else _as_list(on)


def _parse_job(key: str, body: dict[str, Any]) -> Job:
    inputs = body.get("with") or {}
    return Job(
        key=key,
        name=str(body.get("name") or key),
        condition=str(body.get("if") or ""),
        needs=tuple(_as_list(body.get("needs"))),
        uses=str(body.get("uses") or ""),
        dispatched_workflows=tuple(_lines(inputs.get("ci_workflows"))),
        copied_checks=tuple(_lines(inputs.get("status_check_names"))),
    )


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _lines(value: Any) -> list[str]:
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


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


def check_skipped_on_dispatch(
    repo: str, jobs: list[Job], cfg: dict[str, Any]
) -> list[Finding]:
    if not cfg["aube_lock"]:
        return []
    gated = [c for c in cfg["checks"] if c != VERIFY_CHECK]
    chain = with_dependencies(jobs, required_jobs(jobs, gated))
    return [
        Finding(
            repo,
            SKIPPED_ON_DISPATCH,
            f"job '{job.key}' runs only on pull_request, so it is skipped when aube-lock "
            "starts CI after a lockfile commit; GitHub treats a skipped check as passing",
        )
        for job in chain
        if runs_only_on_pull_requests(job)
    ]


def runs_only_on_pull_requests(job: Job) -> bool:
    return bool(PULL_REQUEST_ONLY.search(job.condition)) and (
        "workflow_dispatch" not in job.condition
    )


def check_published(repo: str, jobs: list[Job], checks: list[str]) -> list[Finding]:
    return [
        Finding(repo, UNPUBLISHED_CHECK, f"required check '{check}' is not produced by any job")
        for check in checks
        if check != VERIFY_CHECK and not any(produces(job, check) for job in jobs)
    ]


def calls_aube_lock(job: Job) -> bool:
    return AUBE_LOCK_WORKFLOW in job.uses


def check_copied_checks(repo: str, jobs: list[Job]) -> list[Finding]:
    return [
        Finding(
            repo,
            COPIED_CHECKS,
            f"'{job.key}' calls an aube-lock that publishes copies of required checks, "
            "which can pass before the real CI finishes; bump the pin and pass ci_workflows",
        )
        for job in jobs
        if calls_aube_lock(job) and (job.copied_checks or not job.dispatched_workflows)
    ]


def check_dispatched(
    repo: str, workflows: list[Workflow], cfg: dict[str, Any]
) -> list[Finding]:
    jobs = [job for workflow in workflows for job in workflow.jobs]
    dispatched = {path for job in jobs for path in job.dispatched_workflows}
    if not cfg["aube_lock"] or not dispatched:
        return []
    return _undispatched_checks(repo, workflows, cfg["checks"], dispatched) + [
        Finding(
            repo,
            NO_DISPATCH_TRIGGER,
            f"{workflow.path} is in aube-lock ci_workflows but has no workflow_dispatch "
            "trigger, so aube-lock cannot start it",
        )
        for workflow in workflows
        if workflow.path in dispatched and "workflow_dispatch" not in workflow.triggers
    ]


def _undispatched_checks(
    repo: str, workflows: list[Workflow], checks: list[str], dispatched: set[str]
) -> list[Finding]:
    findings: list[Finding] = []
    for check in checks:
        sources = [w.path for w in workflows if any(produces(j, check) for j in w.jobs)]
        if check == VERIFY_CHECK or not sources or dispatched.intersection(sources):
            continue
        findings.append(
            Finding(
                repo,
                UNDISPATCHED,
                f"required check '{check}' comes from {', '.join(sources)}, which "
                "aube-lock does not start after a lockfile commit; add it to ci_workflows",
            )
        )
    return findings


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
    workflows = [parse_workflow(path, text) for path, text in workflow_texts.items()]
    jobs = [job for workflow in workflows for job in workflow.jobs]
    return (
        check_skipped_on_renovate(repo, jobs, cfg["checks"])
        + check_skipped_on_dispatch(repo, jobs, cfg)
        + check_skipped_when_needed_fails(repo, jobs, cfg["checks"])
        + check_published(repo, jobs, cfg["checks"])
        + check_copied_checks(repo, jobs)
        + check_dispatched(repo, workflows, cfg)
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
