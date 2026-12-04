# github-context-manager

GitHub Context Manager keeps an AI-ready **memory** inside every repository it is installed on, and
synchronizes a centrally maintained **Master Prompt** into each of them. It runs as a GitHub App from a
scheduled GitHub Actions workflow and uses xAI's Grok API for analysis.

For every repository it maintains:

```
.context/
├── MEMORY.md          # summary, purpose, architecture, key components, entry points, setup,
│                      # conventions, risks, open questions, guidance for AI agents
├── context.json       # machine-readable memory + classification, source commit, fingerprint, cost
└── MASTER_PROMPT.md   # operating rules for AI agents, rendered from prompts/master_prompt.md
```

It also keeps a cross-repository index in this repository under `portfolio/`.

## How it works

1. **Discovery:** lists every repository the App installation can access, then applies filters
   (forks, archived, empty, include/exclude globs, opt-out file).
2. **Change detection:** fingerprints the default branch, excluding GCM's own files. Unchanged
   repositories cost nothing.
3. **Context engine:** builds a token-budgeted, secret-redacted snapshot (README, agent instructions,
   manifests, entry points, docs, source, tree, recent commits, languages).
4. **Classification:** deterministic heuristics (category, status, frameworks, tooling, quality signals)
   that Grok refines.
5. **Memory generation:** Grok (`grok-4.7` by default) returns strict, schema-validated JSON. GCM grounds
   paths, sanitizes the output, and renders it.
6. **Safety engine:** writes only allowlisted, GCM-owned paths, never `.github/**`, never content with
   secrets, and never a file it does not own.
7. **Commit:** one atomic commit per repository, directly on the default branch.
8. **Audit:** redacted JSONL audit log, token and cost report, and an Actions step summary.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details.

## Getting started

Follow [docs/SETUP.md](docs/SETUP.md). In short:

1. Create the GitHub App with `python -m gcm create-app`, or manually. Its permissions are Metadata (read)
   and Contents (read and write), with no webhook.
2. Install it on your account (include this repository).
3. Add the `GCM_APP_ID`, `GCM_APP_PRIVATE_KEY`, and `XAI_API_KEY` repository secrets.
4. Run **Actions → Context Sync** as a dry run, review the artifact, then run it live.

Day-to-day usage, costs, customization, and troubleshooting are covered in
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Development

```bash
python -m pip install -e ".[dev]"
ruff check src tests
pytest
```

## Layout

```
src/gcm/            application package (CLI: python -m gcm)
  github/           App auth, REST client, atomic committer, manifest flow
  llm/              Grok client, token and cost tracking
prompts/            Grok prompts and the Master Prompt template
templates/          MEMORY.md template
github-app/         GitHub App manifest
.github/workflows/  ci.yml (lint + tests), context-sync.yml (scheduled sync)
gcm.yaml            configuration
tests/              offline test suite with GitHub and xAI fakes
```
