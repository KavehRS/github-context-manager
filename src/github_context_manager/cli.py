"""Command-line interface for GitHub Context Manager (`gcm`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from github_context_manager import __version__
from github_context_manager.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from github_context_manager.engine.classifier import heuristic_classify
from github_context_manager.engine.collector import LocalRepoCollector
from github_context_manager.engine.orchestrator import ContextEngine
from github_context_manager.github.auth import GitHubAppAuth, GitHubAuthError
from github_context_manager.github.client import GitHubClient
from github_context_manager.github.discovery import RepositoryDiscovery
from github_context_manager.grok.client import GrokAuthError, GrokClient
from github_context_manager.grok.pricing import load_pricing_table
from github_context_manager.models import ExecutionMode
from github_context_manager.observability.audit_log import render_run_summary_markdown
from github_context_manager.prompts.loader import PromptLoader
from github_context_manager.safety.policy import PathPolicy

SYNC_CONFIRMATION_PHRASE = "SYNCHRONIZE"


def _append_github_step_summary(markdown: str) -> None:
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with Path(step_summary).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


def _load_and_override_config(args: argparse.Namespace) -> AppConfig:
    config = load_config(args.config)
    if getattr(args, "model", None):
        config.grok.model = str(args.model).strip()
    if getattr(args, "audit_dir", None):
        config.observability.audit_log_dir = str(args.audit_dir)
    return config


def _cmd_validate_config(args: argparse.Namespace) -> int:
    config = _load_and_override_config(args)
    PathPolicy(config.safety.allowed_paths)
    pricing = load_pricing_table(config.grok.pricing_file)
    prompts = PromptLoader()
    for template in (
        "system_context_architect.md",
        "classify_project.md",
        "generate_memory.md",
        "synchronize_master_prompt.md",
    ):
        prompts.render(template)

    result = {
        "status": "valid",
        "version": __version__,
        "config_path": str(args.config),
        "default_mode": config.execution.default_mode.value,
        "allow_writes": config.execution.allow_writes,
        "discovery_mode": config.github.discovery_mode.value,
        "grok_model": config.grok.model,
        "pricing_models_loaded": sorted(pricing.models.keys()),
        "allowed_paths": config.safety.allowed_paths,
        "explicit_repositories": config.discovery.include,
    }
    print(json.dumps(result, indent=2))
    return 0


def _cmd_discover(args: argparse.Namespace) -> int:
    config = _load_and_override_config(args)
    auth = GitHubAppAuth(
        api_base_url=config.github.api_base_url,
        api_version=config.github.api_version,
        timeout_seconds=config.github.timeout_seconds,
    )
    try:
        with GitHubClient(config.github, auth) as gh:
            discovery = RepositoryDiscovery(config, gh).discover(
                single_repository=getattr(args, "repo", None)
            )
    finally:
        auth.close()

    payload = {
        "discovery_mode": config.github.discovery_mode.value,
        "selected": [
            {
                "full_name": r.full_name,
                "default_branch": r.default_branch,
                "private": r.private,
                "policy_mode": r.policy.mode.value,
                "sync_enabled": r.policy.sync_enabled,
            }
            for r in discovery.selected
        ],
        "skipped": [{"full_name": s.full_name, "reason": s.reason} for s in discovery.skipped],
    }
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_audit_local(args: argparse.Namespace) -> int:
    config = _load_and_override_config(args)
    collector = LocalRepoCollector(config.safety)
    snapshot = collector.collect(args.path, full_name=args.repo_name)
    classification = heuristic_classify(snapshot)

    report = {
        "mode": "local_read_only_audit",
        "repository": snapshot.repo.full_name,
        "branch": snapshot.default_branch,
        "head_sha": snapshot.head_sha,
        "source_fingerprint": snapshot.source_fingerprint,
        "tracked_non_binary_files": len(snapshot.tree_paths),
        "collected_files": len(snapshot.collected_files),
        "existing_context_files": sorted(snapshot.existing_context_files.keys()),
        "excluded_sensitive_paths": snapshot.excluded_sensitive_paths,
        "redactions_applied": sum(f.redactions_applied for f in snapshot.collected_files),
        "injection_warnings": snapshot.injection_warnings,
        "classification": classification.model_dump(mode="json"),
        "note": (
            "Heuristic offline audit completed without external API credentials. "
            "Configure XAI_API_KEY and GitHub App secrets for full Grok-powered remote audits."
        ),
    }
    print(json.dumps(report, indent=2))
    return 0


def _cmd_run_engine(args: argparse.Namespace, mode: ExecutionMode) -> int:
    config = _load_and_override_config(args)
    dry_run = bool(getattr(args, "dry_run", False))
    allow_writes_override: bool | None = None

    if mode == ExecutionMode.SYNCHRONIZE and not dry_run:
        confirm = str(getattr(args, "confirm_sync", "") or "")
        if confirm != SYNC_CONFIRMATION_PHRASE:
            print(
                f"ERROR: Live synchronization requires --confirm-sync {SYNC_CONFIRMATION_PHRASE} "
                "(or pass --dry-run to preview without committing).",
                file=sys.stderr,
            )
            return 2
        if getattr(args, "allow_writes", False):
            allow_writes_override = True

    auth = GitHubAppAuth(
        api_base_url=config.github.api_base_url,
        api_version=config.github.api_version,
        timeout_seconds=config.github.timeout_seconds,
    )
    try:
        with (
            GitHubClient(config.github, auth) as gh,
            GrokClient(config.grok) as grok,
        ):
            engine = ContextEngine(
                config=config,
                github_client=gh,
                grok_client=grok,
            )
            summary = engine.run(
                mode=mode,
                dry_run=dry_run,
                single_repository=getattr(args, "repo", None),
                allow_writes_override=allow_writes_override,
            )
    finally:
        auth.close()

    md = render_run_summary_markdown(summary)
    _append_github_step_summary(md)

    if getattr(args, "json_output", False):
        print(summary.model_dump_json(indent=2))
    else:
        print(md)

    return 1 if summary.repositories_failed > 0 else 0


def _cmd_validate_deployment(args: argparse.Namespace) -> int:
    checks: list[dict[str, str | bool]] = []

    def _record(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})

    # 1. Config & safety allowlist
    config: AppConfig | None = None
    try:
        config = _load_and_override_config(args)
        PathPolicy(config.safety.allowed_paths)
        _record("config_and_safety_policy", True, f"Loaded {args.config}")
    except Exception as exc:  # noqa: BLE001
        _record("config_and_safety_policy", False, str(exc))

    # 2. Prompt templates
    try:
        loader = PromptLoader()
        for name in (
            "system_context_architect.md",
            "classify_project.md",
            "generate_memory.md",
            "synchronize_master_prompt.md",
        ):
            loader.render(name)
        _record("prompt_templates", True, "All 4 prompt templates loaded cleanly")
    except Exception as exc:  # noqa: BLE001
        _record("prompt_templates", False, str(exc))

    # 3. Workflows present
    required_workflows = [
        ".github/workflows/audit-all.yml",
        ".github/workflows/synchronize-all.yml",
        ".github/workflows/audit-single.yml",
    ]
    missing_wf = [wf for wf in required_workflows if not Path(wf).is_file()]
    _record(
        "github_actions_workflows",
        len(missing_wf) == 0,
        "All required workflows present" if not missing_wf else f"Missing: {missing_wf}",
    )

    # 4. GitHub App manifest present
    manifest_path = Path("docs/github-app-manifest.json")
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            perms = manifest.get("default_permissions", {})
            minimal_ok = perms == {"metadata": "read", "contents": "write"}
            _record(
                "github_app_manifest",
                minimal_ok,
                "Manifest valid with minimal permissions (metadata:read, contents:write)"
                if minimal_ok
                else f"Unexpected permissions in manifest: {perms}",
            )
        except Exception as exc:  # noqa: BLE001
            _record("github_app_manifest", False, str(exc))
    else:
        _record("github_app_manifest", False, "docs/github-app-manifest.json missing")

    # 5. Credential environment presence (never prints values)
    xai_set = bool(os.environ.get("XAI_API_KEY", "").strip())
    gh_app_id_set = bool(os.environ.get("GITHUB_APP_ID", "").strip())
    gh_key_set = bool(
        os.environ.get("GITHUB_APP_PRIVATE_KEY", "").strip()
        or os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH", "").strip()
    )
    _record(
        "env_xai_api_key",
        xai_set,
        "XAI_API_KEY is configured" if xai_set else "XAI_API_KEY is not set (external secret required)",
    )
    _record(
        "env_github_app_credentials",
        gh_app_id_set and gh_key_set,
        "GITHUB_APP_ID and private key are configured"
        if (gh_app_id_set and gh_key_set)
        else "GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY not set (external secrets required)",
    )

    # 6. Optional live connectivity checks
    if getattr(args, "check_live", False) and config is not None:
        if xai_set:
            try:
                with GrokClient(config.grok) as grok:
                    ok, msg = grok.check_connectivity()
                _record("live_xai_api", ok, msg)
            except Exception as exc:  # noqa: BLE001
                _record("live_xai_api", False, str(exc))
        else:
            _record("live_xai_api", False, "Skipped: XAI_API_KEY not set")

        if gh_app_id_set and gh_key_set:
            try:
                auth = GitHubAppAuth(
                    api_base_url=config.github.api_base_url,
                    api_version=config.github.api_version,
                )
                try:
                    app_info = auth.get_app_info()
                    insts = auth.list_installations()
                    _record(
                        "live_github_app",
                        True,
                        f"Authenticated as GitHub App '{app_info.get('slug', app_info.get('name'))}' "
                        f"with {len(insts)} installation(s)",
                    )
                finally:
                    auth.close()
            except Exception as exc:  # noqa: BLE001
                _record("live_github_app", False, str(exc))
        else:
            _record("live_github_app", False, "Skipped: GitHub App credentials not set")

    local_checks_passed = all(
        bool(c["passed"]) for c in checks if not str(c["check"]).startswith(("env_", "live_"))
    )
    all_passed = all(bool(c["passed"]) for c in checks)

    output = {
        "local_artifacts_ready": local_checks_passed,
        "fully_live_ready": all_passed,
        "checks": checks,
    }
    print(json.dumps(output, indent=2))

    if getattr(args, "strict", False):
        return 0 if all_passed else 1
    return 0 if local_checks_passed else 1


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="gcm",
        description="GitHub Context Manager — Automated repository memory & Master Prompt synchronization.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # validate-config
    p_val = sub.add_parser("validate-config", help="Validate YAML configuration, pricing, and prompts.")
    p_val.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to YAML configuration.")
    p_val.add_argument("--model", default=None, help="Optional Grok model override.")

    # discover
    p_disc = sub.add_parser("discover", help="Discover authorized repositories via GitHub App.")
    p_disc.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_disc.add_argument("--repo", default=None, help="Inspect a single repository (owner/repo).")

    # audit-local
    p_local = sub.add_parser(
        "audit-local",
        help="Run an offline read-only audit on a local repository checkout without external credentials.",
    )
    p_local.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_local.add_argument("--path", default=".", help="Path to local git repository.")
    p_local.add_argument("--repo-name", default=None, help="Repository name (owner/repo).")

    # audit
    p_audit = sub.add_parser("audit", help="Run a read-only Grok-powered audit across authorized repos.")
    p_audit.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_audit.add_argument("--repo", default=None, help="Audit a single repository (owner/repo).")
    p_audit.add_argument("--model", default=None, help="Override Grok model (default: grok-4.7).")
    p_audit.add_argument("--audit-dir", default=None, help="Override audit report output directory.")
    p_audit.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate full memory & Master Prompt previews without committing.",
    )
    p_audit.add_argument("--json", dest="json_output", action="store_true", help="Output JSON summary.")

    # sync
    p_sync = sub.add_parser(
        "sync",
        help="Synchronize .context/ files directly to authorized repository default branches.",
    )
    p_sync.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_sync.add_argument("--repo", default=None, help="Synchronize a single repository (owner/repo).")
    p_sync.add_argument("--model", default=None, help="Override Grok model.")
    p_sync.add_argument("--audit-dir", default=None, help="Override audit report output directory.")
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and validate all changes without pushing commits.",
    )
    p_sync.add_argument(
        "--allow-writes",
        action="store_true",
        help="Override global config allow_writes=false for this run (still honors per-repo policy).",
    )
    p_sync.add_argument(
        "--confirm-sync",
        default="",
        help=f"Required safety phrase ({SYNC_CONFIRMATION_PHRASE}) for live commits.",
    )
    p_sync.add_argument("--json", dest="json_output", action="store_true", help="Output JSON summary.")

    # validate-deployment
    p_dep = sub.add_parser(
        "validate-deployment",
        help="Validate deployment configuration, workflows, manifest, and optional live connectivity.",
    )
    p_dep.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_dep.add_argument(
        "--check-live",
        action="store_true",
        help="Attempt live non-destructive auth verification against GitHub App and xAI API.",
    )
    p_dep.add_argument(
        "--strict",
        action="store_true",
        help="Return non-zero exit code if external secrets or live checks are not ready.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI main entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "validate-config":
            return _cmd_validate_config(args)
        if args.command == "discover":
            return _cmd_discover(args)
        if args.command == "audit-local":
            return _cmd_audit_local(args)
        if args.command == "audit":
            return _cmd_run_engine(args, ExecutionMode.AUDIT)
        if args.command == "sync":
            return _cmd_run_engine(args, ExecutionMode.SYNCHRONIZE)
        if args.command == "validate-deployment":
            return _cmd_validate_deployment(args)
    except (GitHubAuthError, GrokAuthError) as exc:
        print(f"AUTHENTICATION ERROR: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
