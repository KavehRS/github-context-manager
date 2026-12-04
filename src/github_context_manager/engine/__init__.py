"""Context Engine: snapshot collection, classification, memory, Master Prompt sync, orchestration."""

from __future__ import annotations

from github_context_manager.engine.classifier import ProjectClassifier, heuristic_classify
from github_context_manager.engine.collector import LocalRepoCollector, RepositoryCollector
from github_context_manager.engine.master_prompt import (
    MasterPromptSynchronizer,
    extract_user_overrides,
    render_master_prompt_markdown,
)
from github_context_manager.engine.memory import (
    MemoryGenerator,
    render_context_json,
    render_memory_markdown,
)
from github_context_manager.engine.orchestrator import ContextEngine

__all__ = [
    "ContextEngine",
    "LocalRepoCollector",
    "MasterPromptSynchronizer",
    "MemoryGenerator",
    "ProjectClassifier",
    "RepositoryCollector",
    "extract_user_overrides",
    "heuristic_classify",
    "render_context_json",
    "render_master_prompt_markdown",
    "render_memory_markdown",
]
