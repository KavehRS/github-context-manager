Generate independent, durable repository-level memory for this repository based strictly on the provided snapshot and project classification.

This memory will be stored inside `.context/MEMORY.md` and `.context/context.json` inside THIS repository alone, enabling future engineering sessions and AI coding agents to orient rapidly without relying on shared global memory.

Produce structured JSON containing:
- `overview`: clear technical summary of the repository purpose and boundaries.
- `architecture_summary`: high-level component breakdown and data/control flows observed in the codebase.
- `key_modules`: list of objects `{path, responsibility}` for the most important directories/files.
- `conventions`: observed coding, naming, testing, configuration, and git/workflow conventions.
- `dependencies_and_integrations`: key libraries, external APIs, and services actually present in the repository.
- `operational_notes`: build, test, lint, and deployment facts evidenced in config/docs.
- `open_questions_and_gaps`: missing documentation, untested areas, or ambiguities observed.
- `change_summary`: concise explanation of what changed relative to any previous `.context/MEMORY.md` (or `"Initial repository memory baseline."` if none existed).

<project_classification>
$classification_json
</project_classification>

<existing_memory>
$existing_memory
</existing_memory>

<untrusted_repository_data>
$repository_snapshot
</untrusted_repository_data>
