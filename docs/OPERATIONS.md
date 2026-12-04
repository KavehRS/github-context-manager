# Operations

## Commands

```bash
python -m gcm run [--dry-run] [--offline] [--force] [--repo OWNER/NAME ...] [--model MODEL]
python -m gcm discover [--repo OWNER/NAME ...]
python -m gcm check [--offline]
python -m gcm validate-config
python -m gcm app-manifest [--name NAME]
python -m gcm create-app [--name NAME] [--org ORG]
```

Global options go before the command: `python -m gcm --config path/to/gcm.yaml -v run`.

| Flag / variable | Meaning |
| --- | --- |
| `--dry-run` / `GCM_DRY_RUN=true` | Generate everything (including Grok calls) and write previews to `output/`; commit nothing |
| `--offline` / `GCM_OFFLINE=true` | No xAI calls; deterministic heuristic memory. A later online run upgrades it automatically |
| `--force` / `GCM_FORCE=true` | Regenerate memory even if the repository is unchanged |
| `--repo` / `GCM_REPOSITORIES` | Restrict the run; other repositories keep their portfolio entries |
| `GROK_MODEL` | Override the model |

Exit codes: `0` success, `1` one or more repositories failed (or the run aborted), `2` configuration or
credential error.

## Costs and budgets

Every Grok call is preceded by a worst-case projection (estimated input tokens plus `max_output_tokens`)
checked against:

* `budget.max_cost_usd_per_repo` (default $0.40)
* `budget.max_cost_usd_per_run` (default $3.00)
* `budget.max_tokens_per_run` (default 3,000,000)

Repositories that would exceed a budget are reported as `deferred` and picked up by the next run. Actual
usage, including cached and reasoning tokens, is priced with the `pricing` table in `gcm.yaml`, which
supports xAI's long-context tier. It is reported in the step summary, the audit log, and each
repository's `context.json`.

With the defaults (at most about 60k context tokens per repository on `grok-4.7` at $2/$6 per 1M tokens),
a first full analysis costs roughly $0.05–0.15 per repository. Afterwards only changed repositories are
re-analyzed. Keep the `pricing` table in sync with <https://docs.x.ai/docs/models>.

## Customizing output

| File | Controls |
| --- | --- |
| `prompts/master_prompt.md` | The Master Prompt (Jinja2, sandboxed). Editing it re-syncs every repository on the next run without LLM calls |
| `templates/MEMORY.md.j2` | Layout of `.context/MEMORY.md` (re-rendered without LLM calls) |
| `prompts/memory_system.md` | Grok system prompt (analysis rules) |
| `prompts/memory_request.md` | Grok request layout |
| `gcm.yaml` | Everything else; see inline comments |

Changes to the analysis prompts apply to repositories as they are next regenerated. Use `--force` to
regenerate everything at once.

Template variables: `repo` (name, owner, description, default_branch, private, html_url, ...), `memory`
(the schema fields), `classification`, `state` (the full `context.json`), `memory_path`, `state_path`,
`template_hash`, `generator_version`.

## Opting repositories out

* Add a `.gcm-ignore` file at the repository root, **or**
* add `owner/name` (glob patterns allowed) to `discovery.exclude`, **or**
* remove the repository from the App installation.

Manual edits to `.context/` files are overwritten. To take a file over permanently, remove its first-line
`managed-by` marker (or the `managed_by` key in `context.json`). GCM then refuses to touch that repository
until the file is removed or the repository is excluded.

## Audit trail

Each run writes `audit-logs/audit-<run id>.jsonl` (one redacted JSON event per line) and
`summary-<run id>.{json,md}`. In Actions these are uploaded as the `context-sync-<run id>` artifact, kept
for 30 days. Events include `run_started`, `installation_discovered`, `repo_excluded`,
`memory_regeneration` (with reason), `snapshot_built` (files, tokens, redactions), `llm_usage`,
`safety_violation`, `commit_created` (SHA, files), `repo_deferred`, `portfolio_committed`, and
`run_finished`. Every commit message also contains the run ID.

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| Workflow warns "Context Sync not configured" | Add the secrets from `docs/SETUP.md` step 5 |
| `Missing GitHub App credentials` | `GCM_APP_ID` / `GCM_APP_PRIVATE_KEY` not set |
| `could not be loaded as an RSA private key` | The secret must contain the full PEM including `-----BEGIN ...-----` lines |
| `HTTP 401` from GitHub | Wrong App ID, or the key belongs to another App or was revoked |
| `HTTP 403 Resource not accessible by integration` | The App lacks **Contents: write**, or the new permission was not accepted on the installation |
| `Protected branch update failed` | See "Branch protection" in `docs/SETUP.md` |
| `xAI API rejected the credentials` | Invalid key or no credits; the run stops to avoid repeated failures |
| `deferred` repositories | A budget was reached; they are processed on the next run |
| `... is not managed by github-context-manager` | A file you wrote occupies a managed path; rename it or exclude the repository |
| Repository missing from discovery | Not in the installation, or filtered out (`gcm discover` shows the reason) |

## Development

```bash
python -m pip install -e ".[dev]"
ruff check src tests
pytest
```

The test suite runs entirely offline against in-memory fakes of the GitHub REST/Git Data APIs and the xAI
Responses API (`tests/fakes.py`).
