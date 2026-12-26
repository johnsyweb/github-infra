# github-infra

Declarative GitHub account wiring for johnsyweb. It manages **which repositories** the [Mend Renovate](https://github.com/apps/renovate) app can access, the **branch rulesets** those aube + mise repos need so dependency PRs automerge only after CI (including aube-lock) is green, **default repo settings** (e.g. auto-delete head branches) across the personal account, a **Saturday morning Slack digest** of every open pull request and issue under the personal account (GitHub’s built-in reminders only cover organisations), and a **weekly CCMenu `pipelines.json` artifact** listing active Actions workflows on each repo’s default branch.

Keeps fleet membership and merge gates in git instead of the Mend UI / per-repo clicks. Shared Renovate *config* and the no-App aube-lock workflow live in [johnsyweb/renovate-config](https://github.com/johnsyweb/renovate-config).

[![sync-renovate-repos](https://github.com/johnsyweb/github-infra/actions/workflows/sync-renovate-repos.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/sync-renovate-repos.yml)
[![sync-ci-rulesets](https://github.com/johnsyweb/github-infra/actions/workflows/sync-ci-rulesets.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/sync-ci-rulesets.yml)
[![sync-repo-settings](https://github.com/johnsyweb/github-infra/actions/workflows/sync-repo-settings.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/sync-repo-settings.yml)
[![weekly-open-items-digest](https://github.com/johnsyweb/github-infra/actions/workflows/weekly-open-items-digest.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/weekly-open-items-digest.yml)
[![fleet-guard](https://github.com/johnsyweb/github-infra/actions/workflows/fleet-guard.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/fleet-guard.yml)
[![generate-ccmenu-pipelines](https://github.com/johnsyweb/github-infra/actions/workflows/generate-ccmenu-pipelines.yml/badge.svg)](https://github.com/johnsyweb/github-infra/actions/workflows/generate-ccmenu-pipelines.yml)

## Getting started

### Renovate app membership

Edit [`renovate/repos.yaml`](renovate/repos.yaml) so `repos:` lists every repository the Mend app should access (sorted alphabetically), then merge to `main` (or run **sync-renovate-repos** via `workflow_dispatch`). The workflow adds missing repos and removes extras.

```yaml
installation_id: 167440087
repos:
  - agent-skills
  - ambassy
  - crashcourse
  - eventuate
  - foretoken
  - parkrun-by-lga
  - progression
  - tampermonkey-parkrun
```

### CI rulesets (automerge gates)

Edit [`renovate/rulesets.yaml`](renovate/rulesets.yaml) so each public fleet repo lists the Check Run names that must be green before merge. Always include `renovate-verify` (from aube-lock). Consumer CI job names must match that repo’s workflow / `status_check_names`. Require every job that actually runs: GitHub treats a skipped required check as passing, so a ruleset that names only `build` still merges when `lint` fails and `build` is skipped.

```yaml
ruleset_name: require-ci-clean-build
target_branch: main
bypass_actors:
  - actor_type: DeployKey
    bypass_mode: always
repos:
  crashcourse:
    checks:
      - renovate-verify
      - lint
      - typecheck
      - format-check
      - test
      - build
  parkrun-by-lga:
    skip: true # private; rulesets need GitHub Pro
```

Repos with no aube lockfile (for example pure Python) set `aube_lock: false` and omit `renovate-verify`; they still need at least one required check, otherwise auto-merge would merge immediately.

Each aube consumer must also define a CI job named `renovate-verify` on **non-**`renovate/**` pull requests (after lint/test/build). aube-lock only publishes that check on Renovate branches; without the CI twin, ordinary PRs never satisfy the ruleset and cannot auto-merge.

`github-actions[bot]` / `GITHUB_TOKEN` cannot bypass this ruleset on a user-owned account (GitHub returns HTTP 422). Write **deploy keys** can: semantic-release pushes changelog commits to `main` over SSH. Keep a single write key titled `semantic-release` (secret `RELEASE_DEPLOY_KEY`); every write key inherits the bypass. If `bypass_actors` is omitted from the YAML, sync still applies that DeployKey bypass so a later run cannot wipe it back to an empty list.

Merge (or run **sync-ci-rulesets**) to create or update the `require-ci-clean-build` ruleset on each repo. Together with `platformAutomerge: true` in [renovate-config](https://github.com/johnsyweb/renovate-config), Renovate enables GitHub auto-merge on open PRs and GitHub merges once those required checks pass. Required checks use `strict_required_status_checks_policy`, so a pull request must be up to date with `main` before it can merge.

### Fleet guard (workflow drift)

GitHub treats a *skipped* required check as passing, so auto-merge can fire if a required job does not run: on Renovate pull requests, or because a needed job failed and the required job was skipped. **fleet-guard** reads each fleet repo’s workflows (Mondays 09:00 Australia/Sydney, and on pull requests that touch `renovate/`) and fails when:

- `skipped-on-renovate`: a required job, or a job it `needs`, has an `if:` that mentions Renovate (only the `renovate-verify` twin may).
- `skipped-when-needed-fails`: a required job `needs` another job that is not itself required, and does not run with `always()`. If the needed job fails, GitHub skips the required job and treats that skip as passing.
- `unpublished-check`: a required check is neither a job nor an aube-lock `status_check_names` entry.
- `missing-verify-twin`: an aube repo has no `renovate-verify` job for ordinary pull requests.
- `floating-action-pin`: an action is pinned by digest with a floating comment such as `# v6`. When that tag moves Renovate sees only a digest change with no release date, so `minimumReleaseAge` never passes and the PR sits on a pending `renovate/stability-days` status. Use the full tag (`# v6.1.0`); the preset's `helpers:pinGitHubActionDigestsToSemver` rewrites them on the next update.
- `unprotected` / `public-repo-skipped`: a repo in `renovate/repos.yaml` has no ruleset entry, or is public but marked `skip`.

It only reads, using the same GitHub App as the digest (**Contents: Read** and **Metadata: Read**). Locally: `python3 script/fleet_guard.py` (uses your `gh` login). It cannot follow reusable workflows or computed job names; matrix names (`${{ … }}`) match any value.

First-time account setup (Mend install, `installation_id`, fleet admin App) is under [Local development](#local-development).

### Default repository settings

[`settings/repos.yaml`](settings/repos.yaml) holds account-wide defaults applied to every non-archived repository under `johnsyweb` (including new ones, via a Monday morning sync):

```yaml
delete_branch_on_merge: true
allow_update_branch: true   # always suggest "Update branch" when the base has moved on
allow_auto_merge: true      # lets Renovate enable GitHub auto-merge on PRs
```

`allow_auto_merge` is what [renovate-config](https://github.com/johnsyweb/renovate-config)’s `platformAutomerge: true` relies on, so it must be on for every repo Renovate manages. If GitHub silently ignores a setting on a public repo, the sync prints a warning and exits non-zero. On a private repo that is expected (auto-merge needs a paid plan for private repos), so it is reported as skipped and does not fail the run.

Edit the file and merge (or run **sync-repo-settings**). The logic lives in [`script/repo_settings.py`](script/repo_settings.py), with tests in `script/test_repo_settings.py`; `script/sync-repo-settings` only resolves the token. Locally:

```bash
./script/sync-repo-settings
DRY_RUN=1 ./script/sync-repo-settings   # print planned PATCHes only
```

### Weekly Slack digest (personal repos)

Every Saturday at 09:00 Australia/Sydney, **weekly-open-items-digest** lists open pull requests and issues for every repository under `johnsyweb` (any author), grouped by repo, and posts them to Slack via an Incoming Webhook.

Authentication is a **dedicated GitHub App** (Issues / Pull requests / Actions / Contents / Metadata: read-only, installed on all personal repositories). The workflow mints a short-lived installation token with [`actions/create-github-app-token`](https://github.com/actions/create-github-app-token). The script lists the installation’s repositories and fetches open items per repo (App tokens cannot use Search with `user:` / `--owner`). The same App (with **Actions: Read**) powers **generate-ccmenu-pipelines**.

One-time App + Slack wiring:

```bash
./script/setup-weekly-open-items-digest
```

That stores:

| Name | Kind | Purpose |
| --- | --- | --- |
| `OPEN_ITEMS_DIGEST_APP_CLIENT_ID` | Actions variable | GitHub App client ID |
| `OPEN_ITEMS_DIGEST_APP_PRIVATE_KEY` | Actions secret | App private key (`.pem`) |
| `SLACK_WEBHOOK_URL` | Actions secret | Slack Incoming Webhook |

Dry-run locally (uses your logged-in `gh`):

```bash
DIGEST_DRY_RUN=1 ./script/weekly-open-items-digest
```

After merge, smoke-test with **Actions → weekly-open-items-digest → Run workflow**.

### Weekly CCMenu pipelines.json

Every Saturday at 09:30 Australia/Sydney (and on demand), **generate-ccmenu-pipelines** lists every **active** GitHub Actions workflow that has **at least one run on the default branch** of each non-archived `johnsyweb` repository and uploads a [CCMenu](https://ccmenu.org/)-compatible `pipelines.json` as a workflow artifact (90-day retention). Workflows that only run elsewhere (e.g. aube-lock on Renovate branches) are omitted so CCMenu does not show empty status. CCMenu still polls GitHub for build status; this file is only the importable feed list.

Uses the same GitHub App as the Slack digest (**Actions: Read** required). Locally:

```bash
./script/generate-ccmenu-pipelines
PIPELINES_JSON=/tmp/pipelines.json ./script/generate-ccmenu-pipelines
```

Download the artifact from **Actions → generate-ccmenu-pipelines →** (run) **→ Artifacts**, then import into CCMenu. Smoke-test with **Actions → generate-ccmenu-pipelines → Run workflow**.

## Help

[GitHub Issues](https://github.com/johnsyweb/github-infra/issues). Preset and aube-lock behaviour: [johnsyweb/renovate-config](https://github.com/johnsyweb/renovate-config).

## Maintainers

[johnsyweb](https://github.com/johnsyweb) (Pete Johns).

## Development status

Maintained. Renovate membership, CI rulesets for the aube + mise fleet, account-wide repo settings, a weekly guard that fleet workflows honour those gates, the weekly personal-repo open-items Slack digest, and the weekly CCMenu pipelines artifact.

## Local development

Requires `gh`, `python3`, PyYAML (`pip install -r requirements.txt`), and a logged-in `gh` (CI uses the fleet admin GitHub App instead):

```bash
pip install -r requirements.txt
gh auth login
python3 -m unittest discover -s script -p 'test_*.py'
python3 script/fleet_guard.py
./script/sync-renovate-repos
./script/sync-ci-rulesets
./script/sync-repo-settings
DIGEST_DRY_RUN=1 ./script/weekly-open-items-digest   # uses gh auth; App token only needed in CI
./script/generate-ccmenu-pipelines                   # writes ./pipelines.json
```

### One-time: install Mend Renovate

1. Open [github.com/apps/renovate](https://github.com/apps/renovate) → **Configure** / **Install**.
2. Choose **Only select repositories**.
3. Select at least one repo (e.g. ambassy) if GitHub requires it, or leave empty if the API will add repos.
4. Save.

### Find `installation_id`

`GET /user/installations` only accepts a **GitHub App user-to-server** token, so a normal `gh auth` / PAT call returns HTTP 403. Read the id from the browser:

1. Open [Installed GitHub Apps](https://github.com/settings/installations) (or [Configure Renovate](https://github.com/apps/renovate)).
2. Click **Configure** next to Renovate.
3. The URL is `https://github.com/settings/installations/<installation_id>` — put that number in `renovate/repos.yaml`.

### Create the fleet admin GitHub App

The three sync workflows mint a one-hour installation token from a dedicated App (Administration: write, GitHub App installation repository access: write, Metadata: read), installed on all personal repositories. Keep it separate from the read-only digest App.

```bash
./script/setup-fleet-admin-app
```

That stores:

| Name | Kind | Purpose |
| --- | --- | --- |
| `FLEET_ADMIN_APP_CLIENT_ID` | Actions variable | GitHub App client ID |
| `FLEET_ADMIN_APP_PRIVATE_KEY` | Actions secret | App private key (`.pem`) |

App private keys do not expire. To rotate, generate a second key, replace the secret, then delete the old key.

Create the App and store those credentials before merging the workflows that mint its tokens. After merge, run **sync-renovate-repos**, **sync-ci-rulesets**, and **sync-repo-settings**, then delete the old `RENOVATE_SYNC_PAT` secret and revoke the classic PAT.

### Adding a repo to the Renovate fleet

1. Land Renovate config in that repository (and aube-lock when it uses aube), including the README refresh gate (see [renovate-config — Use in a repo](https://github.com/johnsyweb/renovate-config#use-in-a-repo)). This repo extends the same preset from [`.github/renovate.json`](.github/renovate.json).
2. Insert the repo name under `repos:` in `renovate/repos.yaml` in alphabetical order.
3. Add a `require-ci-clean-build` entry in `renovate/rulesets.yaml` with `renovate-verify` plus that repo’s CI job names, or `aube_lock: false` and the jobs that actually run (this repo requires `test`), or `skip: true` if rulesets are unavailable.
4. Merge; sync workflows update the Mend installation and rulesets.

### Out of scope

- OpenTofu / Terraform state
- Creating the Mend app itself (marketplace consent only)
- Per-repo aube-lock GitHub Apps (not used — see renovate-config no-App pattern)

## Contributing

Open a PR that updates `renovate/repos.yaml`, `renovate/rulesets.yaml`, and/or `settings/repos.yaml` (and docs when the checklist changes). Prefer Conventional Commits. After merge, confirm the sync workflows succeeded.

## Releasing

**fleet-guard** runs every Monday morning (Australia/Sydney) and on pull requests that change `renovate/`. Pushing to `main` runs **sync-renovate-repos**, **sync-ci-rulesets**, and/or **sync-repo-settings** when their paths change. **sync-repo-settings** also runs every Monday morning (Australia/Sydney). **weekly-open-items-digest** and **generate-ccmenu-pipelines** run on Saturday morning (Australia/Sydney). Manual runs use **Actions → … → Run workflow**.
