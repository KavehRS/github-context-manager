# Deployment Checklist (External Actions Only)

All Python modules, prompt templates, configuration files, safety guards, mocked test suites, and GitHub Actions workflows are already implemented in this repository.

Only the following external authorization steps require manual execution in your browser:

---

## Action 1: Create & Install the GitHub App

- **URL**: `https://github.com/settings/apps/new`
- **Navigation**: GitHub -> Settings -> Developer settings -> GitHub Apps -> **New GitHub App**
- **Exact Configuration Values**:
  - **GitHub App name**: `KavehRS Context Manager` (or unique variant)
  - **Homepage URL**: `https://github.com/KavehRS/github-context-manager`
  - **Webhook -> Active**: **Unchecked**
  - **Permissions -> Repository permissions**:
    - **Contents**: `Read and write`
    - **Metadata**: `Read-only`
    - **All others**: `No access`
  - **Where can this GitHub App be installed?**: `Only on this account`
- **Post-creation steps**:
  1. Copy **App ID** from the App General page.
  2. Scroll to **Private keys** -> click **Generate a private key** -> save the downloaded `.pem` file securely.
  3. Click **Install App** -> click **Install** next to `KavehRS` -> choose **Only select repositories** -> select `KavehRS/github-context-manager` (plus any initial pilot repos) -> click **Install**.
  4. Note the numeric Installation ID from the resulting URL (`https://github.com/settings/installations/<INSTALLATION_ID>`).
- **Verify**: App appears under `https://github.com/settings/installations` with `Contents: Read and write` and `Metadata: Read-only`.

---

## Action 2: Create an xAI API Key

- **URL**: `https://console.x.ai/team/default/api-keys`
- **Navigation**: xAI Console -> API Keys -> **Create API key**
- **Exact Configuration Values**:
  - **Key Name**: `github-context-manager-prod`
  - **Model Access**: `grok-4.7` (or all models)
  - **Optional Spend Cap**: Set a monthly ceiling matching your budget in xAI Billing (`https://console.x.ai/team/default/billing`).
- **Verify**: Key begins with `xai-` and billing balance is active.

---

## Action 3: Add GitHub Actions Repository Secrets

- **URL**: `https://github.com/KavehRS/github-context-manager/settings/secrets/actions`
- **Navigation**: Repository -> Settings -> Secrets and variables -> Actions -> **Secrets** tab -> **New repository secret**
- **Exact Secret Names & Values**:
  1. `XAI_API_KEY` = `xai-...` (from Action 2)
  2. `GITHUB_APP_ID` = `<numeric App ID>` (from Action 1)
  3. `GITHUB_APP_PRIVATE_KEY` = `<full contents of downloaded .pem file>` (from Action 1)
  4. `GITHUB_INSTALLATION_ID` = `<numeric Installation ID>` (from Action 1; optional if only 1 installation exists, recommended to set explicitly)
- **Verify**: All 4 secrets appear listed under **Repository secrets** on the Actions Secrets page.

---

## Action 4: Merge Implementation PR to `main`

- **URL**: `https://github.com/KavehRS/github-context-manager/pulls`
- **Action**: Review and merge the implementation PR into `main` so GitHub Actions registers `audit-all.yml`, `audit-single.yml`, `synchronize-all.yml`, and `ci.yml` on the default branch.
- **Verify**: All 4 workflows appear under `https://github.com/KavehRS/github-context-manager/actions`.

---

## Action 5: Run & Validate Initial Read-Only Live Audit (Phase I)

- **URL**: `https://github.com/KavehRS/github-context-manager/actions/workflows/audit-single.yml`
- **Navigation**: Actions -> **Audit Single Repository** -> **Run workflow**
- **Exact Inputs**:
  - `repository`: `KavehRS/github-context-manager`
  - `mode`: `audit` (or `sync-dry-run` to inspect generated `.context/` previews without committing)
  - `model`: `grok-4.7`
- **Verify**:
  - Workflow completes with status **Success**.
  - Job Summary displays repository classification, token usage, cached tokens, and estimated USD cost.
  - Downloaded `audit-reports` artifact contains `audit-*.jsonl`, `summary-*.json`, and `summary-*.md` with zero secret leaks and zero commits made.

---

## Action 6: Activate Automated Synchronization (Phase J — Only After Action 5 Succeeds)

Follow `docs/ACTIVATION_RUNBOOK.md` to safely transition from read-only audit to automated `.context/` synchronization.
