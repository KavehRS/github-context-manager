"""Run orchestration: discovery -> change detection -> generation -> safety -> commit -> report."""

from __future__ import annotations

import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from gcm import MEMORY_SCHEMA_VERSION, __version__
from gcm.audit import AuditLogger
from gcm.classifier import classify
from gcm.config import Config, Settings
from gcm.context_engine import ContextEngine, RepoTree, compute_fingerprint
from gcm.discovery import Repository, RepositoryDiscovery
from gcm.errors import (
    BudgetExceededError,
    ConflictError,
    GCMError,
    GitHubAPIError,
    GrokAPIError,
    InvalidModelOutputError,
    SafetyViolationError,
)
from gcm.github.app_auth import GitHubAppAuth
from gcm.github.committer import Committer
from gcm.llm.grok import GrokClient
from gcm.llm.usage import UsageTracker
from gcm.master_prompt import MasterPromptRenderer, upsert_block
from gcm.memory import MemoryGenerator, build_state, dump_state, parse_state, render_memory_markdown
from gcm.portfolio import (
    apply_visibility,
    entry_from_state,
    merge_entries,
    parse_index,
    render_index_json,
    render_index_markdown,
)
from gcm.safety import SafetyEngine

log = logging.getLogger("gcm")


@dataclass
class RepoOutcome:
    repository: str
    status: str  # updated | unchanged | dry_run | skipped | deferred | error
    reason: str = ""
    files: list[str] = field(default_factory=list)
    commit: str | None = None
    mode: str | None = None
    cost_usd: float = 0.0


@dataclass
class RunReport:
    run_id: str
    started_at: str
    finished_at: str = ""
    dry_run: bool = False
    offline: bool = False
    model: str | None = None
    outcomes: list[RepoOutcome] = field(default_factory=list)
    discovery_skipped: list[tuple[str, str]] = field(default_factory=list)
    portfolio: RepoOutcome | None = None
    usage: dict = field(default_factory=dict)
    aborted: str | None = None

    @property
    def errors(self) -> list[RepoOutcome]:
        found = [o for o in self.outcomes if o.status == "error"]
        if self.portfolio and self.portfolio.status == "error":
            found.append(self.portfolio)
        return found

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for outcome in self.outcomes:
            counts[outcome.status] = counts.get(outcome.status, 0) + 1
        return counts

    def to_dict(self) -> dict:
        data = asdict(self)
        data["counts"] = self.counts()
        return data

    def markdown(self) -> str:
        mode = "dry run" if self.dry_run else "live"
        lines = [
            f"## GitHub Context Manager run `{self.run_id}`",
            "",
            f"- Mode: **{mode}**{' (offline, no LLM)' if self.offline else ''}; model: `{self.model or 'n/a'}`",
            "- Repositories: " + (", ".join(f"{k}: {v}" for k, v in sorted(self.counts().items())) or "none"),
            f"- Tokens: {self.usage.get('total_tokens', 0):,} "
            f"(input {self.usage.get('input_tokens', 0):,}, output {self.usage.get('output_tokens', 0):,})",
            f"- Estimated cost: ${self.usage.get('cost_usd', 0):.4f}",
        ]
        if self.aborted:
            lines.append(f"- **Run aborted:** {self.aborted}")
        if self.outcomes:
            lines += ["", "| Repository | Result | Detail |", "| --- | --- | --- |"]
            for o in self.outcomes:
                detail = o.reason or (", ".join(o.files) if o.files else "")
                if o.commit:
                    detail = f"`{o.commit[:10]}` {detail}"
                lines.append(f"| {o.repository} | {o.status} | {detail.replace('|', '/')} |")
        if self.portfolio:
            lines += ["", f"Portfolio: **{self.portfolio.status}** {self.portfolio.reason}"]
        return "\n".join(lines) + "\n"


class Runner:
    def __init__(self, config: Config, settings: Settings, *, auth: GitHubAppAuth | None = None,
                 grok: GrokClient | None = None, output_dir: str | os.PathLike[str] = "output"):
        self.config = config
        self.settings = settings
        self.run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        self.safety = SafetyEngine(config)
        self.model = settings.model_override or config.grok.model
        self.output_dir = Path(output_dir)

        settings.require_github()
        settings.require_grok()
        self.auth = auth or GitHubAppAuth(settings.app_id, settings.private_key, api_url=config.github.api_url)
        if grok is None and not settings.offline:
            grok = GrokClient(
                settings.xai_api_key, base_url=config.grok.api_url, model=self.model,
                timeout=config.grok.timeout_seconds, max_retries=config.grok.max_retries,
            )
        self.grok = None if settings.offline else grok
        self.audit = AuditLogger(
            config.resolve(config.audit.directory), self.run_id,
            extra_secrets=[settings.xai_api_key or "", settings.private_key or ""],
        )
        self.tracker = UsageTracker(config.budget, config.pricing)
        self.generator = MemoryGenerator(config, self.safety, self.tracker, self.grok)
        self.master = MasterPromptRenderer(config) if config.master_prompt.enabled else None
        self.report = RunReport(self.run_id, datetime.now(UTC).isoformat(), dry_run=settings.dry_run,
                                offline=settings.offline, model=None if settings.offline else self.model)
        self._states: dict[str, tuple[dict, Repository]] = {}

    # ----- run ----------------------------------------------------------------------------------

    def run(self) -> RunReport:
        self.audit.event(
            "run_started", version=__version__, dry_run=self.settings.dry_run, offline=self.settings.offline,
            force=self.settings.force, model=self.report.model, repositories=self.settings.repositories or "all",
        )
        try:
            if not self.config.enabled or os.environ.get("GCM_ENABLED", "").lower() == "false":
                self.report.aborted = "disabled by configuration (enabled: false / GCM_ENABLED=false)"
                self.audit.event("run_disabled", reason=self.report.aborted, level="warning")
                return self.report
            discovery = RepositoryDiscovery(
                self.auth, self.config.discovery, self.config.github.installation_ids, self.audit
            ).discover(self.settings.repositories or None)
            self.report.discovery_skipped = discovery.skipped
            for name, reason in discovery.skipped:
                if reason != "not_requested":
                    self.audit.event("repo_excluded", repo=name, reason=reason)
            self.audit.event("discovery_completed", selected=len(discovery.selected), excluded=len(discovery.skipped))

            for repo in discovery.selected:
                outcome = self._process_safely(repo)
                self.report.outcomes.append(outcome)
                if self.report.aborted:
                    break

            if self.config.portfolio.enabled and not self.report.aborted:
                retain = {r.full_name.lower() for r in discovery.selected}
                retain |= {n.lower() for n, reason in discovery.skipped if reason in ("run_limit", "not_requested")}
                self.report.portfolio = self._sync_portfolio(retain)
        except GCMError as exc:
            self.report.aborted = str(exc)
            self.audit.event("run_aborted", reason=str(exc), level="error")
        finally:
            self.report.usage = self.tracker.summary()
            self.report.finished_at = datetime.now(UTC).isoformat()
            self.audit.event("run_finished", counts=self.report.counts(), usage=self.report.usage,
                             aborted=self.report.aborted)
            self.audit.write_summary(self.report.to_dict(), self.report.markdown())
        return self.report

    def _process_safely(self, repo: Repository) -> RepoOutcome:
        name = repo.full_name
        try:
            return self.process(repo)
        except BudgetExceededError as exc:
            self.audit.event("repo_deferred", repo=name, reason=str(exc), level="warning")
            return RepoOutcome(name, "deferred", str(exc), cost_usd=self.tracker.repo_cost(name))
        except SafetyViolationError as exc:
            self.audit.event("safety_violation", repo=name, reason=str(exc), rule=exc.rule, path=exc.path,
                             level="error")
            return RepoOutcome(name, "error", f"safety: {exc}", cost_usd=self.tracker.repo_cost(name))
        except GrokAPIError as exc:
            if exc.status in (401, 403):
                self.report.aborted = f"xAI API rejected the credentials (HTTP {exc.status})"
            self.audit.event("llm_error", repo=name, reason=str(exc), level="error")
            return RepoOutcome(name, "error", str(exc), cost_usd=self.tracker.repo_cost(name))
        except (InvalidModelOutputError, GitHubAPIError, GCMError) as exc:
            self.audit.event("repo_error", repo=name, reason=str(exc), level="error")
            return RepoOutcome(name, "error", str(exc), cost_usd=self.tracker.repo_cost(name))

    # ----- per repository -----------------------------------------------------------------------

    def process(self, repo: Repository) -> RepoOutcome:
        name = repo.full_name
        client = self.auth.installation_client(repo.installation_id)
        engine = ContextEngine(client, self.config.context, self.safety)
        try:
            tree = engine.load_tree(repo)
        except ConflictError:
            self.audit.event("repo_skipped", repo=name, reason="empty repository")
            return RepoOutcome(name, "skipped", "empty repository")
        by_path = tree.by_path()

        if self.config.discovery.opt_out_file in by_path:
            self.audit.event("repo_skipped", repo=name, reason=f"opt-out file {self.config.discovery.opt_out_file}")
            return RepoOutcome(name, "skipped", "opted out")

        managed = self.safety.managed_file_paths()
        blocks = self.safety.block_file_paths()
        excluded = managed | blocks
        if self._is_portfolio_repo(repo):
            excluded |= self.safety.portfolio_paths()
        fingerprint = compute_fingerprint(tree.entries, excluded)

        existing: dict[str, str | None] = {}
        for path in sorted(managed | blocks):
            existing[path] = engine.read_text(repo, by_path[path]) if path in by_path else None
        for path in managed:
            content = existing.get(path)
            if content is not None and not self.safety.is_owned(path, content):
                raise SafetyViolationError(
                    f"{path} already exists and is not managed by github-context-manager", path=path,
                    rule="not_owned",
                )

        state = parse_state(existing.get(self.config.memory.state_path))
        reason = self._regeneration_reason(state, fingerprint)
        mode = state.get("generation", {}).get("mode") if state else None
        if reason:
            self.audit.event("memory_regeneration", repo=name, reason=reason)
            state, mode = self._generate_state(repo, engine, tree, fingerprint)
        if self.master:
            state["master_prompt"] = {"template_hash": self.master.hash, "target": self.config.master_prompt.target}

        desired = self._render_files(state, repo, existing)
        changed = {p: c for p, c in desired.items() if existing.get(p) != c}
        self._states[name.lower()] = (state, repo)
        if not changed:
            self.audit.event("repo_unchanged", repo=name, fingerprint=fingerprint[:12])
            return RepoOutcome(name, "unchanged", "up to date", mode=mode, cost_usd=self.tracker.repo_cost(name))

        for path, content in changed.items():
            self.safety.validate_write(path, content, existing.get(path), allowed_paths=managed, block_paths=blocks)
        self.safety.validate_commit(changed)

        if self.settings.dry_run:
            self._write_preview(repo, changed)
            self.audit.event("dry_run_changes", repo=name, files=sorted(changed))
            return RepoOutcome(name, "dry_run", "", sorted(changed), mode=mode, cost_usd=self.tracker.repo_cost(name))

        message = self._commit_message(state, changed, reason)
        result = Committer(client).commit_with_retry(
            repo.owner, repo.name, repo.default_branch, changed, message,
            base_commit=tree.head_sha, base_tree=tree.tree_sha,
        )
        self.audit.event("commit_created", repo=name, commit=result.sha, branch=repo.default_branch,
                         files=result.files)
        return RepoOutcome(name, "updated", "", result.files, result.sha, mode, self.tracker.repo_cost(name))

    def _regeneration_reason(self, state: dict | None, fingerprint: str) -> str | None:
        if self.settings.force:
            return "forced"
        if state is None:
            return "no existing memory"
        if state.get("schema_version") != MEMORY_SCHEMA_VERSION:
            return "memory schema changed"
        if state.get("source", {}).get("fingerprint") != fingerprint:
            return "repository content changed"
        if not self.settings.offline and state.get("generation", {}).get("mode") == "heuristic":
            return "upgrading heuristic memory to Grok"
        return None

    def _generate_state(self, repo: Repository, engine: ContextEngine, tree: RepoTree,
                        fingerprint: str) -> tuple[dict, str]:
        exclude = self.safety.managed_file_paths() | self.safety.block_file_paths()
        snapshot = engine.build(repo, tree, exclude_paths=exclude)
        classification = classify(snapshot)
        self.audit.event(
            "snapshot_built", repo=repo.full_name, files_analyzed=len(snapshot.files),
            estimated_tokens=snapshot.estimated_tokens, sensitive_skipped=len(snapshot.skipped_sensitive),
            redactions=snapshot.redactions, heuristic_category=classification.category,
            confidence=classification.confidence,
        )
        generated = self.generator.generate(snapshot, classification, offline=self.settings.offline)
        if generated.mode == "grok":
            self.audit.event(
                "llm_usage", repo=repo.full_name, model=generated.model, attempts=generated.attempts,
                input_tokens=generated.usage.input_tokens, output_tokens=generated.usage.output_tokens,
                cached_input_tokens=generated.usage.cached_input_tokens,
                reasoning_tokens=generated.usage.reasoning_tokens, cost_usd=round(generated.cost_usd, 6),
                dropped_paths=generated.dropped_paths,
            )
        state = build_state(
            snapshot=snapshot, fingerprint=fingerprint, classification=classification, generated=generated,
            master_prompt_hash=self.master.hash if self.master else None,
            master_prompt_target=self.config.master_prompt.target if self.master else None,
        )
        return state, generated.mode

    def _render_files(self, state: dict, repo: Repository, existing: dict[str, str | None]) -> dict[str, str]:
        files = {
            self.config.memory.state_path: dump_state(state),
            self.config.memory.memory_path: render_memory_markdown(self.config, state, repo),
        }
        if self.master:
            files[self.config.master_prompt.target] = self.master.render(state, repo)
            for path in self.safety.block_file_paths():
                files[path] = upsert_block(existing.get(path), self.master.agents_block())
        return files

    def _commit_message(self, state: dict, changed: dict[str, str], reason: str | None) -> str:
        generation = state.get("generation", {})
        what = "update repository memory" if reason else "sync master prompt"
        model = f" ({generation.get('model')})" if generation.get("model") else ""
        lines = [
            f"{self.config.commit.message_prefix} {what}".strip(),
            "",
            f"Reason: {reason or 'master prompt template changed or managed files differ'}",
            f"Source commit: {state.get('source', {}).get('commit', 'unknown')}",
            f"Generation: {generation.get('mode')}{model}",
            "Files: " + ", ".join(sorted(changed)),
            f"Run: {self.run_id} (github-context-manager {__version__})",
        ]
        return "\n".join(lines)

    def _write_preview(self, repo: Repository, files: dict[str, str]) -> None:
        base = self.output_dir / repo.owner / repo.name
        for path, content in files.items():
            target = (base / path).resolve()
            if not str(target).startswith(str(base.resolve())):
                raise SafetyViolationError(f"Preview path escapes output directory: {path}", path=path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    def _is_portfolio_repo(self, repo: Repository) -> bool:
        return self.config.portfolio.enabled and repo.full_name.lower() == self.config.portfolio.repository.lower()

    # ----- portfolio ----------------------------------------------------------------------------

    def _sync_portfolio(self, retain: set[str]) -> RepoOutcome:
        name = self.config.portfolio.repository
        owner, repo_name = name.split("/", 1)
        try:
            installation_id = self.auth.repo_installation_id(owner, repo_name)
            client = self.auth.installation_client(installation_id)
            info = client.get(f"/repos/{owner}/{repo_name}")
            branch = info.get("default_branch") or "main"
            directory = self.config.portfolio.directory.strip("/")
            json_path, md_path = f"{directory}/index.json", f"{directory}/INDEX.md"
            existing_json = client.get_file(owner, repo_name, json_path, ref=branch)
            existing_md = client.get_file(owner, repo_name, md_path, ref=branch)
            previous = parse_index(existing_json[0] if existing_json else None)
            fresh = {
                key: entry_from_state(state, repo, self.config.memory.memory_path)
                for key, (state, repo) in self._states.items()
            }
            entries = merge_entries(previous, fresh, retain)
            entries, omitted = apply_visibility(
                entries, bool(info.get("private")), self.config.portfolio.include_private_in_public_portfolio
            )
            desired = {json_path: render_index_json(entries, omitted), md_path: render_index_markdown(entries, omitted)}
            current = {json_path: existing_json[0] if existing_json else None,
                       md_path: existing_md[0] if existing_md else None}
            changed = {p: c for p, c in desired.items() if current[p] != c}
            if not changed:
                self.audit.event("portfolio_unchanged", repo=name, entries=len(entries))
                return RepoOutcome(name, "unchanged", f"{len(entries)} repositories indexed")
            allowed = self.safety.portfolio_paths()
            for path, content in changed.items():
                self.safety.validate_write(path, content, current[path], allowed_paths=allowed)
            if self.settings.dry_run:
                self._write_preview(Repository(owner, repo_name, installation_id), changed)
                self.audit.event("portfolio_dry_run", repo=name, files=sorted(changed), entries=len(entries))
                return RepoOutcome(name, "dry_run", f"{len(entries)} repositories indexed", sorted(changed))
            committer = Committer(client)
            head, tree = committer.head(owner, repo_name, branch)
            result = committer.commit_with_retry(
                owner, repo_name, branch, changed,
                f"{self.config.commit.message_prefix} update portfolio index ({len(entries)} repositories)\n\n"
                f"Run: {self.run_id} (github-context-manager {__version__})",
                base_commit=head, base_tree=tree,
            )
            self.audit.event("portfolio_committed", repo=name, commit=result.sha, entries=len(entries),
                             omitted_private=omitted)
            return RepoOutcome(name, "updated", f"{len(entries)} repositories indexed", result.files, result.sha)
        except GCMError as exc:
            self.audit.event("portfolio_error", repo=name, reason=str(exc), level="error")
            return RepoOutcome(name, "error", str(exc))


def report_json(report: RunReport) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
