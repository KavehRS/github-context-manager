# GitHub App Setup Guide

GitHub App creation requires interactive authorization in the GitHub UI under your account. This guide provides the exact minimal configuration required by **GitHub Context Manager**.

## Why These Exact Permissions Only

| Permission | Scope | Access Level | Technical Justification |
| --- | --- | --- | --- |
| **Metadata** | Repository | `Read-only` | Required by GitHub for repository discovery, default branch lookup, and installation listing. |
| **Contents** | Repository | `Read and write` | Required to read repository trees/files for analysis and commit validated `.context/` artifacts via the Git Data API. |
| **All other permissions** | Repository / Account | `No access` | Not requested. The App cannot modify Workflows, Administration/Branch Protection, Actions, Secrets, Pull Requests, or Issues. |
| **Webhooks** | App setting | `Inactive` | Not needed. Execution is driven by GitHub Actions schedules and manual `workflow_dispatch`. |
| **Callback / OAuth URLs** | App setting | `Empty` | Not needed. The App authenticates server-to-server using RS256 JWT + Installation Access Tokens. |

## Step 1: Create the GitHub App

1. Open: `https://github.com/settings/apps/new`
2. Fill in the form fields with these exact values:
   - **GitHub App name**: `KavehRS Context Manager` (must be globally unique on GitHub; append a suffix if taken)
   - **Description**: `Automated repository-level memory and Master Prompt manager (.context/ only).`
   - **Homepage URL**: `https://github.com/KavehRS/github-context-manager`
   - **Callback URL**: *(leave blank)*
   - **Expire user authorization tokens**: *(default)*
   - **Request user authorization (OAuth) during installation**: **Unchecked**
   - **Enable Device Flow**: **Unchecked**
   - **Setup URL**: *(leave blank)*
   - **Webhook -> Active**: **Unchecked**
3. Under **Permissions -> Repository permissions**:
   - **Contents**: select **`Read and write`**
   - **Metadata**: automatically set to **`Read-only`**
   - Leave every other Repository, Organization, and Account permission as **`No access`**.
4. Under **Where can this GitHub App be installed?**:
   - Select **`Only on this account`**.
5. Click **`Create GitHub App`**.

*(Reference manifest for auditing or automated manifest flow: `docs/github-app-manifest.json`.)*

## Step 2: Record App ID and Generate Private Key

1. On the newly created App's **General** page (`https://github.com/settings/apps/<your-app-slug>`):
   - Copy the numeric **App ID** (you will store this as `GITHUB_APP_ID`).
2. Scroll down to **Private keys** and click **`Generate a private key`**.
3. GitHub downloads a `.pem` file (e.g., `kavehrs-context-manager.2026-12-04.private-key.pem`).
   - Keep this file outside the repository. Never commit `.pem` files.

## Step 3: Install the GitHub App on Initial Repositories

1. In the left sidebar of the App settings page, click **`Install App`**.
2. Click **`Install`** next to your `KavehRS` account.
3. Choose **`Only select repositories`** first (recommended for initial Phase I audit validation):
   - Select `KavehRS/github-context-manager` (and any initial pilot repositories).
   - *(Later, once Phase I audit is validated, you can expand installation scope to **`All repositories`** or additional selected repositories.)*
4. Click **`Install`**.
5. Look at the browser URL after installation:
   - `https://github.com/settings/installations/<INSTALLATION_ID>`
   - Record the numeric `<INSTALLATION_ID>` (optional secret `GITHUB_INSTALLATION_ID`; the app can also auto-resolve when a single installation exists).

## Step 4: Configure GitHub Actions Repository Secrets

1. Open: `https://github.com/KavehRS/github-context-manager/settings/secrets/actions`
2. Click **`New repository secret`** for each of the following:

| Secret Name | Value | Required |
| --- | --- | --- |
| `GITHUB_APP_ID` | Numeric App ID from Step 2 (e.g. `1234567`) | Yes |
| `GITHUB_APP_PRIVATE_KEY` | Full contents of the downloaded `.pem` file (including `-----BEGIN RSA PRIVATE KEY-----` and `-----END RSA PRIVATE KEY-----`) | Yes |
| `GITHUB_INSTALLATION_ID` | Numeric Installation ID from Step 3 URL | Recommended (optional if only 1 installation exists) |

## Step 5: Verify Authentication

Run either:

1. **In GitHub Actions**: trigger `.github/workflows/audit-single.yml` via `https://github.com/KavehRS/github-context-manager/actions/workflows/audit-single.yml` with `repository = KavehRS/github-context-manager` and `mode = audit`.
2. **Locally** (with env vars exported):

```bash
export GITHUB_APP_ID="<app-id>"
export GITHUB_APP_PRIVATE_KEY_PATH="/path/to/private-key.pem"
gcm validate-deployment --check-live
gcm discover
```

Success criteria:
- `live_github_app` reports `passed: true` with your App slug and installation count >= 1.
- `gcm discover` lists `KavehRS/github-context-manager` cleanly with zero auth errors.
