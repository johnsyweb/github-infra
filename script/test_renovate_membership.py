#!/usr/bin/env python3
"""Behaviour of Mend Renovate membership sync, with GitHub faked."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from renovate_membership import extras, parse_fleet, sync

REPO_ROOT = Path(__file__).resolve().parent.parent
FLEET_YAML = REPO_ROOT / "renovate" / "repos.yaml"


class FakeGitHub:
    def __init__(self, repos, installed=()):
        self.ids = {name: index + 1 for index, name in enumerate(sorted(repos))}
        self.installed = set(installed)
        self.added = []
        self.removed = []

    def list_owner_repos(self, owner):
        return sorted(self.ids, key=str.lower)

    def repo_id(self, owner, name):
        return self.ids[name]

    def add_to_installation(self, installation_id, repo_id):
        self.added.append(repo_id)
        self.installed.add(repo_id)

    def remove_from_installation(self, installation_id, repo_id):
        if repo_id not in self.installed:
            return False
        self.removed.append(repo_id)
        self.installed.remove(repo_id)
        return True


def write_fleet(text):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
        fh.write(text)
    return Path(fh.name)


class ParseTests(unittest.TestCase):
    def test_fleet_yaml_has_installation_and_repos(self):
        installation_id, repos = parse_fleet(FLEET_YAML)
        self.assertTrue(installation_id.isdigit())
        self.assertIn("ambassy", repos)

    def test_missing_installation_id_is_an_error(self):
        path = write_fleet("repos:\n  - ambassy\n")
        try:
            with self.assertRaises(SystemExit) as raised:
                parse_fleet(path)
            self.assertIn("installation_id", str(raised.exception))
        finally:
            path.unlink()


class PlanTests(unittest.TestCase):
    def test_extras_are_owner_repos_missing_from_the_desired_list(self):
        self.assertEqual(extras(["a", "b"], ["a", "b", "c"]), ["c"])


class SyncTests(unittest.TestCase):
    def run_sync(self, github, desired, installation_id="9"):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            sync(github, "o", installation_id, desired)
        return out.getvalue(), err.getvalue()

    def test_adds_desired_repos_and_removes_extras(self):
        github = FakeGitHub(["keep", "add", "drop"], installed=[2, 3])
        out, _ = self.run_sync(github, ["add", "keep"])
        self.assertEqual(github.installed, {1, 3})
        self.assertIn("ensure: add", out)
        self.assertIn("ensure: keep", out)
        self.assertIn("remove: drop", out)

    def test_repo_already_off_the_installation_is_left_alone(self):
        github = FakeGitHub(["keep", "other"], installed=[1])
        out, _ = self.run_sync(github, ["keep"])
        self.assertEqual(github.removed, [])
        self.assertNotIn("remove: other", out)

    def test_installation_id_zero_skips_without_touching_github(self):
        github = FakeGitHub(["keep"])
        out, _ = self.run_sync(github, ["keep"], installation_id="0")
        self.assertEqual(github.added, [])
        self.assertIn("Skipping sync", out)

    def test_empty_desired_list_is_an_error(self):
        with self.assertRaises(SystemExit):
            sync(FakeGitHub(["keep"]), "o", "9", [])


if __name__ == "__main__":
    unittest.main()
