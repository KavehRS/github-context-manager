Produce the repository memory for `{{ repo.full_name }}`.

<repository_metadata>
name: {{ repo.full_name }}
description: {{ repo.description or "(none)" }}
default_branch: {{ repo.default_branch }}
visibility: {{ "private" if repo.private else "public" }}
archived: {{ repo.archived | lower }}
fork: {{ repo.fork | lower }}
primary_language: {{ repo.language or "(unknown)" }}
topics: {{ repo.topics | join(", ") if repo.topics else "(none)" }}
license: {{ repo.license or "(none)" }}
last_push: {{ repo.pushed_at or "(unknown)" }}
languages_by_size: {% for lang in classification.languages %}{{ lang.name }} {{ lang.percent }}%{% if not loop.last %}, {% endif %}{% endfor %}

files_in_tree: {{ snapshot.tree.entries | length }}
</repository_metadata>

Heuristic classification (hint only): category={{ classification.category }} (confidence {{ classification.confidence }}), status={{ classification.status }}
Detected frameworks: {{ classification.frameworks | join(", ") or "(none)" }}
Detected tooling: {{ classification.tooling | join(", ") or "(none)" }}
Signals: {{ classification.signals | join("; ") or "(none)" }}
Has tests: {{ classification.has_tests | lower }}; has CI: {{ classification.has_ci | lower }}; has license: {{ classification.has_license | lower }}

Allowed categories: {{ categories | join(", ") }}
Allowed statuses: {{ statuses | join(", ") }}

<repository_tree truncated="{{ snapshot.tree_listing_truncated | lower }}">
{{ snapshot.tree_listing }}
</repository_tree>

<recent_commits>
{% for c in snapshot.commits %}
{{ c.date }} {{ c.sha }} {{ c.author }}: {{ c.message }}
{% else %}
(none)
{% endfor %}
</recent_commits>

{% if snapshot.skipped_sensitive %}
Note: {{ snapshot.skipped_sensitive | length }} sensitive file(s) (credentials, keys, environment files) exist but were not read.
{% endif %}
The following {{ snapshot.files | length }} file(s) were selected by priority (README, agent instructions, manifests, entry points, documentation, then source). Truncated files end early.

{% for f in snapshot.files %}
<repository_file path="{{ f.path }}" truncated="{{ f.truncated | lower }}">
{{ f.content }}
</repository_file>

{% endfor %}
Return the JSON repository memory now.
