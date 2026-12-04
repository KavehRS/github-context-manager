Synthesize the canonical repository-specific Master Prompt for AI coding assistants working inside this repository.

The output will be rendered into `.context/MASTER_PROMPT.md`. It must give any future AI assistant clear, actionable, repository-accurate guidance without leaking secrets or inventing non-existent tools/commands.

Produce structured JSON containing:
- `role_definition`: concise role framing tailored to this repository's domain and stack.
- `repository_purpose`: short factual summary of the repository's objective and scope.
- `tech_stack_and_constraints`: concrete languages, frameworks, runtime constraints, and architectural boundaries.
- `coding_standards`: concrete style, typing, modularity, and safety rules evidenced in the repo.
- `testing_and_validation`: exact test, lint, and validation expectations observed in the repo (or note if absent).
- `protected_boundaries`: files, modules, or operational invariants that must be handled with extra care.
- `workflow_instructions`: step-by-step guidance for making safe, clean changes in this repository.
- `non_goals_and_guardrails`: explicit list of actions an assistant must avoid in this repository.

<project_classification>
$classification_json
</project_classification>

<repository_memory>
$memory_json
</repository_memory>

<existing_master_prompt>
$existing_master_prompt
</existing_master_prompt>
