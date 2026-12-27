#!/usr/bin/env python3
"""PUT payload for require-ci-clean-build must keep a DeployKey bypass."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_rulesets import missing_verify_gate, parse_rulesets, ruleset_body

REPO_ROOT = Path(__file__).resolve().parent.parent
FLEET_YAML = REPO_ROOT / "renovate" / "rulesets.yaml"


class RulesetBodyTests(unittest.TestCase):
    def test_fleet_yaml_payload_includes_deploy_key_bypass(self) -> None:
        plan = parse_rulesets(FLEET_YAML)
        cfg = plan["repos"]["agent-skills"]
        body = ruleset_body(plan, cfg["checks"])
        self.assertEqual(
            body["bypass_actors"],
            [
                {
                    "actor_id": None,
                    "actor_type": "DeployKey",
                    "bypass_mode": "always",
                }
            ],
        )
        self.assertEqual(
            [
                c["context"]
                for c in body["rules"][0]["parameters"]["required_status_checks"]
            ],
            ["renovate-verify", "build"],
        )
        self.assertEqual(body["name"], "require-ci-clean-build")
        self.assertEqual(
            body["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"]
        )
        self.assertTrue(
            body["rules"][0]["parameters"]["strict_required_status_checks_policy"]
        )

    def test_named_target_branch_is_a_full_ref(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write("target_branch: main\nrepos: {}\n")
            path = Path(fh.name)
        try:
            body = ruleset_body(parse_rulesets(path), [])
            self.assertEqual(
                body["conditions"]["ref_name"]["include"], ["refs/heads/main"]
            )
        finally:
            path.unlink()

    def test_omitted_target_branch_defaults_to_each_default_branch(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write("repos: {}\n")
            path = Path(fh.name)
        try:
            body = ruleset_body(parse_rulesets(path), [])
            self.assertEqual(
                body["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"]
            )
        finally:
            path.unlink()

    def test_omitted_bypass_actors_default_to_deploy_key(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write(
                "ruleset_name: require-ci-clean-build\n"
                "target_branch: main\n"
                "repos:\n"
                "  example:\n"
                "    checks:\n"
                "      - renovate-verify\n"
                "      - build\n"
            )
            path = Path(fh.name)
        try:
            plan = parse_rulesets(path)
            body = ruleset_body(plan, plan["repos"]["example"]["checks"])
            self.assertEqual(
                body["bypass_actors"][0]["actor_type"],
                "DeployKey",
            )
            self.assertEqual(body["bypass_actors"][0]["bypass_mode"], "always")
        finally:
            path.unlink()

    def test_yaml_bypass_actors_are_parsed(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            fh.write(
                "ruleset_name: require-ci-clean-build\n"
                "target_branch: main\n"
                "bypass_actors:\n"
                "  - actor_type: DeployKey\n"
                "    bypass_mode: pull_request\n"
                "repos:\n"
                "  example:\n"
                "    checks:\n"
                "      - renovate-verify\n"
            )
            path = Path(fh.name)
        try:
            plan = parse_rulesets(path)
            self.assertEqual(plan["bypass_actors"][0]["bypass_mode"], "pull_request")
        finally:
            path.unlink()

    def test_progression_keeps_required_check_names(self) -> None:
        plan = parse_rulesets(FLEET_YAML)
        checks = plan["repos"]["progression"]["checks"]
        body = ruleset_body(plan, checks)
        self.assertEqual(
            [
                c["context"]
                for c in body["rules"][0]["parameters"]["required_status_checks"]
            ],
            ["renovate-verify", "build", "lint-test", "lighthouse"],
        )

    def test_aube_repo_without_renovate_verify_is_flagged(self) -> None:
        cfg = {"checks": ["build"], "skip": False, "aube_lock": True}
        self.assertTrue(missing_verify_gate(cfg))

    def test_aube_repo_with_renovate_verify_is_accepted(self) -> None:
        cfg = {"checks": ["renovate-verify", "build"], "skip": False, "aube_lock": True}
        self.assertFalse(missing_verify_gate(cfg))

    def test_non_aube_repo_may_omit_renovate_verify(self) -> None:
        plan = parse_rulesets(FLEET_YAML)
        cfg = plan["repos"]["python_sparse_list"]
        self.assertEqual(cfg["checks"], ["ci"])
        self.assertFalse(missing_verify_gate(cfg))

    def test_github_infra_requires_its_test_job(self) -> None:
        plan = parse_rulesets(FLEET_YAML)
        cfg = plan["repos"]["github-infra"]
        self.assertEqual(cfg["checks"], ["test"])
        self.assertFalse(cfg["aube_lock"])
        self.assertFalse(missing_verify_gate(cfg))

    def test_every_fleet_repo_passes_the_gate_rule(self) -> None:
        plan = parse_rulesets(FLEET_YAML)
        for name, cfg in plan["repos"].items():
            if not cfg["skip"]:
                self.assertFalse(missing_verify_gate(cfg), name)


if __name__ == "__main__":
    unittest.main()
