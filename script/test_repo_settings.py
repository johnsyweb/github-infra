#!/usr/bin/env python3
"""Behaviour of the repository settings sync, with GitHub faked."""

import io
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from repo_settings import (
    FAILED,
    MANAGED_SETTINGS,
    UNCHANGED,
    UNSUPPORTED,
    UPDATED,
    apply_to_repo,
    describe,
    differences,
    parse_bool,
    parse_settings,
    silently_ignored,
    summary_line,
    sync,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIRED = {key: True for key in MANAGED_SETTINGS}


class FakeGitHub:
    """Serves repos by name; a patch applies unless the setting is in `ignores`."""

    def __init__(self, repos, ignores=()):
        self.repos = repos
        self.ignores = set(ignores)
        self.patches = []

    def list_active_repos(self, owner):
        return sorted(self.repos)

    def fetch_repo(self, full_name):
        return dict(self.repos[full_name.split("/", 1)[1]])

    def patch_repo(self, full_name, changes):
        self.patches.append((full_name, changes))
        repo = dict(self.repos[full_name.split("/", 1)[1]])
        repo.update({k: v for k, v in changes.items() if k not in self.ignores})
        return repo


def repo(**overrides):
    base = {key: True for key in MANAGED_SETTINGS}
    base.update(overrides)
    return base


def write_settings(text):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
        fh.write(text)
    return Path(fh.name)


class ParseTests(unittest.TestCase):
    def test_parse_bool_accepts_truthy_and_falsy_words(self):
        self.assertTrue(parse_bool("k", " Yes "))
        self.assertFalse(parse_bool("k", "0"))

    def test_parse_bool_rejects_anything_else(self):
        with self.assertRaises(SystemExit):
            parse_bool("k", "maybe")

    def test_fleet_settings_file_sets_every_managed_key(self):
        desired = parse_settings(REPO_ROOT / "settings" / "repos.yaml")
        self.assertEqual(set(desired), set(MANAGED_SETTINGS))

    def test_comments_and_unmanaged_keys_are_ignored(self):
        path = write_settings(
            "# heading\n"
            "delete_branch_on_merge: true # trailing\n"
            "allow_update_branch: false\n"
            "allow_auto_merge: yes\n"
            "description: ignored\n"
        )
        try:
            self.assertEqual(
                parse_settings(path),
                {
                    "delete_branch_on_merge": True,
                    "allow_update_branch": False,
                    "allow_auto_merge": True,
                },
            )
        finally:
            path.unlink()

    def test_missing_key_is_an_error(self):
        path = write_settings("delete_branch_on_merge: true\n")
        try:
            with self.assertRaises(SystemExit) as raised:
                parse_settings(path)
            self.assertIn("allow_update_branch", str(raised.exception))
        finally:
            path.unlink()


class DifferenceTests(unittest.TestCase):
    def test_only_differing_keys_are_reported(self):
        current = {"a": True, "b": False}
        self.assertEqual(differences(current, {"a": True, "b": True}), {"b": True})

    def test_describe_lists_new_and_old_values(self):
        self.assertEqual(
            describe({"b": True}, {"a": True, "b": False}), "b=True (was False)"
        )

    def test_silently_ignored_lists_unapplied_keys(self):
        self.assertEqual(
            silently_ignored({"a": True, "b": True}, {"a": True, "b": False}), ["b"]
        )


class ApplyToRepoTests(unittest.TestCase):
    def test_correct_repo_is_left_alone(self):
        github = FakeGitHub({"r": repo()})
        outcome = apply_to_repo(github, "o/r", DESIRED, dry_run=False)
        self.assertEqual(outcome.kind, UNCHANGED)
        self.assertEqual(github.patches, [])

    def test_differing_repo_is_patched_with_only_the_differences(self):
        github = FakeGitHub({"r": repo(allow_auto_merge=False)})
        outcome = apply_to_repo(github, "o/r", DESIRED, dry_run=False)
        self.assertEqual(outcome.kind, UPDATED)
        self.assertEqual(github.patches, [("o/r", {"allow_auto_merge": True})])
        self.assertIn("allow_auto_merge=True (was False)", outcome.message)

    def test_dry_run_reports_without_patching(self):
        github = FakeGitHub({"r": repo(allow_auto_merge=False)})
        outcome = apply_to_repo(github, "o/r", DESIRED, dry_run=True)
        self.assertEqual(outcome.kind, UPDATED)
        self.assertTrue(outcome.message.startswith("would set"))
        self.assertEqual(github.patches, [])

    def test_private_repo_that_ignores_a_setting_is_unsupported(self):
        github = FakeGitHub(
            {"r": repo(allow_auto_merge=False, private=True)},
            ignores={"allow_auto_merge"},
        )
        outcome = apply_to_repo(github, "o/r", DESIRED, dry_run=False)
        self.assertEqual(outcome.kind, UNSUPPORTED)
        self.assertIn("private repo o/r", outcome.message)

    def test_public_repo_that_ignores_a_setting_fails(self):
        github = FakeGitHub(
            {"r": repo(allow_auto_merge=False)}, ignores={"allow_auto_merge"}
        )
        outcome = apply_to_repo(github, "o/r", DESIRED, dry_run=False)
        self.assertEqual(outcome.kind, FAILED)
        self.assertEqual(outcome.message, "o/r: GitHub ignored allow_auto_merge")


class SyncTests(unittest.TestCase):
    def run_sync(self, github, dry_run=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            counts = sync(github, "o", DESIRED, dry_run)
        return counts, out.getvalue(), err.getvalue()

    def test_counts_each_outcome_and_prints_the_summary(self):
        github = FakeGitHub(
            {
                "a": repo(),
                "b": repo(allow_update_branch=False),
                "c": repo(allow_auto_merge=False, private=True),
                "d": repo(allow_auto_merge=False),
            },
            ignores={"allow_auto_merge"},
        )
        counts, out, err = self.run_sync(github)
        self.assertEqual(
            counts, Counter({UNCHANGED: 1, UPDATED: 1, UNSUPPORTED: 1, FAILED: 1})
        )
        self.assertIn("Checking 4 non-archived repositories under o…", out)
        self.assertIn(
            "done: 1 updated, 1 already correct, 1 unsupported on private repos, "
            "1 not applied",
            out,
        )
        self.assertIn("warning: o/d: GitHub ignored allow_auto_merge", err)

    def test_summary_line_defaults_missing_counts_to_zero(self):
        self.assertEqual(
            summary_line(Counter()),
            "done: 0 updated, 0 already correct, "
            "0 unsupported on private repos, 0 not applied",
        )


if __name__ == "__main__":
    unittest.main()
