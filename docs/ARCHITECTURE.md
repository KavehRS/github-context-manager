# Architecture

GitHub Context Manager (GCM) keeps an up-to-date, AI-ready "memory" inside every repository a GitHub App is
installed on, and synchronizes a centrally maintained **Master Prompt** into each of them.

```
                 ┌───────────────────────── GitHub Actions (context-sync.yml, daily / manual) ─┐
                 │                                                                              │
  GitHub App ──► │  discovery ─► change detection ─► context engine ─► classifier ─► Grok      │
  (JWT →         │      │              │                  │                │        (xAI API)  │
  installation   │      │              │ unchanged? ──────┼── re-render ───┤            │      │
  tokens)        │      ▼              ▼                  ▼                ▼            ▼      │
                 │  repositories   context.json      redacted snapshot   heuristics   memory  │
                 │                                                                     JSON   │
                 │                     safety engine ◄── MEMORY.md / MASTER_PROMPT.md ◄──┘     │
                 │                          │                                                 │
                 │                          ▼                                                 │
                 │      atomic commit to default branch (Git Data API) ─► portfolio index      │
                 │                          │                                                 │
                 │                    audit log (JSONL) + step summary + token/cost report     │
                 └──────────────────────────────────────────────────────────────────────────────┘
```

## Components

| Module | Responsibility |
| --- | --- |
| `gcm.github.app_auth` | Signs RS256 App JWTs; requests installation tokens explicitly scoped to `contents:write` + `metadata:read`; caches tokens until 5 minutes before expiry. |
| `gcm.github.client` | REST client: API versioning header, pagination, retries on 5xx, primary/secondary rate-limit handling. |
| `gcm.github.committer` | Multi-file atomic commits via blobs → tree → commit → non-forced ref update. A moved branch is retried once on the new head. |
| `gcm.github.manifest` | GitHub App manifest and the loopback manifest-flow helper (`gcm create-app`). |
| `gcm.discovery` | Enumerates every installation and its repositories; applies include/exclude globs, fork/archived/private/empty filters, and the per-run limit (most recently pushed first). |
| `gcm.context_engine` | Loads the recursive tree, computes the content fingerprint, and builds a token-budgeted snapshot: prioritized files (README → agent instructions → manifests → entry points → workflows → docs → source), tree listing, recent commits, languages. |
| `gcm.classifier` | Deterministic classification (category, status, frameworks, tooling, quality flags) from structure, manifests, languages, and metadata. |
| `gcm.llm.grok` | xAI Responses API client (`POST /v1/responses`) with strict JSON-schema output and `store: false`. |
| `gcm.llm.usage` | Token accounting (cached and reasoning tokens), tiered long-context pricing, and per-run/per-repository budgets checked *before* each call. |
| `gcm.memory` | Memory schema, Grok generation with one corrective retry, schema validation, path grounding, sanitization, heuristic fallback, `context.json` state, `MEMORY.md` rendering. |
| `gcm.master_prompt` | Renders `prompts/master_prompt.md` per repository; optional managed block in `AGENTS.md`. |
| `gcm.portfolio` | Cross-repository index (`portfolio/INDEX.md`, `portfolio/index.json`) in the manager repository. |
| `gcm.safety` | Read protection, secret redaction, write authorization, ownership markers, size and file-count limits. |
| `gcm.audit` | Redacted JSONL audit events, JSON/Markdown run summary, GitHub step summary. |
| `gcm.orchestrator` | Runs the pipeline per repository and isolates failures. |

## Repository-level memory

Each repository carries its own state; there is no central database:

| File | Purpose |
| --- | --- |
| `.context/MEMORY.md` | Human- and agent-readable briefing: summary, purpose, architecture, key components, entry points, setup, conventions, risks, open questions, guidance for AI agents. |
| `.context/context.json` | Machine-readable state: structured memory, classification, source commit, content fingerprint, model, token usage and cost, Master Prompt template hash. |
| `.context/MASTER_PROMPT.md` | The Master Prompt rendered for this repository. |

## Change detection

The fingerprint is a SHA-256 over `(path, blob SHA)` of every file in the default branch **except** the
files GCM manages. GCM's own commits therefore never trigger a regeneration. Per repository:

1. Memory is regenerated (one Grok call) only when there is no valid state, the fingerprint changed, the
   memory schema version changed, heuristic memory can be upgraded to Grok, or `--force` is used.
2. Otherwise the stored memory is re-rendered. If the Master Prompt template or the `MEMORY.md` template
   changed, or a managed file was deleted, only the affected files are rewritten, with no LLM call.
3. Files whose content is byte-identical are not committed. A run with no changes produces no commits.

## Safety model

* **Read protection:** credential-like files (`.env*`, keys, certificates, `credentials*`, Terraform state,
  databases, ...) are never read. Dependency, build, binary, and lock files are skipped.
* **Redaction:** every file and commit message passes through secret detection (private keys, GitHub/xAI/
  OpenAI/AWS/Slack/Google/Stripe/Telegram tokens, JWTs, URL credentials, `password = "..."` assignments)
  before it is placed in a prompt. Audit records are redacted the same way, plus exact-match removal of the
  run's own credentials.
* **Prompt-injection resistance:** repository content is wrapped in `<repository_file>` delimiters
  (forged delimiters are neutralized) and the system prompt treats it as untrusted data. Output is
  constrained by a strict JSON schema, validated locally, stripped of control characters and HTML comment
  delimiters (so it cannot forge ownership markers), and paths that do not exist are dropped.
* **Write authorization:** GCM writes only to its allowlisted managed paths. `.github/**`, `.git/**`,
  `.gitignore`, `.gitattributes`, `CODEOWNERS`, and sensitive paths are always refused. A managed path that
  already exists **without** GCM's ownership marker is never overwritten. The optional `AGENTS.md` block may
  only change content between its markers.
* **Output checks:** generated files containing high-confidence secrets are refused; size and
  files-per-commit limits apply.
* **Least privilege:** installation tokens are requested with exactly `contents:write` and
  `metadata:read`; the workflow's own `GITHUB_TOKEN` is read-only.
* **Data retention:** Grok requests use `store: false`.
* **Kill switches:** `enabled: false` in `gcm.yaml`, the `GCM_ENABLED=false` repository variable, and a
  per-repository `.gcm-ignore` opt-out file.

## Privacy note

Repository content, private repositories included, is sent to the xAI API for analysis. Set
`discovery.include_private: false` or exclude repositories to prevent that. The portfolio repository is
public, so private repositories are left out of its index unless
`portfolio.include_private_in_public_portfolio` is enabled. Their memory is stored only inside the private
repository itself.
