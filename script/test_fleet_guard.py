#!/usr/bin/env python3
"""The fleet guard must catch the merge-gate gaps found in the fleet."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet_guard
from fleet_guard import (
    COPIED_CHECKS,
    FLOATING_PIN,
    MISSING_TWIN,
    NO_DISPATCH_TRIGGER,
    PUBLIC_SKIP,
    SKIPPED_ON_DISPATCH,
    SKIPPED_ON_RENOVATE,
    SKIPPED_WHEN_NEEDED,
    UNDISPATCHED,
    UNPROTECTED,
    UNPUBLISHED_CHECK,
    Finding,
    check_fleet,
    check_floating_pins,
    floating_pins,
    check_repo,
    name_pattern,
    parse_workflow,
    summary,
)

AUBE_CONFIG = {"checks": ["renovate-verify", "build"], "skip": False, "aube_lock": True}

DISPATCHABLE = "on: [pull_request, workflow_dispatch]\n"

HEALTHY_CI = DISPATCHABLE + """
jobs:
  build:
    runs-on: ubuntu-latest
  renovate-verify:
    if: github.event_name == 'pull_request' && !startsWith(github.head_ref, 'renovate/')
    needs: [build]
"""

GUARDED_CI = DISPATCHABLE + """
jobs:
  build:
    if: ${{ !startsWith(github.head_ref, 'renovate/') }}
  renovate-verify:
    needs: build
"""

AUBE_LOCK = """
on:
  push:
    branches: ['renovate/**']
jobs:
  aube-lock:
    uses: johnsyweb/renovate-config/.github/workflows/aube-lock.yml@abc
    with:
      ci_workflows: |
        ci.yml
"""

COPYING_AUBE_LOCK = """
jobs:
  aube-lock:
    uses: johnsyweb/renovate-config/.github/workflows/aube-lock.yml@abc
    with:
      status_check_names: |
        build
        lint-test
"""


def aube_repo(ci: str, aube_lock: str = AUBE_LOCK) -> dict[str, str]:
    return {"ci.yml": ci, "aube-lock.yml": aube_lock}


def rules(findings: list[Finding]) -> list[str]:
    return [f.rule for f in findings]


class FakeSource:
    def __init__(self, workflows=None, private=()):
        self._workflows = workflows or {}
        self._private = set(private)

    def workflows(self, repo):
        return self._workflows.get(repo, {})

    def is_private(self, repo):
        return repo in self._private


class ParseTests(unittest.TestCase):
    def test_reads_job_name_condition_and_needs(self) -> None:
        jobs = {j.key: j for j in parse_workflow("ci.yml", HEALTHY_CI).jobs}
        self.assertEqual(jobs["renovate-verify"].needs, ("build",))
        self.assertIn("renovate/", jobs["renovate-verify"].condition)

    def test_reads_the_workflows_aube_lock_dispatches(self) -> None:
        job = parse_workflow("aube-lock.yml", AUBE_LOCK).jobs[0]
        self.assertEqual(job.dispatched_workflows, ("ci.yml",))
        self.assertIn("aube-lock.yml@", job.uses)

    def test_reads_the_checks_an_old_aube_lock_copies(self) -> None:
        job = parse_workflow("aube-lock.yml", COPYING_AUBE_LOCK).jobs[0]
        self.assertEqual(job.copied_checks, ("build", "lint-test"))

    def test_reads_triggers_in_every_form(self) -> None:
        self.assertEqual(
            parse_workflow("a", DISPATCHABLE).triggers, ("pull_request", "workflow_dispatch")
        )
        self.assertEqual(parse_workflow("a", "on: push\n").triggers, ("push",))
        self.assertEqual(parse_workflow("a", AUBE_LOCK).triggers, ("push",))

    def test_string_needs_is_a_single_dependency(self) -> None:
        jobs = {j.key: j for j in parse_workflow("ci.yml", GUARDED_CI).jobs}
        self.assertEqual(jobs["renovate-verify"].needs, ("build",))

    def test_workflow_without_jobs_has_none(self) -> None:
        self.assertEqual(parse_workflow("a", "name: empty\n").jobs, ())

    def test_display_name_overrides_key(self) -> None:
        job = parse_workflow("a", "jobs:\n  ci:\n    name: Lint and test\n").jobs[0]
        self.assertEqual((job.key, job.name), ("ci", "Lint and test"))

    def test_matrix_expressions_match_any_value(self) -> None:
        self.assertTrue(name_pattern("test (${{ matrix.node }})").fullmatch("test (22)"))
        self.assertFalse(name_pattern("test (${{ matrix.node }})").fullmatch("lint (22)"))


class RepoChecks(unittest.TestCase):
    def test_healthy_repo_has_no_findings(self) -> None:
        self.assertEqual(check_repo("r", AUBE_CONFIG, aube_repo(HEALTHY_CI)), [])

    def test_required_job_skipped_on_renovate_is_flagged(self) -> None:
        findings = check_repo("r", AUBE_CONFIG, aube_repo(GUARDED_CI))
        self.assertEqual(rules(findings), [SKIPPED_ON_RENOVATE])
        self.assertIn("'build'", findings[0].message)

    def test_dependency_of_a_required_job_skipped_on_renovate_is_flagged(self) -> None:
        workflow = DISPATCHABLE + """
jobs:
  setup:
    if: github.actor != 'renovate[bot]'
  build:
    needs: setup
  renovate-verify:
    needs: build
"""
        findings = check_repo("r", AUBE_CONFIG, aube_repo(workflow))
        self.assertEqual(rules(findings), [SKIPPED_ON_RENOVATE, SKIPPED_WHEN_NEEDED])
        self.assertIn("'setup'", findings[0].message)
        self.assertIn("'setup'", findings[1].message)

    def test_required_aggregator_whose_needed_job_is_not_required_is_flagged(self) -> None:
        workflow = DISPATCHABLE + """
jobs:
  lint:
  build:
    needs: [lint]
  renovate-verify:
    needs: [build]
    if: github.event_name == 'pull_request' && !startsWith(github.head_ref, 'renovate/')
"""
        findings = check_repo("r", AUBE_CONFIG, aube_repo(workflow))
        self.assertEqual(rules(findings), [SKIPPED_WHEN_NEEDED])
        self.assertIn("'lint'", findings[0].message)

    def test_requiring_the_needed_job_closes_the_skip_gap(self) -> None:
        cfg = {**AUBE_CONFIG, "checks": ["renovate-verify", "lint", "build"]}
        workflow = DISPATCHABLE + """
jobs:
  lint:
  build:
    needs: [lint]
  renovate-verify:
    needs: [build]
    if: github.event_name == 'pull_request' && !startsWith(github.head_ref, 'renovate/')
"""
        self.assertEqual(check_repo("r", cfg, aube_repo(workflow)), [])

    def test_required_job_with_always_may_need_unchecked_jobs(self) -> None:
        cfg = {"checks": ["ci"], "skip": False, "aube_lock": False}
        workflow = """
jobs:
  test:
  ci:
    needs: [test]
    if: ${{ always() }}
"""
        self.assertEqual(check_repo("r", cfg, {"ci.yml": workflow}), [])

    def test_required_check_nobody_publishes_is_flagged(self) -> None:
        cfg = {**AUBE_CONFIG, "checks": ["renovate-verify", "build", "lighthouse"]}
        findings = check_repo("r", cfg, aube_repo(HEALTHY_CI))
        self.assertEqual(rules(findings), [UNPUBLISHED_CHECK])
        self.assertIn("lighthouse", findings[0].message)

    def test_copies_of_required_checks_do_not_count_and_are_flagged(self) -> None:
        cfg = {**AUBE_CONFIG, "checks": ["renovate-verify", "build", "lint-test"]}
        findings = check_repo("r", cfg, aube_repo(HEALTHY_CI, COPYING_AUBE_LOCK))
        self.assertEqual(rules(findings), [UNPUBLISHED_CHECK, COPIED_CHECKS])
        self.assertIn("lint-test", findings[0].message)

    def test_aube_lock_without_ci_workflows_is_flagged(self) -> None:
        old = "jobs:\n  aube-lock:\n    uses: o/renovate-config/.github/workflows/aube-lock.yml@abc\n"
        findings = check_repo("r", AUBE_CONFIG, aube_repo(HEALTHY_CI, old))
        self.assertEqual(rules(findings), [COPIED_CHECKS])

    def test_required_check_from_a_workflow_aube_lock_does_not_start_is_flagged(self) -> None:
        workflows = {**aube_repo(DISPATCHABLE), "build.yml": HEALTHY_CI}
        findings = check_repo("r", AUBE_CONFIG, workflows)
        self.assertEqual(rules(findings), [UNDISPATCHED])
        self.assertIn("build.yml", findings[0].message)

    def test_dispatched_workflow_without_a_dispatch_trigger_is_flagged(self) -> None:
        ci = HEALTHY_CI.replace(DISPATCHABLE, "on: [pull_request]\n")
        findings = check_repo("r", AUBE_CONFIG, aube_repo(ci))
        self.assertEqual(rules(findings), [NO_DISPATCH_TRIGGER])
        self.assertIn("ci.yml", findings[0].message)

    def test_required_job_skipped_on_dispatch_is_flagged(self) -> None:
        workflow = DISPATCHABLE + """
jobs:
  build:
    if: github.event_name == 'pull_request'
  renovate-verify:
    needs: [build]
"""
        findings = check_repo("r", AUBE_CONFIG, aube_repo(workflow))
        self.assertEqual(rules(findings), [SKIPPED_ON_DISPATCH])
        self.assertIn("'build'", findings[0].message)

    def test_required_job_that_also_runs_on_dispatch_is_allowed(self) -> None:
        workflow = DISPATCHABLE + """
jobs:
  build:
    if: github.event_name == 'pull_request' || github.event_name == 'workflow_dispatch'
  renovate-verify:
    needs: [build]
"""
        self.assertEqual(check_repo("r", AUBE_CONFIG, aube_repo(workflow)), [])

    def test_aube_repo_without_verify_twin_is_flagged(self) -> None:
        workflow = DISPATCHABLE + "jobs:\n  build:\n    runs-on: ubuntu-latest\n"
        findings = check_repo("r", AUBE_CONFIG, aube_repo(workflow))
        self.assertEqual(rules(findings), [MISSING_TWIN])

    def test_repo_without_aube_lock_needs_no_twin_or_dispatch(self) -> None:
        cfg = {"checks": ["ci"], "skip": False, "aube_lock": False}
        workflow = "on: push\njobs:\n  ci:\n    runs-on: ubuntu-latest\n"
        self.assertEqual(check_repo("r", cfg, {"ci.yml": workflow}), [])


SHA = "a" * 40

PINNED_WORKFLOW = f"""
jobs:
  build:
    steps:
      - uses: actions/checkout@{SHA} # v7.0.1
      - uses: actions/cache@{SHA} # v6
      - uses: actions/cache@{SHA} # v6
      - uses: docker/login-action@{SHA}   #   v4
      - uses: ./local-action
      - uses: actions/setup-node@v4
"""


class FloatingPinTests(unittest.TestCase):
    def test_full_semver_comments_are_accepted(self) -> None:
        self.assertEqual(floating_pins(f"uses: a/b@{SHA} # v1.2.3"), set())
        self.assertEqual(floating_pins(f"uses: a/b@{SHA} # 1.2.3"), set())

    def test_floating_major_comments_are_found_once_each(self) -> None:
        self.assertEqual(
            floating_pins(PINNED_WORKFLOW),
            {("actions/cache", "v6"), ("docker/login-action", "v4")},
        )

    def test_pins_without_digest_or_comment_are_ignored(self) -> None:
        self.assertEqual(floating_pins(f"uses: a/b@{SHA}\nuses: ./x\nuses: a/b@v1"), set())

    def test_each_floating_pin_is_a_finding_across_workflows(self) -> None:
        other = f"uses: actions/cache@{SHA} # v6\nuses: x/y@{SHA} # v2"
        findings = check_floating_pins("r", [PINNED_WORKFLOW, other])
        self.assertEqual(rules(findings), [FLOATING_PIN] * 3)
        self.assertIn("actions/cache", findings[0].message)

    def test_repo_check_includes_floating_pins(self) -> None:
        workflows = {**aube_repo(HEALTHY_CI), "pinned.yml": PINNED_WORKFLOW}
        findings = check_repo("r", AUBE_CONFIG, workflows)
        self.assertEqual(rules(findings), [FLOATING_PIN] * 2)


class FleetChecks(unittest.TestCase):
    def test_fleet_repo_without_ruleset_is_flagged(self) -> None:
        findings = check_fleet(["a"], {}, FakeSource())
        self.assertEqual(rules(findings), [UNPROTECTED])

    def test_public_repo_must_not_be_skipped(self) -> None:
        skipped = {"a": {"checks": [], "skip": True, "aube_lock": True}}
        self.assertEqual(rules(check_fleet(["a"], skipped, FakeSource())), [PUBLIC_SKIP])

    def test_private_repo_may_be_skipped(self) -> None:
        skipped = {"a": {"checks": [], "skip": True, "aube_lock": True}}
        self.assertEqual(check_fleet(["a"], skipped, FakeSource(private=["a"])), [])

    def test_each_repo_is_checked_against_its_own_workflows(self) -> None:
        source = FakeSource({"good": aube_repo(HEALTHY_CI), "bad": aube_repo(GUARDED_CI)})
        rulesets = {"good": AUBE_CONFIG, "bad": AUBE_CONFIG}
        findings = check_fleet(["good", "bad"], rulesets, source)
        self.assertEqual([f.repo for f in findings], ["bad"])


class ReportTests(unittest.TestCase):
    def test_summary_counts_findings_by_rule(self) -> None:
        findings = [Finding("a", UNPROTECTED, "x"), Finding("b", UNPROTECTED, "y")]
        self.assertEqual(summary(findings), "2 finding(s): 2 unprotected")

    def test_summary_when_clear(self) -> None:
        self.assertEqual(summary([]), "fleet guard: all clear")

    def test_finding_names_repo_and_rule(self) -> None:
        self.assertEqual(str(Finding("a", UNPROTECTED, "x")), "a: [unprotected] x")


class MainTests(unittest.TestCase):
    def run_main(self, fleet: str, rulesets: str, source: FakeSource) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            fleet_path, rulesets_path = Path(tmp, "repos.yaml"), Path(tmp, "rulesets.yaml")
            fleet_path.write_text(fleet)
            rulesets_path.write_text(rulesets)
            env = {"FLEET_CONFIG": str(fleet_path), "RULESET_CONFIG": str(rulesets_path)}
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ):
                return fleet_guard.main(env, lambda owner: source)

    def test_exit_status_is_zero_when_clear(self) -> None:
        rulesets = "repos:\n  a:\n    checks: [renovate-verify, build]\n"
        status = self.run_main("repos: [a]\n", rulesets, FakeSource({"a": aube_repo(HEALTHY_CI)}))
        self.assertEqual(status, 0)

    def test_exit_status_is_one_with_findings(self) -> None:
        rulesets = "repos:\n  a:\n    checks: [renovate-verify, build]\n"
        status = self.run_main("repos: [a]\n", rulesets, FakeSource({"a": aube_repo(GUARDED_CI)}))
        self.assertEqual(status, 1)


if __name__ == "__main__":
    unittest.main()
