# github-infra

Declarative GitHub account wiring for `johnsyweb`.

[![test](https://github.com/johnsyweb/github-infra/actions/workflows/test.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/test.yml)

It keeps Renovate membership, merge-gate rulesets, and default repository settings in git, so those controls are not edited in the Mend UI or per-repo clicks. Shared Renovate config lives in [johnsyweb/renovate-config](https://github.com/johnsyweb/renovate-config).

## Getting started

Edit the YAML, merge to `main`, and confirm the matching sync workflow is green:

| Change                        | File                                               | Workflow                |
| ----------------------------- | -------------------------------------------------- | ----------------------- |
| Mend repository access        | [`renovate/repos.yaml`](renovate/repos.yaml)       | **sync-renovate-repos** |
| Required CI checks            | [`renovate/rulesets.yaml`](renovate/rulesets.yaml) | **sync-ci-rulesets**    |
| Account-wide repo defaults    | [`settings/repos.yaml`](settings/repos.yaml)       | **sync-repo-settings**  |
| Description, homepage, topics | each repo's `.github/repo-metadata.yaml`           | **sync-repo-metadata**  |

Keep `repos:` in `renovate/repos.yaml` alphabetical. The membership sync adds missing repos and removes extras. [`settings/repos.yaml`](settings/repos.yaml) applies `delete_branch_on_merge`, `allow_update_branch`, and `allow_auto_merge` to every non-archived repository; private repos skip unsupported auto-merge. **sync-repo-metadata** reads `.github/repo-metadata.yaml` from each non-fork, non-archived repository and writes description, homepage, and topics. Missing YAML is a warning; invalid YAML fails the job.

Aube consumers must require `renovate-verify` plus every CI job that actually runs. GitHub treats a skipped required check as passing, so a ruleset that names only `build` still merges when `lint` fails and `build` is skipped. Each of those repos also needs a `renovate-verify` job on ordinary pull requests; aube-lock publishes that name only on `renovate/**`. Repos with no aube lockfile set `aube_lock: false` and omit `renovate-verify`; this repo requires `test`. Private repos that cannot use rulesets set `skip: true`.

Rulesets target each repository's default branch (`~DEFAULT_BRANCH`), and required checks must be up to date with it. Write deploy keys can bypass the ruleset; `GITHUB_TOKEN` cannot. If `bypass_actors` is omitted, sync still applies the DeployKey bypass.

## Help

[GitHub Issues](https://github.com/johnsyweb/github-infra/issues). Preset and aube-lock behaviour: [johnsyweb/renovate-config](https://github.com/johnsyweb/renovate-config).

## Maintainers

[johnsyweb](https://github.com/johnsyweb) (Pete Johns).

## Development status

Maintained. Covers Renovate membership, fleet CI rulesets, default repo settings, repository metadata, fleet-guard, the weekly Slack digest, and the weekly CCMenu artifact.

## Local development

This project uses [mise](https://mise.jdx.dev/) for the Python version and tasks. Install mise, then:

```bash
mise trust
mise run bootstrap
gh auth login
```

| Task                                                 | Description                                   |
| ---------------------------------------------------- | --------------------------------------------- |
| `mise run bootstrap`                                 | Install Python dependencies                   |
| `mise run test`                                      | Run the unit tests                            |
| `mise run fleet-guard`                               | Check fleet workflows against the merge gates |
| `mise run sync-renovate-repos`                       | Sync Mend Renovate repository membership      |
| `mise run sync-ci-rulesets`                          | Sync `require-ci-clean-build` rulesets        |
| `DRY_RUN=1 mise run sync-repo-settings`              | Preview default repository settings           |
| `DRY_RUN=1 mise run sync-repo-metadata`              | Preview description, homepage, and topics     |
| `DIGEST_DRY_RUN=1 mise run weekly-open-items-digest` | Print the weekly digest without posting       |
| `mise run generate-ccmenu-pipelines`                 | Generate `pipelines.json`                     |

CI syncs mint a one-hour token from the fleet admin App. Local syncs use your `gh` login.

**fleet-guard** reads each fleet repo’s workflows and fails when a required job is skipped on Renovate pull requests or after a needed job fails; a required check is not produced by any job; a repo pins an old aube-lock, one that still takes `status_check_names` (copies of required checks) or `ci_workflows` (CI started with `workflow_dispatch`, which isn’t linked to the pull request), instead of approving the pull request’s own CI after a lockfile commit; an aube repo has no `renovate-verify` twin; an action is pinned with a floating comment such as `# v6`, or a fleet repo is missing a ruleset entry. It runs Mondays 09:00 Australia/Sydney and on pull requests that touch `renovate/`, `requirements.txt`, `mise.toml`, or the guard itself.

First-time account setup:

1. Install [Mend Renovate](https://github.com/apps/renovate) on selected repositories.
2. Put the installation id from `https://github.com/settings/installations/<id>` in `renovate/repos.yaml`. `GET /user/installations` rejects a normal `gh` token.
3. Run `./script/setup-fleet-admin-app` to create the App (Administration write, installation repository access write, Contents read, Metadata read), install it on all repositories, and store `FLEET_ADMIN_APP_CLIENT_ID` and `FLEET_ADMIN_APP_PRIVATE_KEY`. Contents read is required so **sync-repo-metadata** can fetch each repo's `.github/repo-metadata.yaml`.
4. Run `./script/setup-weekly-open-items-digest` to store the read-only digest App credentials and `SLACK_WEBHOOK_URL`.

To add a fleet repo: land its Renovate config (and aube-lock when it uses aube), list it in `renovate/repos.yaml`, add a `renovate/rulesets.yaml` entry, then merge. This repo extends the shared preset from [`.github/renovate.json`](.github/renovate.json).

Out of scope: OpenTofu/Terraform state, creating the Mend App, and per-repo aube-lock GitHub Apps.

## Contributing

Open a pull request that updates the YAML (and this README when the checklist changes). Use Conventional Commits. After merge, confirm the sync workflows succeeded.

## Releasing

There is no versioned release. Merging to `main` runs the matching sync workflow when its paths change. **sync-repo-settings** and **sync-repo-metadata** also run Mondays 10:00 Australia/Sydney. Manual runs use **Actions → … → Run workflow**.

## Observability

Every Saturday at 09:00 Australia/Sydney, **weekly-open-items-digest** posts open pull requests and issues for every `johnsyweb` repository to Slack. At 09:30, **generate-ccmenu-pipelines** uploads a [CCMenu](https://ccmenu.org/) `pipelines.json` of active default-branch workflows. Both use the read-only digest App. Dry-run or download commands are under Local development; smoke-test with **Actions → … → Run workflow**.

## License

[MIT](LICENSE)
