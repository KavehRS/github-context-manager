# GitHub Context Manager

Automated GitHub repository context, independent repository-level memory, and Master Prompt synchronization powered by **xAI Grok (`grok-4.7`)**, **GitHub App authentication**, and **GitHub Actions**.

## Core Capabilities

- **xAI Grok Responses API (`POST /v1/responses`)**: Configurable model (`grok-4.7` default), strict JSON Schema structured outputs, `prompt_cache_key` / `x-grok-conv-id` prompt caching, zero-data-retention (`store: false`), exponential backoff retries, token usage accounting, and USD budget enforcement.
- **GitHub App Authentication**: Minimal permissions (`Metadata: Read`, `Contents: Read and write`), RS256 JWT minting, cached installation token refresh, atomic direct commits to authorized default branches via the Git Data API (`force=False`), and post-commit verification.
- **Independent Repository-Level Memory**: Each repository maintains its own `.context/MEMORY.md`, `.context/MASTER_PROMPT.md` (preserving `<!-- BEGIN USER OVERRIDES -->` sections), and `.context/context.json` with deterministic fingerprinting for zero-cost no-op runs.
- **Repository Discovery**: Supports explicit selection (`explicit`), automatic GitHub App installation discovery (`installation`), and `hybrid` modes, with glob exclusions, archived/fork/empty filtering, and per-repository execution policies.
- **Mandatory Safety Engine**: Deny-by-default `.context/` path allowlist, source code and `.github/workflows/**` protection, sensitive file exclusion, inbound/outbound secret detection and redaction, prompt injection isolation, diff validation, no force-push, and no branch protection bypass.
- **GitHub Actions Automation**: Least-privilege workflows (`audit-all.yml`, `audit-single.yml`, `synchronize-all.yml`, `ci.yml`) with concurrency locks, `[skip ci]` recursion guards, and safe opt-in activation gates.

## Quick Start (Local Development)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Validate configuration, pricing table, and prompt templates
gcm validate-config

# Run offline read-only audit on the current repository (no external credentials required)
gcm audit-local --path . --repo-name KavehRS/github-context-manager

# Run preflight deployment checks (add --check-live once secrets are exported)
gcm validate-deployment

# Run automated test suite, linter, and strict type checks
pytest -v
ruff check src scripts tests
mypy src
```

## CLI Commands

| Command | Description |
| --- | --- |
| `gcm validate-config` | Validate YAML config, safety allowlists, pricing table, and prompt templates. |
| `gcm validate-deployment [--check-live]` | Check repo readiness and (with `--check-live`) verify GitHub App & xAI API auth. |
| `gcm audit-local --path .` | Run an offline heuristic & safety audit on a local git repository. |
| `gcm discover` | List repositories discovered by the GitHub App and any filtered/skipped repos. |
| `gcm audit [--repo owner/repo] [--dry-run]` | Run read-only Grok-powered audit across authorized repositories. |
| `gcm sync --dry-run` | Generate and safety-validate `.context/` updates without pushing commits. |
| `gcm sync --confirm-sync SYNCHRONIZE [--allow-writes]` | Commit validated `.context/` updates to authorized default branches. |

## Documentation

- [System Architecture](docs/ARCHITECTURE.md)
- [GitHub App Setup Guide](docs/GITHUB_APP_SETUP.md) & [GitHub App Manifest](docs/github-app-manifest.json)
- [xAI Grok API Setup Guide](docs/GROK_API_SETUP.md)
- [Deployment Checklist (External Actions)](docs/DEPLOYMENT_CHECKLIST.md)
- [Synchronization Activation Runbook](docs/ACTIVATION_RUNBOOK.md)
