"""Command-line interface: `python -m gcm <command>`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from gcm import __version__
from gcm.config import Settings, load_config
from gcm.errors import ConfigError, CredentialsError, GCMError

EXIT_OK, EXIT_ERRORS, EXIT_CONFIG = 0, 1, 2


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _settings(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    for flag in ("dry_run", "offline", "force"):
        if getattr(args, flag, False):
            setattr(settings, flag, True)
    if getattr(args, "repo", None):
        settings.repositories = list(args.repo)
    if getattr(args, "model", None):
        settings.model_override = args.model
    return settings


def cmd_run(args: argparse.Namespace) -> int:
    from gcm.orchestrator import Runner

    config = load_config(args.config)
    settings = _settings(args)
    runner = Runner(config, settings, output_dir=args.output_dir)
    report = runner.run()
    print(report.markdown())
    print(f"Audit log: {runner.audit.path}")
    if report.aborted and not report.aborted.startswith("disabled"):
        return EXIT_ERRORS
    return EXIT_ERRORS if report.errors else EXIT_OK


def cmd_discover(args: argparse.Namespace) -> int:
    from gcm.audit import AuditLogger
    from gcm.discovery import RepositoryDiscovery
    from gcm.github.app_auth import GitHubAppAuth

    config = load_config(args.config)
    settings = _settings(args)
    settings.require_github()
    auth = GitHubAppAuth(settings.app_id, settings.private_key, api_url=config.github.api_url)
    audit = AuditLogger(config.resolve(config.audit.directory), "discover")
    result = RepositoryDiscovery(auth, config.discovery, config.github.installation_ids, audit).discover(
        settings.repositories or None
    )
    rows = [{"repository": r.full_name, "selected": True, "private": r.private, "default_branch": r.default_branch}
            for r in result.selected]
    rows += [{"repository": n, "selected": False, "reason": reason} for n, reason in result.skipped]
    print(json.dumps(rows, indent=2))
    return EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    """Preflight: config, credentials, GitHub App access, and xAI API access. Never prints secrets."""
    from gcm.github.app_auth import GitHubAppAuth
    from gcm.llm.grok import GrokClient

    ok = True
    config = load_config(args.config)
    print(f"[ok] config {Path(args.config or 'gcm.yaml')} (model {config.grok.model})")
    settings = _settings(args)
    try:
        settings.require_github()
        auth = GitHubAppAuth(settings.app_id, settings.private_key, api_url=config.github.api_url)
        app = auth.get_app()
        print(f"[ok] GitHub App '{app.get('slug')}' (id {app.get('id')}); permissions: {app.get('permissions')}")
        extra = set(app.get("permissions", {})) - {"contents", "metadata"}
        if extra:
            print(f"[warn] App has permissions beyond contents/metadata: {sorted(extra)}")
        installations = auth.list_installations()
        print(f"[ok] {len(installations)} installation(s): "
              + ", ".join((i.get("account") or {}).get("login", "?") for i in installations))
        if not installations:
            ok = False
            print("[fail] the App is not installed on any account")
    except GCMError as exc:
        ok = False
        print(f"[fail] GitHub App: {exc}")
    if settings.offline:
        print("[skip] xAI API (offline)")
    elif not settings.xai_api_key:
        ok = False
        print("[fail] XAI_API_KEY is not set")
    else:
        try:
            models = GrokClient(settings.xai_api_key, base_url=config.grok.api_url).list_models()
            model = settings.model_override or config.grok.model
            available = model in models or any(m.startswith(model) for m in models)
            print(f"[{'ok' if available else 'warn'}] xAI API reachable; model '{model}' "
                  f"{'available' if available else 'not listed (available: ' + ', '.join(models[:8]) + ')'}")
        except GCMError as exc:
            ok = False
            print(f"[fail] xAI API: {exc}")
    return EXIT_OK if ok else EXIT_ERRORS


def cmd_validate_config(args: argparse.Namespace) -> int:
    from gcm.master_prompt import MasterPromptRenderer
    from gcm.memory import MemoryGenerator  # noqa: F401 - import validates prompt modules

    config = load_config(args.config)
    for path in (config.memory.system_prompt, config.memory.request_template, config.memory.render_template,
                 config.master_prompt.template):
        if not config.resolve(path).exists():
            raise ConfigError(f"Template not found: {path}")
    if config.master_prompt.enabled:
        MasterPromptRenderer(config)
    print("Configuration is valid.")
    return EXIT_OK


def cmd_app_manifest(args: argparse.Namespace) -> int:
    from gcm.github.manifest import build_manifest

    print(json.dumps(build_manifest(args.name, args.homepage, redirect_url=args.redirect_url), indent=2))
    return EXIT_OK


def cmd_create_app(args: argparse.Namespace) -> int:
    from gcm.github.manifest import run_manifest_flow

    result = run_manifest_flow(args.name, args.homepage, org=args.org, port=args.port,
                               output_dir=Path(args.output_dir), open_browser=not args.no_browser)
    if "error" in result:
        print(f"App creation failed: {result['error']}", file=sys.stderr)
        return EXIT_ERRORS
    print(f"Created GitHub App '{result['slug']}' (App ID {result['app_id']}).")
    print(f"Private key saved to {result['key_path']} (mode 600). It is not printed.")
    print(f"Install it: https://github.com/apps/{result['slug']}/installations/new")
    print("Then add the repository secrets (run from a clone of the manager repository):")
    print(f"  gh secret set GCM_APP_ID --body {result['app_id']}")
    print(f"  gh secret set GCM_APP_PRIVATE_KEY < {result['key_path']}")
    print("  gh secret set XAI_API_KEY   # paste the key when prompted")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gcm", description="GitHub Context Manager")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default=None, help="Path to gcm.yaml (default: $GCM_CONFIG or ./gcm.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Discover repositories and synchronize memory and the Master Prompt")
    run.add_argument("--dry-run", action="store_true", help="Generate everything but do not commit")
    run.add_argument("--offline", action="store_true", help="Heuristic memory only; no xAI API calls")
    run.add_argument("--force", action="store_true", help="Regenerate memory even if nothing changed")
    run.add_argument("--repo", action="append", metavar="OWNER/NAME", help="Limit to repository (repeatable)")
    run.add_argument("--model", help="Override grok.model")
    run.add_argument("--output-dir", default="output", help="Where dry-run previews are written")
    run.set_defaults(func=cmd_run)

    discover = sub.add_parser("discover", help="List repositories the App can access and filter decisions")
    discover.add_argument("--repo", action="append", metavar="OWNER/NAME")
    discover.set_defaults(func=cmd_discover)

    check = sub.add_parser("check", help="Preflight credentials and API access")
    check.add_argument("--offline", action="store_true")
    check.add_argument("--model")
    check.set_defaults(func=cmd_check)

    validate = sub.add_parser("validate-config", help="Validate gcm.yaml and templates")
    validate.set_defaults(func=cmd_validate_config)

    default_home = "https://github.com/KavehRS/github-context-manager"
    manifest = sub.add_parser("app-manifest", help="Print the GitHub App manifest")
    manifest.add_argument("--name", default="github-context-manager-kavehrs")
    manifest.add_argument("--homepage", default=default_home)
    manifest.add_argument("--redirect-url", default=None)
    manifest.set_defaults(func=cmd_app_manifest)

    create = sub.add_parser("create-app", help="Create the GitHub App via the manifest flow (run locally)")
    create.add_argument("--name", default="github-context-manager-kavehrs")
    create.add_argument("--homepage", default=default_home)
    create.add_argument("--org", default=None, help="Create the App under this organization instead of your user")
    create.add_argument("--port", type=int, default=8765)
    create.add_argument("--output-dir", default=".secrets")
    create.add_argument("--no-browser", action="store_true")
    create.set_defaults(func=cmd_create_app)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    try:
        return args.func(args)
    except (ConfigError, CredentialsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except GCMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERRORS
