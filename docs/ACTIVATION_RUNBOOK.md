# Activation Runbook — Transitioning from Read-Only Audit to Automated Synchronization

Mass synchronization is intentionally **disabled by default** across both application configuration (`execution.allow_writes: false`) and GitHub Actions (`vars.GCM_SYNC_ENABLED != 'true'`).

Complete these stages sequentially after Action 5 in `docs/DEPLOYMENT_CHECKLIST.md` succeeds.

---

## Stage 1: Single-Repository Dry-Run Preview

1. Open `https://github.com/KavehRS/github-context-manager/actions/workflows/audit-single.yml`.
2. Click **Run workflow**:
   - `repository`: `<owner>/<pilot-repo>`
   - `mode`: `sync-dry-run`
   - `model`: `grok-4.7`
3. Inspect the uploaded `audit-reports` artifact and job summary:
   - Confirm classification accuracy.
   - Confirm only `.context/MEMORY.md`, `.context/MASTER_PROMPT.md`, and `.context/context.json` are planned.
   - Confirm `safety_findings` is empty and cost is within budget.

## Stage 2: Pilot Repository Live Synchronization

1. In `config/context-manager.yaml`, add the pilot repository under `discovery.include` and set its per-repository policy:

```yaml
discovery:
  include:
    - "KavehRS/github-context-manager"
    - "KavehRS/<pilot-repo>"
  repository_policies:
    "KavehRS/<pilot-repo>":
      mode: "synchronize"
      sync_enabled: true
      notes: "Pilot repository authorized for automated .context/ commits."
```

2. Commit and push the config update to `main`.
3. Open `https://github.com/KavehRS/github-context-manager/actions/workflows/synchronize-all.yml`.
4. Click **Run workflow**:
   - `dry_run`: `false`
   - `confirm_sync`: `SYNCHRONIZE`
   - `repository`: `KavehRS/<pilot-repo>`
5. Verify in `KavehRS/<pilot-repo>`:
   - Exactly one commit landed on the default branch with `[skip ci]` in the commit message.
   - Only `.context/MEMORY.md`, `.context/MASTER_PROMPT.md`, and `.context/context.json` were created/updated.
   - Post-commit verification reported `verified: true`.
6. Re-run the exact same workflow immediately and confirm status is `unchanged` with `0` tokens spent and `0` commits created (idempotency verified).

## Stage 3: Enable Installation-Wide Discovery & Scheduled Sync

Once pilot synchronization is verified:

1. Expand GitHub App installation repositories at `https://github.com/settings/installations/<INSTALLATION_ID>` to the repositories you want managed.
2. Update `config/context-manager.yaml`:
   - Set `github.discovery_mode: "installation"` (or `"hybrid"`).
   - Set `execution.default_mode: "synchronize"` and `execution.allow_writes: true`.
   - Add any repositories that must remain read-only under `discovery.repository_policies` with `sync_enabled: false`, or exclude them under `discovery.exclude`.
3. Enable the scheduled gate variable in GitHub Actions:
   - Open: `https://github.com/KavehRS/github-context-manager/settings/variables/actions`
   - Click **New repository variable**:
     - **Name**: `GCM_SYNC_ENABLED`
     - **Value**: `true`
4. To immediately pause all automated writes at any time (emergency kill-switch), set `GCM_SYNC_ENABLED` to `false` or set `execution.allow_writes: false`.
