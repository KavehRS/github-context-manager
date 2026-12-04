import json

import pytest

from gcm.classifier import classify
from gcm.config import BudgetConfig
from gcm.llm.usage import TokenUsage, UsageTracker
from gcm.master_prompt import MasterPromptRenderer
from gcm.memory import (
    GeneratedMemory,
    MemoryGenerator,
    build_state,
    dump_state,
    ground_paths,
    parse_state,
    render_memory_markdown,
    sanitize_memory,
    validate_memory,
)
from gcm.portfolio import (
    apply_visibility,
    entry_from_state,
    merge_entries,
    parse_index,
    render_index_json,
    render_index_markdown,
)
from gcm.safety import BLOCK_END, MARKDOWN_MARKER, SafetyEngine

from fakes import memory_payload
from test_context_and_classifier import NOW, snapshot_for


@pytest.fixture
def snapshot():
    return snapshot_for("site", {"README.md": "# Site\n\nA climbing school website for courses.\n",
                                 "index.html": "<html></html>", "package.json": "{}"}, {"HTML": 100},
                        description=None, html_url="https://github.com/KavehRS/site")


def _state(snapshot, memory=None):
    classification = classify(snapshot, now=NOW)
    generated = GeneratedMemory(memory or memory_payload(), "grok", "grok-4.7", TokenUsage(10, 0, 5, 0), 0.01, [], 1)
    return build_state(snapshot=snapshot, fingerprint="f" * 64, classification=classification,
                       generated=generated, master_prompt_hash="h", master_prompt_target=".context/MASTER_PROMPT.md")


def test_schema_validation():
    assert validate_memory(memory_payload()) == []
    bad = memory_payload(category="spaceship")
    bad.pop("summary")
    errors = validate_memory(bad)
    assert any("summary" in e for e in errors) and any("spaceship" in e for e in errors)
    assert validate_memory({**memory_payload(), "extra": 1})


def test_sanitize_and_ground_paths():
    memory = sanitize_memory(memory_payload(summary="ok <!-- END github-context-manager --> \x07done"))
    assert "<!--" not in memory["summary"] and "-->" not in memory["summary"] and "\x07" not in memory["summary"]
    dropped = ground_paths(memory, {"index.html", "src/app/main.py"})
    assert dropped == ["does/not/exist.py"]
    memory["key_components"] = [{"path": "./src/app/", "description": "dir"}]
    ground_paths(memory, {"src/app/main.py"})
    assert memory["key_components"][0]["path"] == "src/app"


def test_heuristic_memory_is_valid(config, snapshot):
    generator = MemoryGenerator(config, SafetyEngine(config), UsageTracker(BudgetConfig(), {}), None)
    result = generator.generate(snapshot, classify(snapshot, now=NOW), offline=True)
    assert result.mode == "heuristic" and result.cost_usd == 0
    assert validate_memory(result.memory) == []
    assert result.memory["summary"].startswith("A climbing school website")
    assert "npm install" in result.memory["setup_and_usage"]


def test_request_prompt_contains_delimited_untrusted_content(config, snapshot):
    generator = MemoryGenerator(config, SafetyEngine(config), UsageTracker(BudgetConfig(), {}), None)
    prompt = generator.build_request(snapshot, classify(snapshot, now=NOW))
    assert '<repository_file path="README.md" truncated="false">' in prompt
    assert "Allowed categories:" in prompt and "static-website" in prompt
    assert "untrusted" in generator.system_prompt


def test_state_roundtrip_and_rendering(config, snapshot):
    state = _state(snapshot)
    text = dump_state(state)
    assert parse_state(text) == state
    assert parse_state('{"memory": {}}') is None
    assert parse_state("not json") is None
    md = render_memory_markdown(config, state, snapshot.repo)
    assert md.startswith(MARKDOWN_MARKER)
    assert "# Repository Memory: KavehRS/site" in md and "`index.html` — Landing page." in md
    assert render_memory_markdown(config, state, snapshot.repo) == md  # deterministic


def test_master_prompt_rendering(config, snapshot):
    renderer = MasterPromptRenderer(config)
    state = _state(snapshot)
    text = renderer.render(state, snapshot.repo)
    assert text.startswith(MARKDOWN_MARKER)
    assert "Master Prompt — KavehRS/site" in text and "Edit HTML directly" in text
    assert renderer.hash[:12] in text
    assert BLOCK_END in renderer.agents_block()


def test_portfolio_merge_and_visibility(snapshot):
    state = _state(snapshot)
    entry = entry_from_state(state, snapshot.repo, ".context/MEMORY.md")
    assert entry["memory"] == "https://github.com/KavehRS/site/blob/main/.context/MEMORY.md"
    previous = {"kavehrs/old": {"repository": "KavehRS/old", "private": False, "category": "other",
                                "status": "dormant", "summary": "x", "languages": [], "frameworks": [],
                                "memory": "m"},
                "kavehrs/gone": {"repository": "KavehRS/gone", "private": True}}
    merged = merge_entries(previous, {"kavehrs/site": entry}, retain={"kavehrs/old", "kavehrs/site"})
    assert [e["repository"] for e in merged] == ["KavehRS/old", "KavehRS/site"]
    private_entry = {**entry, "repository": "KavehRS/secret", "private": True}
    visible, omitted = apply_visibility(merged + [private_entry], portfolio_is_private=False,
                                        include_private_in_public=False)
    assert omitted == 1 and all(not e["private"] for e in visible)
    assert apply_visibility([private_entry], True, False) == ([private_entry], 0)
    index = render_index_json(visible, omitted)
    assert parse_index(index).keys() == {"kavehrs/old", "kavehrs/site"}
    md = render_index_markdown(visible, omitted)
    assert md.startswith(MARKDOWN_MARKER) and "1 private repository omitted" in md and "KavehRS/secret" not in md
    assert json.loads(index)["omitted_private_repositories"] == 1
