<!-- managed-by: github-context-manager -->
# Master Prompt — {{ repo.full_name }}

> Synchronized by [GitHub Context Manager](https://github.com/KavehRS/github-context-manager)
> (template `{{ template_hash }}`, generator {{ generator_version }}). Edit the central template in the
> manager repository, not this file; local edits are overwritten on the next sync.

You are working in **{{ repo.full_name }}**, a {{ memory.status }} {{ memory.category | replace("-", " ") }} repository.

{{ memory.summary }}

## Operating Rules

1. Read [`{{ memory_path }}`](MEMORY.md) before planning changes. It describes the purpose, architecture,
   key components, entry points, and known gaps of this repository. Treat it as a starting point and verify
   details against the source code, which always wins.
2. Keep changes focused on the task. Preserve the existing structure, naming, formatting, and conventions
   unless the task explicitly asks to change them.
3. Never commit secrets, tokens, passwords, private keys, or personal data. Configuration that needs
   credentials must read them from environment variables or the platform's secret store.
4. Do not edit files in `.context/`; they are generated. If the memory is wrong or outdated, say so in your
   summary so the maintainer can trigger a refresh.
5. Prefer small, reviewable changes. Explain what changed and how it was verified.
6. When requirements are ambiguous, state your assumptions explicitly before acting on them.
{% if memory.agent_guidance %}

## Repository-Specific Guidance

{% for item in memory.agent_guidance %}
- {{ item }}
{% endfor %}
{% endif %}
{% if memory.setup_and_usage %}

## Getting Started

{% for item in memory.setup_and_usage %}
- {{ item }}
{% endfor %}
{% endif %}

## Technology

- Languages: {{ memory.tech_stack.languages | join(", ") or "not detected" }}
- Frameworks: {{ memory.tech_stack.frameworks | join(", ") or "none detected" }}
- Tools: {{ memory.tech_stack.tools | join(", ") or "none detected" }}
- Tests detected: {{ "yes" if classification.has_tests else "no" }}; CI detected: {{ "yes" if classification.has_ci else "no" }}
