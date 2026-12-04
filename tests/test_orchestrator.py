import json

import pytest

from gcm.config import Settings
from gcm.orchestrator import Runner
from gcm.safety import MARKDOWN_MARKER

from fakes import FakeRepo, memory_payload

SECRET = "ghp_" + "z" * 36


@pytest.fixture
def portfolio_repo(github):
    repo = github.add(FakeRepo("KavehRS", "github-context-manager", pushed_at="2026-12-01T00:00:00Z",
                               languages={"Python": 5000}))
    repo.commit({"README.md": "# github-context-manager\n\nManager.\n", "pyproject.toml": "[project]\nname='gcm'"})
    return repo


@pytest.fixture
def site(github):
    repo = github.add(FakeRepo("KavehRS", "skimo.info", languages={"HTML": 9000, "CSS": 1000},
                               description="Ski mountaineering website"))
    repo.commit({
        "README.md": "# skimo.info\n\nSki mountaineering website.\n",
        "index.html": "<html><body>Skimo</body></html>",
        "deploy.sh": f'TOKEN="{SECRET}"\n',
        ".env": "PASSWORD=hunter2",
    })
    return repo


def make_runner(config, settings, tmp_path, **overrides):
    values = {**settings.__dict__, **overrides}
    return Runner(config, Settings(**values), output_dir=tmp_path / "out")


def test_full_run_commits_memory_master_prompt_and_portfolio(config, settings, github, grok, site, portfolio_repo,
                                                              tmp_path):
    report = make_runner(config, settings, tmp_path).run()

    assert report.aborted is None, report.aborted
    assert {o.repository: o.status for o in report.outcomes} == {
        "KavehRS/skimo.info": "updated", "KavehRS/github-context-manager": "updated"}
    files = site.files()
    assert set(files) >= {".context/MEMORY.md", ".context/context.json", ".context/MASTER_PROMPT.md"}
    assert files["index.html"] == "<html><body>Skimo</body></html>"
    assert files[".context/MEMORY.md"].startswith(MARKDOWN_MARKER)
    state = json.loads(files[".context/context.json"])
    assert state["source"]["commit"] and state["generation"]["mode"] == "grok"
    # Hallucinated paths are removed before writing.
    assert all(c["path"] != "does/not/exist.py" for c in state["memory"]["key_components"])

    # Secrets never reach the model; sensitive files are not read at all.
    sent = json.dumps(grok.requests)
    assert SECRET not in sent and "hunter2" not in sent and "[REDACTED]" in sent
    assert all(r["store"] is False for r in grok.requests)

    # Commit message and portfolio index.
    head = site.commits[site.ref]
    assert head["message"].startswith("chore(context): update repository memory")
    portfolio = portfolio_repo.files()
    index = json.loads(portfolio["portfolio/index.json"])
    assert [e["repository"] for e in index["repositories"]] == ["KavehRS/github-context-manager",
                                                                 "KavehRS/skimo.info"]
    assert report.portfolio.status == "updated"

    # Usage and cost accounting (2 calls x (10k in incl. 2k cached, 1.5k out) at grok-4.7 pricing).
    assert report.usage["calls"] == 2
    assert report.usage["cost_usd"] == pytest.approx(2 * (8000 * 2 + 2000 * 0.5 + 1500 * 6) / 1e6)

    # Audit log is redacted JSONL.
    audit_files = list((tmp_path / "audit").glob("audit-*.jsonl"))
    events = [json.loads(line) for line in audit_files[0].read_text().splitlines()]
    kinds = {e["event"] for e in events}
    assert {"run_started", "snapshot_built", "llm_usage", "commit_created", "portfolio_committed",
            "run_finished"} <= kinds
    assert settings.xai_api_key not in audit_files[0].read_text()
    assert (tmp_path / "audit" / f"summary-{report.run_id}.md").exists()


def test_second_run_is_idempotent_and_free(config, settings, github, grok, site, portfolio_repo, tmp_path):
    make_runner(config, settings, tmp_path).run()
    writes, calls = len(github.writes), len(grok.requests)
    report = make_runner(config, settings, tmp_path).run()
    assert [o.status for o in report.outcomes] == ["unchanged", "unchanged"]
    assert report.portfolio.status == "unchanged"
    assert len(github.writes) == writes and len(grok.requests) == calls


def test_content_change_triggers_regeneration(config, settings, github, grok, site, portfolio_repo, tmp_path):
    make_runner(config, settings, tmp_path).run()
    site.commit({"about.html": "<html>About</html>"})
    calls = len(grok.requests)
    report = make_runner(config, settings, tmp_path, repositories=["KavehRS/skimo.info"]).run()
    assert [o.status for o in report.outcomes] == ["updated"]
    assert len(grok.requests) == calls + 1
    # Portfolio keeps the repository that was not part of this run.
    index = json.loads(portfolio_repo.files()["portfolio/index.json"])
    assert len(index["repositories"]) == 2


def test_master_prompt_template_change_resyncs_without_llm(config, settings, github, grok, site, portfolio_repo,
                                                           tmp_path):
    make_runner(config, settings, tmp_path).run()
    template = tmp_path / "master.md"
    template.write_text("<!-- managed-by: github-context-manager -->\n# New rules for {{ repo.full_name }}\n")
    config.master_prompt.template = str(template)
    calls = len(grok.requests)
    report = make_runner(config, settings, tmp_path).run()
    assert [o.status for o in report.outcomes] == ["updated", "updated"]
    assert len(grok.requests) == calls
    assert site.files()[".context/MASTER_PROMPT.md"].endswith("# New rules for KavehRS/skimo.info\n")
    assert site.commits[site.ref]["message"].startswith("chore(context): sync master prompt")


def test_dry_run_writes_previews_only(config, settings, github, grok, site, portfolio_repo, tmp_path):
    report = make_runner(config, settings, tmp_path, dry_run=True).run()
    assert [o.status for o in report.outcomes] == ["dry_run", "dry_run"]
    assert github.writes == []
    preview = tmp_path / "out" / "KavehRS" / "skimo.info" / ".context" / "MEMORY.md"
    assert preview.read_text().startswith(MARKDOWN_MARKER)


def test_offline_mode_uses_heuristics_then_upgrades(config, settings, github, grok, site, portfolio_repo, tmp_path):
    report = make_runner(config, settings, tmp_path, offline=True, xai_api_key=None).run()
    assert [o.mode for o in report.outcomes] == ["heuristic", "heuristic"]
    assert grok.requests == [] and report.usage["cost_usd"] == 0
    report = make_runner(config, settings, tmp_path).run()
    assert [o.mode for o in report.outcomes] == ["grok", "grok"]


def test_unowned_managed_file_is_never_overwritten(config, settings, github, grok, site, portfolio_repo, tmp_path):
    site.commit({".context/MEMORY.md": "# My own notes"})
    report = make_runner(config, settings, tmp_path, repositories=["KavehRS/skimo.info"]).run()
    outcome = report.outcomes[0]
    assert outcome.status == "error" and "not managed" in outcome.reason
    assert site.files()[".context/MEMORY.md"] == "# My own notes"
    assert grok.requests == []


def test_opt_out_archived_fork_and_empty(config, settings, github, grok, site, portfolio_repo, tmp_path):
    site.commit({".gcm-ignore": ""})
    github.add(FakeRepo("KavehRS", "old", archived=True)).commit({"a.txt": "x"})
    github.add(FakeRepo("KavehRS", "forked", fork=True)).commit({"a.txt": "x"})
    github.add(FakeRepo("KavehRS", "empty"))
    report = make_runner(config, settings, tmp_path).run()
    statuses = {o.repository: (o.status, o.reason) for o in report.outcomes}
    assert statuses["KavehRS/skimo.info"] == ("skipped", "opted out")
    skipped = dict(report.discovery_skipped)
    assert skipped == {"KavehRS/old": "archived", "KavehRS/forked": "fork", "KavehRS/empty": "empty"}


def test_budget_exhaustion_defers_repositories(make_config, settings, github, grok, site, portfolio_repo, tmp_path):
    config = make_config(budget={"max_cost_usd_per_run": 0.05, "max_cost_usd_per_repo": 0.04})
    report = make_runner(config, settings, tmp_path).run()
    statuses = [o.status for o in report.outcomes]
    assert statuses.count("updated") == 1 and statuses.count("deferred") == 1
    assert report.usage["cost_usd"] <= 0.05


def test_invalid_model_output_retries_once(config, settings, github, grok, site, portfolio_repo, tmp_path):
    from fakes import FakeGrok

    grok.queue = [(200, FakeGrok.response(memory_payload(category="spaceship")))]
    report = make_runner(config, settings, tmp_path, repositories=["KavehRS/skimo.info"]).run()
    assert report.outcomes[0].status == "updated"
    assert "Your previous answer was rejected" in grok.requests[1]["input"][1]["content"]
    assert report.usage["calls"] == 2


def test_xai_auth_failure_aborts_run(config, settings, github, grok, site, portfolio_repo, tmp_path):
    grok.queue = [(401, {"error": "bad key"})]
    report = make_runner(config, settings, tmp_path).run()
    assert report.aborted and "401" in report.aborted
    assert len(report.outcomes) == 1 and report.portfolio is None


def test_agents_md_block_preserves_user_content(make_config, settings, github, grok, site, portfolio_repo, tmp_path):
    config = make_config(master_prompt={"agents_md_block": True})
    site.commit({"AGENTS.md": "# Agent rules\n\nAlways be careful.\n"})
    make_runner(config, settings, tmp_path, repositories=["KavehRS/skimo.info"]).run()
    agents = site.files()["AGENTS.md"]
    assert agents.startswith("# Agent rules\n\nAlways be careful.\n")
    assert "BEGIN github-context-manager" in agents and ".context/MASTER_PROMPT.md" in agents


def test_private_repos_omitted_from_public_portfolio(config, settings, github, grok, site, portfolio_repo, tmp_path):
    github.add(FakeRepo("KavehRS", "private-thing", private=True)).commit({"README.md": "# secret project"})
    make_runner(config, settings, tmp_path).run()
    index = json.loads(portfolio_repo.files()["portfolio/index.json"])
    assert "KavehRS/private-thing" not in [e["repository"] for e in index["repositories"]]
    assert index["omitted_private_repositories"] == 1
    assert ".context/MEMORY.md" in github.repos["kavehrs/private-thing"].files()


def test_disabled_config_does_nothing(make_config, settings, github, grok, site, tmp_path):
    report = make_runner(make_config(enabled=False), settings, tmp_path).run()
    assert report.aborted.startswith("disabled") and github.writes == []
