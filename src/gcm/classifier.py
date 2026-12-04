"""Deterministic project classification from repository structure, manifests, and metadata."""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from gcm.context_engine import RepoSnapshot, extension

CATEGORIES = [
    "web-application", "static-website", "api-service", "library", "cli-tool", "data-pipeline",
    "web-scraper", "data-analysis", "machine-learning", "database", "infrastructure", "mobile-app",
    "desktop-app", "browser-extension", "documentation", "profile", "configuration", "learning-exercise",
    "other",
]

STATUSES = ["active", "maintained", "dormant", "archived", "experimental", "unknown"]

# dependency name -> (display name, kind)
PYTHON_PACKAGES = {
    "django": ("Django", "web"), "flask": ("Flask", "web"), "fastapi": ("FastAPI", "api"),
    "starlette": ("Starlette", "api"), "streamlit": ("Streamlit", "web"), "dash": ("Dash", "web"),
    "scrapy": ("Scrapy", "scrape"), "beautifulsoup4": ("BeautifulSoup", "scrape"), "bs4": ("BeautifulSoup", "scrape"),
    "selenium": ("Selenium", "scrape"), "playwright": ("Playwright", "scrape"), "lxml": ("lxml", "scrape"),
    "pandas": ("pandas", "data"), "numpy": ("NumPy", "data"), "polars": ("Polars", "data"),
    "matplotlib": ("Matplotlib", "data"), "networkx": ("NetworkX", "data"), "jupyter": ("Jupyter", "data"),
    "scikit-learn": ("scikit-learn", "ml"), "sklearn": ("scikit-learn", "ml"), "tensorflow": ("TensorFlow", "ml"),
    "torch": ("PyTorch", "ml"), "transformers": ("Transformers", "ml"), "keras": ("Keras", "ml"),
    "sqlalchemy": ("SQLAlchemy", "db"), "pyodbc": ("pyodbc", "db"), "psycopg2": ("psycopg2", "db"),
    "pymongo": ("PyMongo", "db"), "airflow": ("Airflow", "pipeline"), "apache-airflow": ("Airflow", "pipeline"),
    "celery": ("Celery", "pipeline"), "prefect": ("Prefect", "pipeline"), "click": ("Click", "cli"),
    "typer": ("Typer", "cli"), "ansible": ("Ansible", "infra"), "zeep": ("Zeep (SOAP)", "api"),
    "spyne": ("Spyne (SOAP)", "api"), "requests": ("requests", "http"), "pytest": ("pytest", "test"),
}

JS_PACKAGES = {
    "react": ("React", "frontend"), "next": ("Next.js", "frontend"), "vue": ("Vue", "frontend"),
    "nuxt": ("Nuxt", "frontend"), "@angular/core": ("Angular", "frontend"), "svelte": ("Svelte", "frontend"),
    "jquery": ("jQuery", "frontend"), "bootstrap": ("Bootstrap", "frontend"),
    "tailwindcss": ("Tailwind CSS", "frontend"), "express": ("Express", "api"), "koa": ("Koa", "api"),
    "fastify": ("Fastify", "api"), "@nestjs/core": ("NestJS", "api"),
    "electron": ("Electron", "desktop"), "react-native": ("React Native", "mobile"), "expo": ("Expo", "mobile"),
    "puppeteer": ("Puppeteer", "scrape"), "cheerio": ("Cheerio", "scrape"), "vite": ("Vite", "tool"),
    "webpack": ("webpack", "tool"), "typescript": ("TypeScript", "tool"), "jest": ("Jest", "test"),
    "vitest": ("Vitest", "test"), "mongoose": ("Mongoose", "db"), "prisma": ("Prisma", "db"),
}

DOC_EXTENSIONS = {"md", "rst", "txt", "adoc"}
LEARNING_WORDS = re.compile(
    r"(?i)(^|[-_.])(test\d*|practice|tutorial|exercise|sample|demo|playground|learn)([-_.\d]|$)"
)
SCRAPER_WORDS = re.compile(r"(?i)(crawler|scraper|spider|gader|gatherer)")


@dataclass
class Classification:
    category: str
    confidence: float
    status: str
    languages: list[dict] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    tooling: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    has_readme: bool = False
    has_tests: bool = False
    has_ci: bool = False
    has_docker: bool = False
    has_license: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def activity_status(pushed_at: str | None, archived: bool, now: datetime | None = None) -> str:
    if archived:
        return "archived"
    if not pushed_at:
        return "unknown"
    now = now or datetime.now(UTC)
    try:
        pushed = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
    except ValueError:
        return "unknown"
    days = (now - pushed).days
    if days <= 90:
        return "active"
    if days <= 365:
        return "maintained"
    return "dormant"


PYTHON_MANIFESTS = {"requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py", "setup.cfg",
                    "pipfile", "environment.yml"}
REQUIREMENT_RE = re.compile(r"""(?im)^[\s"'\-]*([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~;"',]|$)""")
IMPORT_RE = re.compile(r"(?m)^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)")


def _python_deps(contents: dict[str, str]) -> set[str]:
    names = set()
    for path, text in contents.items():
        base = posixpath.basename(path)
        if base in PYTHON_MANIFESTS:
            names.update(m.group(1).lower().replace("_", "-") for m in REQUIREMENT_RE.finditer(text))
        elif path.endswith((".py", ".ipynb")):
            names.update(m.group(1).lower() for m in IMPORT_RE.finditer(text.replace('\\n"', "\n").replace('"', "")))
    return names


def _js_manifest(text: str) -> dict:
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, ValueError):
        return {}


def classify(snapshot: RepoSnapshot, now: datetime | None = None) -> Classification:
    repo = snapshot.repo
    paths = snapshot.paths
    lower_paths = [p.lower() for p in paths]
    basenames = {posixpath.basename(p) for p in lower_paths}
    contents = {f.path.lower(): f.content for f in snapshot.files}
    scores: dict[str, float] = dict.fromkeys(CATEGORIES, 0.0)
    signals: list[str] = []
    frameworks: dict[str, str] = {}
    tooling: set[str] = set()

    # --- languages --------------------------------------------------------------------------
    total_bytes = sum(snapshot.languages.values()) or 1
    languages = [
        {"name": name, "percent": round(100 * size / total_bytes, 1)}
        for name, size in sorted(snapshot.languages.items(), key=lambda kv: -kv[1])
    ]
    lang_share = {item["name"].lower(): item["percent"] / 100 for item in languages}
    markup_share = sum(lang_share.get(k, 0) for k in ("html", "css", "scss", "sass", "less"))
    sql_share = sum(lang_share.get(k, 0) for k in ("tsql", "plsql", "sql", "plpgsql"))

    # --- dependency detection ---------------------------------------------------------------
    python_text = "\n".join(text for path, text in contents.items() if posixpath.basename(path) in PYTHON_MANIFESTS)
    for dep in _python_deps(contents):
        if dep in PYTHON_PACKAGES:
            name, kind = PYTHON_PACKAGES[dep]
            frameworks[name] = kind

    package_json = next((text for path, text in contents.items() if posixpath.basename(path) == "package.json"), None)
    pkg = _js_manifest(package_json) if package_json else {}
    js_deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    for dep in js_deps:
        if dep.lower() in JS_PACKAGES:
            name, kind = JS_PACKAGES[dep.lower()]
            frameworks[name] = kind

    def has(*names: str) -> bool:
        return any(n in basenames for n in names)

    def kinds(kind: str) -> bool:
        return kind in frameworks.values()

    if has("_config.yml") and (has("gemfile") or any(p.startswith(("_layouts/", "_posts/", "_includes/"))
                                                    for p in lower_paths)):
        frameworks["Jekyll"] = "static"
    if has("hugo.toml") or (has("config.toml") and any(p.startswith("layouts/") for p in lower_paths)):
        frameworks["Hugo"] = "static"
    if has("mkdocs.yml"):
        frameworks["MkDocs"] = "docs"
    if has("dockerfile") or any(b.startswith("dockerfile.") for b in basenames):
        tooling.add("Docker")
    if has("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        tooling.add("Docker Compose")
    if any(p.endswith(".tf") for p in lower_paths):
        tooling.add("Terraform")
    if has("ansible.cfg") or any("playbook" in p for p in lower_paths) or "Ansible" in frameworks:
        tooling.add("Ansible")
    if has("chart.yaml"):
        tooling.add("Helm")
    if any("prometheus" in p for p in lower_paths):
        tooling.add("Prometheus")
    if any("grafana" in p for p in lower_paths):
        tooling.add("Grafana")
    if any(p.startswith(".github/workflows/") for p in lower_paths):
        tooling.add("GitHub Actions")
    if has("pubspec.yaml"):
        frameworks["Flutter"] = "mobile"

    # --- category scoring -------------------------------------------------------------------
    source_files = [p for p in lower_paths if extension(p) not in DOC_EXTENSIONS | {"", "json", "yml", "yaml"}]
    doc_files = [p for p in lower_paths if extension(p) in DOC_EXTENSIONS]

    if repo.name.lower() == repo.owner.lower():
        scores["profile"] += 5
        signals.append("repository name equals owner (GitHub profile README)")
    if paths and len(doc_files) / len(paths) >= 0.7 and len(source_files) <= 3:
        scores["documentation"] += 3
        signals.append("mostly documentation files")
    if re.match(r"(?i)^(awesome|books?|notes|docs?)([-_]|$)", repo.name):
        scores["documentation"] += 2
        signals.append("documentation-style repository name")

    if kinds("static") or has("cname"):
        scores["static-website"] += 3
        signals.append("static site generator or CNAME present")
    if markup_share >= 0.5 and not (kinds("api") or kinds("web")):
        scores["static-website"] += 2.5
        signals.append(f"HTML/CSS make up {markup_share:.0%} of code")
    if "index.html" in basenames and not kinds("frontend"):
        scores["static-website"] += 1

    if kinds("frontend") and (kinds("api") or kinds("web")):
        scores["web-application"] += 3
    elif kinds("frontend"):
        scores["web-application"] += 2.5
    if kinds("web"):
        scores["web-application"] += 2.5
        signals.append("server-side web framework detected")
    if kinds("api"):
        scores["api-service"] += 3
        signals.append("API framework detected")
    if re.search(r"(?i)(^|[-_])(api|soap|rest|service)([-_]|$)", repo.name):
        scores["api-service"] += 1.5

    if kinds("scrape") or SCRAPER_WORDS.search(repo.name):
        scores["web-scraper"] += 3 if kinds("scrape") else 2
        signals.append("scraping libraries or crawler naming")
    if kinds("pipeline"):
        scores["data-pipeline"] += 3
    notebooks = [p for p in lower_paths if p.endswith(".ipynb")]
    if notebooks:
        scores["data-analysis"] += 2 + min(len(notebooks), 5) * 0.3
        signals.append(f"{len(notebooks)} Jupyter notebook(s)")
    if kinds("data") and not (kinds("web") or kinds("api")):
        scores["data-analysis"] += 1.5
    if kinds("ml"):
        scores["machine-learning"] += 3
        signals.append("machine-learning libraries detected")
    if sql_share >= 0.5 or (paths and sum(p.endswith(".sql") for p in lower_paths) / len(paths) >= 0.4):
        scores["database"] += 4
        signals.append("SQL dominates the codebase")
    elif kinds("db"):
        scores["database"] += 0.5

    infra = {"Docker", "Docker Compose", "Terraform", "Ansible", "Helm", "Prometheus", "Grafana"} & tooling
    if infra:
        scores["infrastructure"] += 1 + len(infra)
        if len(source_files) <= max(5, len(infra) * 2):
            scores["infrastructure"] += 2
        signals.append("infrastructure tooling: " + ", ".join(sorted(infra)))
    if re.search(r"(?i)(docker|ansible|terraform|k8s|kubernetes|monitoring|infra|devops)", repo.name):
        scores["infrastructure"] += 1.5

    manifest_json = next((t for p, t in contents.items() if posixpath.basename(p) == "manifest.json"), "")
    if '"manifest_version"' in manifest_json:
        scores["browser-extension"] += 5
        signals.append("browser extension manifest")
    if kinds("mobile") or any(p.startswith(("android/", "ios/")) for p in lower_paths):
        scores["mobile-app"] += 3
    if kinds("desktop"):
        scores["desktop-app"] += 3
    pyproject = next((t for p, t in contents.items() if posixpath.basename(p) == "pyproject.toml"), "")
    if kinds("cli") or "[project.scripts]" in pyproject or "console_scripts" in python_text or pkg.get("bin"):
        scores["cli-tool"] += 2.5
        signals.append("command-line entry point declared")
    if (pyproject or has("setup.py") or (pkg.get("main") and not kinds("frontend"))) and not (
        kinds("web") or kinds("api")
    ):
        scores["library"] += 1.5
    if LEARNING_WORDS.search(repo.name):
        scores["learning-exercise"] += 1.5
        signals.append("practice/test-style repository name")
    config_like = {"yml", "yaml", "json", "toml", "ini", "cfg", ""} | DOC_EXTENSIONS
    if paths and len(paths) <= 5 and all(extension(p) in config_like for p in lower_paths) \
            and not scores["documentation"]:
        scores["configuration"] += 1.5

    best = max(scores.items(), key=lambda kv: kv[1])
    total = sum(scores.values())
    if best[1] <= 0:
        category, confidence = "other", 0.2
    else:
        category, confidence = best[0], round(min(0.95, 0.35 + 0.6 * best[1] / total), 2)

    has_tests = any(
        p.startswith(("test/", "tests/", "spec/", "__tests__/")) or "/tests/" in p
        or re.search(r"(^|/)(test_[^/]+\.py|[^/]+_test\.(py|go)|[^/]+\.(test|spec)\.[jt]sx?)$", p)
        for p in lower_paths
    )
    status = activity_status(repo.pushed_at, repo.archived, now)
    if status in ("active", "maintained") and category == "learning-exercise":
        status = "experimental"

    return Classification(
        category=category,
        confidence=confidence,
        status=status,
        languages=languages[:8],
        frameworks=sorted(frameworks),
        tooling=sorted(tooling),
        signals=signals,
        has_readme=any(p.startswith("readme") for p in lower_paths),
        has_tests=bool(has_tests),
        has_ci=any(p.startswith((".github/workflows/", ".gitlab-ci", ".circleci/")) for p in lower_paths)
        or "jenkinsfile" in basenames,
        has_docker="Docker" in tooling,
        has_license=any(posixpath.basename(p).startswith(("license", "licence", "copying")) for p in lower_paths)
        or bool(repo.license and repo.license != "NOASSERTION"),
    )
