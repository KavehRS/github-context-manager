"""Master Prompt synchronization: renders the central template into each repository."""

from __future__ import annotations

from gcm import __version__
from gcm.config import Config
from gcm.safety import BLOCK_BEGIN, BLOCK_END, MARKDOWN_MARKER
from gcm.templating import load_template_source, render, sha256


class MasterPromptRenderer:
    def __init__(self, config: Config):
        self.config = config
        self.source = load_template_source(config.resolve(config.master_prompt.template))
        # Any edit to the template (or a new generator release) re-syncs every repository.
        self.hash = sha256(self.source, __version__)

    def render(self, state: dict, repo) -> str:
        body = render(
            self.source,
            repo=repo,
            state=state,
            memory=state["memory"],
            classification=state["classification"],
            memory_path=self.config.memory.memory_path,
            state_path=self.config.memory.state_path,
            master_prompt_path=self.config.master_prompt.target,
            template_hash=self.hash[:12],
            generator_version=__version__,
        )
        if MARKDOWN_MARKER not in body[:500]:
            body = MARKDOWN_MARKER + "\n" + body
        return body.rstrip() + "\n"

    def agents_block(self) -> str:
        mp = self.config.master_prompt
        return (
            f"{BLOCK_BEGIN}\n"
            "## Repository context (maintained automatically)\n\n"
            f"Before making changes, read [`{mp.target}`]({mp.target}) (operating rules) and "
            f"[`{self.config.memory.memory_path}`]({self.config.memory.memory_path}) (repository memory).\n"
            f"{BLOCK_END}"
        )


def upsert_block(existing: str | None, block: str) -> str:
    """Insert or replace the managed block, leaving everything outside it untouched."""
    if not existing:
        return block + "\n"
    if BLOCK_BEGIN in existing and BLOCK_END in existing:
        head, rest = existing.split(BLOCK_BEGIN, 1)
        _, tail = rest.split(BLOCK_END, 1)
        return head + block + tail
    return existing.rstrip("\n") + "\n\n" + block + "\n"
