# Architecture — GitHub Context Manager

## System Overview

**GitHub Context Manager** maintains independent, repository-scoped engineering memory and canonical AI Master Prompts across authorized GitHub repositories.

Each managed repository receives its own self-contained `.context/` directory:

- `.context/MEMORY.md` — structured, evidence-based repository memory (architecture, key modules, conventions, dependencies, operational commands, gaps).
- `.context/MASTER_PROMPT.md` — repository-specific AI assistant Master Prompt preserving human-authored rules inside `<!-- BEGIN USER OVERRIDES --> ... <!-- END USER OVERRIDES -->`.
- `.context/context.json` — machine-readable snapshot metadata including `source_fingerprint` for zero-cost idempotent no-op detection.

## Component Architecture

```
GitHub Actions (audit-all / audit-single / synchronize-all)
        │
        ▼
  CLI (`gcm`) ──► Config Loader (`config/context-manager.yaml` + env overrides)
        │
        ▼
  ContextEngine (`engine/orchestrator.py`)
   ├── RepositoryDiscovery (`github/discovery.py`)
   │     └── Explicit list OR GitHub App installation discovery + exclusions + per-repo policies
   ├── RepositoryCollector (`engine/collector.py`)
   │     └── Bounded read-only snapshot, sensitive file exclusion, secret redaction, injection scanning
   ├── GrokClient (`grok/client.py`) ──► xAI Responses API (`POST /v1/responses`, `grok-4.7`)
   │     ├── ProjectClassifier (`engine/classifier.py`) -> strict JSON Schema
   │     ├── MemoryGenerator (`engine/memory.py`)       -> strict JSON Schema
   │     └── MasterPromptSynchronizer (`engine/master_prompt.py`) -> strict JSON Schema
   ├── SafetyEngine (`safety/`)
   │     ├── Strict `.context/` PathPolicy allowlist (deny-by-default)
   │     ├── Source code & `.github/` workflow protection
   │     ├── Outbound secret scanner (aborts commit if any secret detected)
   │     ├── Prompt injection input isolation & output checks
   │     ├── Diff size/JSON/override-marker validation
   │     └── Post-commit parent & file-set verification
   ├── GitHubClient (`github/client.py`) + GitHubAppAuth (`github/auth.py`)
   │     └── RS256 JWT -> Installation Token -> Atomic Git Data API commit (`force=False`)
   └── Observability (`observability/`)
         ├── Redacted JSONL audit log (`audit-<run_id>.jsonl`)
         ├── Run summary JSON & Markdown (`summary-<run_id>.md`) + GitHub Step Summary
         └── Cumulative token & USD budget tracker (`CostAndTokenTracker`)
```

## Security & Safety Invariants

1. **Deny-by-default write allowlist**: Only normalized paths explicitly listed in `safety.allowed_paths` AND residing strictly inside `.context/` may ever be committed. Application source code, lockfiles, Dockerfiles, infrastructure manifests, and `.github/workflows/**` are blocked at multiple layers.
2. **Minimum GitHub App permissions**: Only `Metadata: Read` and `Contents: Read and write`. Because the App does not hold `Workflows: Write` or `Administration: Write`, GitHub itself enforces that the App can never edit workflows or bypass branch protection.
3. **No force-push**: `PATCH /repos/{owner}/{repo}/git/refs/heads/{branch}` hardcodes `"force": False`.
4. **No branch protection bypass**: Protected branch rejections (`403`/`409`/`422`) are caught cleanly and logged as `blocked_branch_protection`.
5. **Recursive CI prevention**:
   - Every commit message includes `[skip ci]`.
   - Workflow concurrency groups prevent overlapping runs.
   - `source_fingerprint` in `.context/context.json` ignores `.context/` itself, guaranteeing subsequent runs on unchanged repositories make zero LLM calls and zero commits.
6. **Secret isolation**:
   - Sensitive files (`.env*`, `*.pem`, `*.key`, `*.tfstate*`, `*secret*`, `*credential*`, etc.) are excluded from collection.
   - Any secret matched in collected text is redacted before leaving the runner.
   - Any secret matched in generated `.context/` content immediately aborts the commit (`blocked_safety`).
   - Audit logs and Markdown summaries pass through automatic secret redaction.
7. **Zero-data-retention LLM calls**: `store: false` is sent on all xAI `/v1/responses` calls by default.
