# Setup and Deployment

These steps need your GitHub account and xAI account, so they cannot be automated from this repository.
Everything else (code, workflows, configuration) is already in place.

| Step | Where | Result |
| --- | --- | --- |
| 1. Merge the implementation into `main` | GitHub pull request | Scheduled workflows only run from the default branch |
| 2. Create the GitHub App | Your machine or GitHub settings | App ID + private key |
| 3. Install the App | GitHub | Repositories the manager may update |
| 4. Create an xAI API key | [console.x.ai](https://console.x.ai) | `XAI_API_KEY` |
| 5. Add repository secrets | This repository's settings | Workflow can authenticate |
| 6. Dry run, then live run | Actions tab | Memory committed to each repository |

## 1. Merge

Merge the pull request into `main`. The `Context Sync` workflow is scheduled daily at 03:17 UTC. Until the
secrets exist it finishes successfully with a "not configured" warning and does nothing.

## 2. Create the GitHub App

Permissions are exactly **Metadata: Read-only** and **Contents: Read and write**. There is no webhook and
no user authorization, because the manager runs on a schedule and needs nothing else.

### Option A: one-click manifest flow (recommended)

From a local clone of this repository:

```bash
python -m pip install -e .
python -m gcm create-app                   # personal account
# python -m gcm create-app --org MY-ORG    # or an organization you administer
```

This opens `http://127.0.0.1:8765/`. Click **Continue to GitHub**, review the pre-filled App, and click
**Create GitHub App**. GitHub redirects back to the local helper, which exchanges the one-time code for the
App credentials and stores them in `.secrets/` (git-ignored, mode `600`). The terminal prints the App ID,
the installation link, and the `gh secret set` commands for step 5. The private key is never printed.

The App name must be globally unique on GitHub. If `github-context-manager-kavehrs` is taken, pass
`--name something-else` (34 characters at most).

### Option B: manual creation

Open **Settings → Developer settings → GitHub Apps → New GitHub App**
([direct link](https://github.com/settings/apps/new)) and set:

| Field | Value |
| --- | --- |
| GitHub App name | `github-context-manager-kavehrs` (or any unique name) |
| Homepage URL | `https://github.com/KavehRS/github-context-manager` |
| Callback URL | leave empty |
| Request user authorization (OAuth) during installation | unchecked |
| Webhook → Active | **unchecked** |
| Repository permissions → Contents | **Read and write** |
| Repository permissions → Metadata | Read-only (selected automatically) |
| All other permissions | No access |
| Subscribe to events | none |
| Where can this GitHub App be installed? | Only on this account |

Click **Create GitHub App**. Note the **App ID** shown on the next page, then scroll to **Private keys →
Generate a private key**. A `.pem` file downloads; keep it out of any repository.

`github-app/manifest.json` contains the same configuration in manifest form.

## 3. Install the App

Open `https://github.com/apps/<app-slug>/installations/new` (or **App settings → Install App**) and pick
the account. Choose either:

* **All repositories**: the manager covers new repositories automatically.
* **Only select repositories**: include `KavehRS/github-context-manager` so the portfolio index can be
  written, plus every repository you want memory for.

Repositories under another account or organization (for example `Alpinschool`) need a separate
installation on that account. The App must be installable there; for organizations you do not own, create
the App with `--org` or make it public.

## 4. Create the xAI API key

In [console.x.ai](https://console.x.ai), create an API key with access to the `grok-4.7` model (or the model
you configure). Make sure the team has credits, and consider setting a spending limit there in addition to
the run budgets in `gcm.yaml`.

## 5. Add the repository secrets

In **this** repository, open **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
| --- | --- |
| `GCM_APP_ID` | The numeric App ID |
| `GCM_APP_PRIVATE_KEY` | The full contents of the `.pem` file, including the `BEGIN`/`END` lines |
| `XAI_API_KEY` | The xAI API key |

Or, with an authenticated GitHub CLI from a clone of this repository:

```bash
gh secret set GCM_APP_ID --body <APP_ID>
gh secret set GCM_APP_PRIVATE_KEY < .secrets/<app-slug>.private-key.pem
gh secret set XAI_API_KEY          # paste when prompted; it is not echoed
```

Optional repository **variables** (same page, *Variables* tab):

| Variable | Effect |
| --- | --- |
| `GCM_ENABLED` | Set to `false` to pause all scheduled and manual runs |
| `GROK_MODEL` | Override `grok.model` without editing `gcm.yaml` |

After the secrets are added, delete the local `.secrets/` directory, or move the key to a password
manager.

## 6. First run

1. **Actions → Context Sync → Run workflow.** Leave **dry_run** checked (the default for manual runs).
2. Open the run summary: it lists every repository, the files that would change, tokens, and cost.
3. Download the `context-sync-<run id>` artifact to review the generated `MEMORY.md`,
   `MASTER_PROMPT.md`, and `context.json` previews under `output/`, plus the audit log.
4. Run again with **dry_run** unchecked to commit. Afterwards the daily schedule keeps everything current.

To test with a single repository first, enter it in **repositories** (for example
`KavehRS/skimo.info`).

### Local preflight (optional)

```bash
export GCM_APP_ID=... GCM_APP_PRIVATE_KEY_PATH=.secrets/<app-slug>.private-key.pem XAI_API_KEY=...
python -m gcm check                 # verifies the App, installations, xAI key, and model access
python -m gcm discover              # lists repositories and why any are excluded
python -m gcm run --dry-run --repo KavehRS/skimo.info
```

## Branch protection

Commits go directly to each repository's default branch. If a branch requires pull requests or status
checks, the ref update is rejected and the run reports an error for that repository; other repositories are
unaffected. Either add the App to the ruleset's **bypass list** or exclude the repository in `gcm.yaml`.
