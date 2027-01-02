#!/usr/bin/env python3
"""Behaviour of the repository metadata sync, with GitHub faked."""

import io
import subprocess
import sys
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from repo_metadata import (
    FAILED,
    SKIPPED,
    UNCHANGED,
    UPDATED,
    GitHubCli,
    apply_to_repo,
    main,
    parse_metadata,
    summary_line,
    sync,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
VALID_YAML = """
description: A Numbers Game Solver in TypeScript
homepage: https://www.johnsy.com/countdown/
topics:
  - numbers-game
"""


class FakeGitHub:
    """Serves repos and metadata files by name."""

    def __init__(self, repos, files, forks=()):
        self.repos = repos
        self.files = files
        self.forks = set(forks)
        self.patches = []
        self.topic_puts = []
        self.fail_writes = set()

    def list_syncable_repos(self, owner):
        names = [
            name
            for name, repo in self.repos.items()
            if not repo.get("archived") and name not in self.forks
        ]
        return sorted(names, key=str.lower)

    def fetch_repo(self, full_name):
        return dict(self.repos[full_name.split("/", 1)[1]])

    def fetch_metadata_text(self, full_name):
        return self.files.get(full_name.split("/", 1)[1])

    def patch_repo(self, full_name, changes):
        name = full_name.split("/", 1)[1]
        if name in self.fail_writes:
            raise RuntimeError(
                f"gh api -X PATCH repos/{full_name} --input -: "
                "gh: Resource not accessible by integration (HTTP 403)"
            )
        self.patches.append((full_name, changes))
        repo = dict(self.repos[name])
        repo.update(changes)
        self.repos[name] = repo
        return repo

    def replace_topics(self, full_name, topics):
        self.topic_puts.append((full_name, list(topics)))
        repo = dict(self.repos[full_name.split("/", 1)[1]])
        repo["topics"] = list(topics)
        self.repos[full_name.split("/", 1)[1]] = repo
        return repo


def repo(**overrides):
    base = {
        "description": "A Numbers Game Solver in TypeScript",
        "homepage": "https://www.johnsy.com/countdown/",
        "topics": ["numbers-game"],
        "archived": False,
        "fork": False,
    }
    base.update(overrides)
    return base


class ParseTests(unittest.TestCase):
    def test_github_infra_metadata_file_is_valid(self):
        text = (REPO_ROOT / ".github" / "repo-metadata.yaml").read_text()
        parsed = parse_metadata(text, "github-infra")
        self.assertTrue(parsed["homepage"].startswith("https://"))
        self.assertTrue(parsed["topics"])

    def test_parse_reads_description_homepage_and_topics(self):
        self.assertEqual(
            parse_metadata(VALID_YAML, "countdown"),
            {
                "description": "A Numbers Game Solver in TypeScript",
                "homepage": "https://www.johnsy.com/countdown/",
                "topics": ["numbers-game"],
            },
        )

    def test_invalid_yaml_is_an_error(self):
        with self.assertRaises(SystemExit) as raised:
            parse_metadata(":\n  -", "broken")
        self.assertIn("invalid YAML", str(raised.exception))

    def test_missing_key_is_an_error(self):
        with self.assertRaises(SystemExit) as raised:
            parse_metadata("description: only\n", "partial")
        self.assertIn("homepage", str(raised.exception))

    def test_http_homepage_is_an_error(self):
        with self.assertRaises(SystemExit) as raised:
            parse_metadata(
                "description: x\nhomepage: http://example.com\ntopics: []\n",
                "insecure",
            )
        self.assertIn("https://", str(raised.exception))


class ApplyToRepoTests(unittest.TestCase):
    def test_matching_repo_is_left_alone(self):
        github = FakeGitHub({"countdown": repo()}, {"countdown": VALID_YAML})
        outcome = apply_to_repo(github, "o/countdown", dry_run=False)
        self.assertEqual(outcome.kind, UNCHANGED)
        self.assertEqual(github.patches, [])
        self.assertEqual(github.topic_puts, [])

    def test_topic_order_does_not_count_as_a_difference(self):
        yaml_text = (
            "description: A Numbers Game Solver in TypeScript\n"
            "homepage: https://www.johnsy.com/countdown/\n"
            "topics:\n"
            "  - numbers-game\n"
            "  - typescript\n"
        )
        github = FakeGitHub(
            {"countdown": repo(topics=["typescript", "numbers-game"])},
            {"countdown": yaml_text},
        )
        outcome = apply_to_repo(github, "o/countdown", dry_run=False)
        self.assertEqual(outcome.kind, UNCHANGED)
        self.assertEqual(github.topic_puts, [])

    def test_missing_yaml_is_skipped_with_a_warning(self):
        github = FakeGitHub({"countdown": repo()}, {})
        outcome = apply_to_repo(github, "o/countdown", dry_run=False)
        self.assertEqual(outcome.kind, SKIPPED)
        self.assertIn("no .github/repo-metadata.yaml", outcome.message)

    def test_invalid_yaml_fails(self):
        github = FakeGitHub({"countdown": repo()}, {"countdown": ":\n  -"})
        outcome = apply_to_repo(github, "o/countdown", dry_run=False)
        self.assertEqual(outcome.kind, FAILED)
        self.assertIn("invalid YAML", outcome.message)

    def test_differing_fields_are_patched(self):
        github = FakeGitHub(
            {
                "countdown": repo(
                    description="old",
                    homepage="https://example.com",
                    topics=["old"],
                )
            },
            {"countdown": VALID_YAML},
        )
        outcome = apply_to_repo(github, "o/countdown", dry_run=False)
        self.assertEqual(outcome.kind, UPDATED)
        self.assertEqual(
            github.patches,
            [
                (
                    "o/countdown",
                    {
                        "description": "A Numbers Game Solver in TypeScript",
                        "homepage": "https://www.johnsy.com/countdown/",
                    },
                )
            ],
        )
        self.assertEqual(github.topic_puts, [("o/countdown", ["numbers-game"])])

    def test_dry_run_reports_without_writing(self):
        github = FakeGitHub(
            {"countdown": repo(description="old")},
            {"countdown": VALID_YAML},
        )
        outcome = apply_to_repo(github, "o/countdown", dry_run=True)
        self.assertEqual(outcome.kind, UPDATED)
        self.assertTrue(outcome.message.startswith("would set"))
        self.assertEqual(github.patches, [])
        self.assertEqual(github.topic_puts, [])


class SyncTests(unittest.TestCase):
    def run_sync(self, github, dry_run=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            counts = sync(github, "o", dry_run)
        return counts, out.getvalue(), err.getvalue()

    def test_skips_forks_and_counts_each_outcome(self):
        github = FakeGitHub(
            {
                "keep": repo(),
                "change": repo(description="old"),
                "missing": repo(),
                "broken": repo(),
                "forked": repo(),
            },
            {
                "keep": VALID_YAML,
                "change": VALID_YAML,
                "broken": ":\n  -",
            },
            forks={"forked"},
        )
        counts, out, err = self.run_sync(github)
        self.assertEqual(
            counts,
            Counter({UNCHANGED: 1, UPDATED: 1, SKIPPED: 1, FAILED: 1}),
        )
        self.assertIn("Checking 4 syncable repositories under o…", out)
        self.assertIn(
            "done: 1 updated, 1 already correct, 1 missing YAML, 1 not applied",
            out,
        )
        self.assertIn("warning: o/missing has no .github/repo-metadata.yaml", err)
        self.assertIn("warning: invalid YAML in o/broken:", err)

    def test_write_failure_does_not_stop_later_repos(self):
        github = FakeGitHub(
            {
                "broken-write": repo(homepage=""),
                "later": repo(description="old"),
            },
            {
                "broken-write": VALID_YAML,
                "later": VALID_YAML,
            },
        )
        github.fail_writes = {"broken-write"}
        counts, out, err = self.run_sync(github)
        self.assertEqual(counts, Counter({FAILED: 1, UPDATED: 1}))
        self.assertEqual(
            github.patches,
            [("o/later", {"description": "A Numbers Game Solver in TypeScript"})],
        )
        self.assertIn("HTTP 403", err)
        self.assertIn(
            "done: 1 updated, 0 already correct, 0 missing YAML, 1 not applied",
            out,
        )

    def test_summary_line_defaults_missing_counts_to_zero(self):
        self.assertEqual(
            summary_line(Counter()),
            "done: 0 updated, 0 already correct, 0 missing YAML, 0 not applied",
        )


class GitHubCliErrorTests(unittest.TestCase):
    def test_failed_write_includes_github_response(self):
        failed = subprocess.CompletedProcess(
            args=["gh"],
            returncode=1,
            stdout='{"message":"Resource not accessible by integration"}',
            stderr="gh: Resource not accessible by integration (HTTP 403)\n",
        )
        with patch("repo_metadata.subprocess.run", return_value=failed):
            with self.assertRaises(RuntimeError) as raised:
                GitHubCli().patch_repo(
                    "o/totes-awks",
                    {"homepage": "https://github.com/o/totes-awks"},
                )
        self.assertIn("HTTP 403", str(raised.exception))
        self.assertIn("Resource not accessible by integration", str(raised.exception))

    def test_main_prints_github_error_without_traceback(self):
        err = io.StringIO()
        with patch("repo_metadata.GitHubCli") as cli:
            cli.return_value.list_syncable_repos.side_effect = RuntimeError(
                "gh api -X PATCH repos/o/totes-awks --input -: "
                "gh: Resource not accessible by integration (HTTP 403)"
            )
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = main({"REPO_METADATA_OWNER": "o"})
        self.assertEqual(code, 1)
        self.assertIn("HTTP 403", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
