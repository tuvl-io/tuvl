"""The upgrade items between tuvl versions, one :class:`Step` each.

A step names the version that introduced it (``since``; empty for project state every upgrade
checks), how it is done (``kind``), a deterministic check that returns applies / not applies /
cannot tell with evidence, and what to do. ``auto`` steps are applied by ``tuvl upgrade project``
(``fix`` names the fixer in :mod:`tuvl_insight.upgrade.apply`); ``edit`` steps are file edits for
the developer or their coding agent (``--agent``); ``person`` steps belong to a person: a database,
a host, an approval, an environment.

The items follow CHANGELOG.md's "Read before upgrading" lists of 2.1.0, 2.1.1, 2.2.0, 2.3.0 and 2.3.1.
"""

from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from tuvl_insight.upgrade.project import Evidence, Finding, Project, file_line

Kind = Literal["auto", "edit", "person"]

#: Extras of `tuvl` that 2.1.0 removed; `standard` replaces them.
REMOVED_EXTRAS = frozenset({"codegen", "test", "tui", "review", "pdf"})
#: Tooling modules that 2.1.0 moved from `tuvl.<name>` to `tuvl_insight.<name>`.
MOVED_MODULES = (
    "spec",
    "specgen",
    "taskrun",
    "codegen",
    "coding_agents",
    "skills",
    "review",
    "audit",
    "uispec",
    "tui",
    "devmcp",
    "devtelemetry",
    "testing",
    "gitflow",
    "gitutil",
    "shipgate",
    "shiparchive",
    "validate",
    "lock",
)
STRUCTURED_TYPES = ("guardrail", "judge", "rules", "hook", "mcp")


@dataclass(frozen=True)
class Step:
    id: str
    since: str
    title: str
    kind: Kind
    check: Callable[[Project], Finding]
    action: str
    fix: str = ""
    #: no pre-release of ``since`` had the change, so a project on one of them is still before it
    final_only: bool = False

    def in_range(self, current: Version | None, target: Version) -> bool:
        """Whether an upgrade from *current* to *target* crosses this item (always when unknown)."""
        if not self.since:
            return True
        since = Version(self.since)
        if self.final_only:
            return target >= since and (current is None or current < since)
        if Version(target.base_version) < since:
            return False
        return current is None or Version(current.base_version) < since


def _found(evidence: list[Evidence], detail: str = "") -> Finding:
    return Finding("applies" if evidence else "not_applies", detail, evidence)


def _toolchain_version() -> Version | None:
    try:
        return Version(importlib.metadata.version("tuvl-insight"))
    except (importlib.metadata.PackageNotFoundError, InvalidVersion):
        return None


# ── the engine pin ────────────────────────────────────────────────────────────────────────────


def wanted_requirement(req: Requirement, target: Version) -> str:
    """*req* moved to *target*: the same package, extras and marker, ``>=target`` (``==`` stays ``==``)."""
    extras = set(req.extras)
    if canonicalize_name(req.name) == "tuvl" and extras & REMOVED_EXTRAS:
        extras = (extras - REMOVED_EXTRAS) | {"standard"}
    op = "==" if any(s.operator in ("==", "===") for s in req.specifier) else ">="
    out = req.name + (f"[{','.join(sorted(extras))}]" if extras else "") + f"{op}{target}"
    return out + (f"; {req.marker}" if req.marker else "")


def pin_problems(project: Project) -> list[tuple[Evidence, str]]:
    """``(where, the requirement it should be)`` for each engine pin to change, plus missing ones."""
    out = []
    target = project.target
    for pin in project.pins:
        req = pin.requirement
        floors = [s.version for s in req.specifier if s.operator in (">=", "==", "~=", "===", ">")]
        ok = (
            req.specifier.contains(target, prereleases=True)
            and floors
            and all(_same(v, target) for v in floors)
            and not (set(req.extras) & REMOVED_EXTRAS)
        )
        if not ok:
            want = wanted_requirement(req, target)
            out.append((Evidence("pyproject.toml", pin.line, f'"{pin.raw}" → "{want}"'), want))
    if target.is_prerelease:
        # uv takes a pre-release only of a package whose own requirement names one: tuvl-insight
        # comes in through the `standard` extra, so it needs its own line beside tuvl[standard].
        tables = {p.table for p in project.pins if canonicalize_name(p.requirement.name) == "tuvl"}
        for table in sorted(tables):
            names = {
                canonicalize_name(p.requirement.name) for p in project.pins if p.table == table
            }
            standard = [
                p for p in project.pins if p.table == table and "standard" in p.requirement.extras
            ]
            if standard and "tuvl-insight" not in names:
                want = f"tuvl-insight>={target}"
                out.append(
                    (
                        Evidence("pyproject.toml", standard[0].line, f'add "{want}" ({table})'),
                        want,
                    )
                )
    return out


def _same(text: str, target: Version) -> bool:
    try:
        return Version(text) == target
    except InvalidVersion:
        return False


def check_pin(project: Project) -> Finding:
    if project.pyproject is None:
        return Finding(
            "unknown",
            "no readable pyproject.toml: pin tuvl[standard] and tuvl-insight to the target where this "
            "project declares its dependencies",
        )
    if not project.pins:
        return Finding("unknown", "pyproject.toml names neither tuvl nor tuvl-insight")
    problems = pin_problems(project)
    return _found([e for e, _ in problems], "tuvl and tuvl-insight are released together")


def check_uv_lock(project: Project) -> Finding:
    if not (project.root / "uv.lock").is_file():
        return Finding(
            "not_applies",
            "no uv.lock: install the new pin the way this project installs its dependencies",
        )
    locked = project.locked
    evidence = [
        Evidence("uv.lock", 0, f"{name} {locked.get(name, 'not locked')}")
        for name in ("tuvl", "tuvl-insight")
        if name in locked and not _same(locked[name], project.target)
    ]
    if "tuvl" not in locked:
        return Finding("unknown", "uv.lock holds no tuvl package")
    return _found(evidence)


def check_project_yaml(project: Project) -> Finding:
    from tuvl.core.project_info import load_project

    record = load_project(project.root)
    if record is None or not record.get("id"):
        return Finding("applies", "", [Evidence(".tuvl/project.yaml", 0, "missing")])
    return Finding("not_applies")


def check_skills(project: Project) -> Finding:
    toolchain = _toolchain_version()
    if toolchain != project.target:
        return Finding(
            "unknown",
            f"this tuvl is {toolchain or 'unknown'}: the project's own tuvl {project.target} compares and "
            "refreshes them",
        )
    from tuvl_insight import skills

    changes = skills.plan(project.root)
    evidence = [Evidence(str(c.path), 0, c.action) for c in changes[:8]]
    if len(changes) > 8:
        evidence.append(Evidence("…", 0, f"{len(changes) - 8} more"))
    return _found(evidence)


def check_tuvl_lock(project: Project) -> Finding:
    data = project.yaml_file("tuvl.lock")
    structured = [
        d.evidence("type:")
        for d in project.kind("Artifact")
        if str(d.spec.get("type")) in STRUCTURED_TYPES
    ]
    note = (
        f"{len(structured)} structured artifact(s) whose content hash changes in 2.2.0"
        if structured
        else ""
    )
    if data is None:
        return Finding("applies", note, [Evidence("tuvl.lock", 0, "missing"), *structured])
    pinned = str(data.get("tuvl") or "")
    if not _same(pinned, project.target):
        return Finding(
            "applies",
            note,
            [
                Evidence(
                    "tuvl.lock", _yaml_line(project.root / "tuvl.lock", "tuvl:"), f"tuvl: {pinned}"
                )
            ]
            + structured,
        )
    return Finding("not_applies")


def _yaml_line(path: Path, prefix: str) -> int:
    return next((n for n, _ in file_line(path, re.compile("^" + re.escape(prefix)))), 0)


# ── pins and commands outside pyproject.toml ─────────────────────────────────────────────────

_ENGINE_PIN = re.compile(
    r"\btuvl(?:-insight)?(?:\[[^\]]*\])?\s*(?:==|>=|~=)\s*v?([0-9][0-9A-Za-z.\-+]*[0-9A-Za-z])"
)


def _pins_in(project: Project, files: list[Path]) -> list[Evidence]:
    out = []
    for path in files:
        for number, line in file_line(path, _ENGINE_PIN):
            versions = [m.group(1) for m in _ENGINE_PIN.finditer(line)]
            if any(not _same(v, project.target) for v in versions):
                out.append(Evidence(project.rel(path), number, line[:160]))
    return out


def ci_files(project: Project) -> list[Path]:
    root = project.root
    found = [
        *sorted((root / ".github" / "workflows").glob("*.y*ml")),
        *sorted((root / ".circleci").glob("*.y*ml")),
    ]
    for name in (
        ".gitlab-ci.yml",
        "bitbucket-pipelines.yml",
        "azure-pipelines.yml",
        "Jenkinsfile",
        ".drone.yml",
    ):
        if (root / name).is_file():
            found.append(root / name)
    return found


def script_files(project: Project) -> list[Path]:
    return [
        p
        for p in project.walk()
        if p.is_file()
        and (p.suffix in (".sh", ".bash") or p.name in ("Makefile", "justfile", "Taskfile.yml"))
    ]


def check_ci_pins(project: Project) -> Finding:
    return _found(_pins_in(project, ci_files(project)))


def check_file_pins(project: Project) -> Finding:
    files = [
        p
        for p in project.walk()
        if p.is_file()
        and not project.rel(p).startswith("deploy/")
        and (
            p.name.startswith(("Dockerfile", "Containerfile"))
            or re.fullmatch(r"(requirements|constraints)[\w.-]*\.(txt|in)", p.name)
        )
    ]
    return _found(_pins_in(project, files))


def check_deploy_dockerfile(project: Project) -> Finding:
    path = project.root / "deploy" / "Dockerfile"
    if not path.is_file():
        return Finding("not_applies")
    found = _pins_in(project, [path])
    if found:
        return Finding("applies", "a Dockerfile kept from an earlier `tuvl ship`", found)
    if not any(True for _ in file_line(path, _ENGINE_PIN)):
        return Finding("unknown", "deploy/Dockerfile installs tuvl without a version it names")
    return Finding("not_applies")


_SCRIPTED_APPROVAL = re.compile(r"\btuvl\s+(approve\s+spec\b|spec\s+approve\b)")
_SHIP_JSON = re.compile(r"\btuvl\s+ship\b.*--json")
_TOKEN_ENV = re.compile(r"--token-env\b")
_DEPLOY = re.compile(r"\btuvl\s+deploy\b")


def check_scripted_approvals(project: Project) -> Finding:
    out = []
    for path in [*ci_files(project), *script_files(project)]:
        for number, line in file_line(path, re.compile(r"\btuvl\b|--token-env")):
            why = ""
            if _SCRIPTED_APPROVAL.search(line):
                why = "approving a spec needs a person at a terminal"
            elif _SHIP_JSON.search(line) and "bundle" not in line:
                why = "`--json` is refused unless --format bundle"
            elif _TOKEN_ENV.search(line):
                why = "--token-env is gone (the variable is always TUVL_DEV_TELEMETRY_TOKEN)"
            if why:
                out.append(Evidence(project.rel(path), number, f"{line[:110]}  ({why})"))
    return _found(out)


def check_scripted_deploy(project: Project) -> Finding:
    github = set(project.root.glob(".github/workflows/*"))
    out = []
    for path in [*ci_files(project), *script_files(project)]:
        if path in github:
            continue
        for number, line in file_line(path, _DEPLOY):
            out.append(Evidence(project.rel(path), number, line[:160]))
    return _found(out)


# ── 2.1.0 ────────────────────────────────────────────────────────────────────────────────────

_MOVED_IMPORT = re.compile(r"^\s*(?:from|import)\s+tuvl\.(" + "|".join(MOVED_MODULES) + r")\b")


def check_tooling_imports(project: Project) -> Finding:
    out = []
    for path in project.walk():
        if path.suffix == ".py" and path.is_file():
            out += [
                Evidence(project.rel(path), n, line) for n, line in file_line(path, _MOVED_IMPORT)
            ]
    return _found(out, "use tuvl_insight.<name>")


_IAM_ROUTE = re.compile(r"/auth/(admin|bootstrap)\b")


def check_iam_api_group(project: Project) -> Finding:
    system = project.yaml_file(".tuvl/system.yaml") or {}
    api = ((system.get("spec") or {}).get("api") or {}) if isinstance(system, dict) else {}
    expose = api.get("expose") if isinstance(api, dict) else None
    if isinstance(expose, list) and "iam" in expose:
        return Finding("not_applies", "`iam` is in spec.api.expose")
    out = []
    for path in project.walk():
        if (
            path.suffix in (".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte")
            and path.is_file()
        ):
            out += [
                Evidence(project.rel(path), n, line[:160])
                for n, line in file_line(path, _IAM_ROUTE)
            ]
    return _found(out, "TUVL_API_EXPOSE may already add `iam` where it is deployed")


# ── 2.1.1 ────────────────────────────────────────────────────────────────────────────────────


def _requirement_lines(project: Project) -> Iterator[tuple[Path, int, str]]:
    files = [project.root / "pyproject.toml"] + [
        p for p in project.walk() if re.fullmatch(r"(requirements|constraints)[\w.-]*\.txt", p.name)
    ]
    quoted = re.compile(r"[\"']([^\"']+)[\"']")
    for path in files:
        for number, line in file_line(path, re.compile(r"cryptography")):
            candidates = quoted.findall(line) if path.suffix == ".toml" else [line.split("#")[0]]
            for text in candidates:
                yield path, number, text.strip()


def check_cryptography(project: Project) -> Finding:
    out = []
    for path, number, text in _requirement_lines(project):
        try:
            req = Requirement(text)
        except InvalidRequirement:
            continue
        if canonicalize_name(req.name) != "cryptography" or not req.specifier:
            continue
        if not any(req.specifier.contains(v) for v in ("50.0.0", "51.0.0", "60.0.0")):
            out.append(Evidence(project.rel(path), number, text))
    return _found(out, "tuvl needs cryptography>=50.0.0")


# ── 2.2.0 ────────────────────────────────────────────────────────────────────────────────────


def check_datasource_url(project: Project) -> Finding:
    out = []
    for doc in project.kind("DataSource", "RedisConfig"):
        conn = doc.spec.get("connection")
        if isinstance(conn, dict) and conn.get("url"):
            parts = [
                k for k in ("host", "port", "database", "username", "user", "password") if k in conn
            ]
            if parts:
                out.append(
                    doc.evidence(
                        "url:", text=f"{doc.name}: url is now used instead of {', '.join(parts)}"
                    )
                )
        pooling = doc.spec.get("pooling")
        if isinstance(pooling, dict):
            for key in ("statement_cache_size", "ssl"):
                if key in pooling:
                    out.append(
                        doc.evidence(f"{key}:", text=f"{doc.name}: pooling.{key} now applies")
                    )
    return _found(out)


def check_guardrails(project: Project) -> Finding:
    from tuvl.core.engine.guardrails import spec_problems

    out = []
    for doc in project.kind("Artifact"):
        if doc.spec.get("type") != "guardrail":
            continue
        content = {k: v for k, v in doc.spec.items() if k != "type"}
        for problem in spec_problems(content):
            match = re.search(r"keyword '([^']+)'", problem)
            needle = f"{match.group(1)}:" if match else "checks:"
            out.append(doc.evidence(needle, text=f"{doc.name}: {problem[:140]}"))
    return _found(out, "the load stops on these; `tuvl lint project` reports them too")


def check_wide_columns(project: Project) -> Finding:
    out = []
    statements = []
    for doc in project.kind("ModelDefinition"):
        table = str(doc.spec.get("tablename") or doc.name.lower())
        for fld in doc.spec.get("fields") or []:
            if not isinstance(fld, dict) or fld.get("type") not in ("bigint", "numeric"):
                continue
            column = str(fld.get("name"))
            kind = "BIGINT" if fld["type"] == "bigint" else "NUMERIC"
            out.append(
                doc.evidence(f"name: {column}", "type:", text=f"{table}.{column}: {fld['type']}")
            )
            statements.append(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE {kind};')
    finding = _found(out, "a table created before 2.2.0 keeps its old column type")
    finding.commands = statements
    return finding


def check_store_roots(project: Project) -> Finding:
    from tuvl.core.config_loader import is_scanned

    out = []
    for doc in project.kind("Storage"):
        if doc.spec.get("provider") != "local" or not doc.spec.get("root"):
            continue
        root = str(doc.spec["root"])
        if "${" in root:
            out.append(
                doc.evidence(
                    "root:", text=f"{doc.name}: root {root} (cannot tell: from the environment)"
                )
            )
            continue
        path = Path(root).expanduser()
        path = (path if path.is_absolute() else project.root / path).resolve()
        if is_scanned(project.root, path) or project.root.is_relative_to(path):
            out.append(doc.evidence("root:", text=f"{doc.name}: root {root} is not under ./data/"))
    if out and all("cannot tell" in e.text for e in out):
        return Finding("unknown", "", out)
    return _found(out, "a production start stops on these; lint does not report them")


def check_data_documents(project: Project) -> Finding:
    return _found(
        [
            d.evidence("kind:", text=f"kind: {d.kind} {d.name}")
            for d in project.docs
            if d.top == "data"
        ],
        "documents under data/ are no longer loaded",
    )


def check_deploy_documents(project: Project) -> Finding:
    from tuvl.core.config_loader import PROCESS_ORDER

    kinds = set(PROCESS_ORDER)
    return _found(
        [
            d.evidence("kind:", text=f"kind: {d.kind} {d.name}")
            for d in project.docs
            if d.top == "deploy" and d.kind in kinds
        ],
        "documents under the top-level deploy/ are no longer loaded",
    )


def check_dockerfile_ignore(project: Project) -> Finding:
    path = project.root / "deploy" / "Dockerfile.dockerignore"
    return _found([Evidence("deploy/Dockerfile.dockerignore")] if path.exists() else [])


def check_symlinks(project: Project) -> Finding:
    from tuvl_insight.cli.commands.ship import _ignore_rules, _walk_context

    dockerignore = project.root / ".dockerignore"
    rules = _ignore_rules(dockerignore) if dockerignore.is_file() else []
    links = _walk_context(project.root, rules)[1]
    out = []
    for rel in links:
        try:
            target = (project.root / rel).readlink()
        except OSError:
            target = Path("?")
        out.append(Evidence(rel, 0, f"→ {target}"))
    return _found(out, "`tuvl ship` refuses symbolic links in what it packs")


def check_spec_approvals(project: Project) -> Finding:
    from tuvl_insight.spec import lifecycle

    out = []
    for path in sorted((project.root / "specs").glob("*.md")):
        try:
            text = path.read_text()
        except OSError:
            continue
        state = lifecycle.state_of(text)
        if state.legacy or state.stale:
            line = next((n for n, _ in file_line(path, re.compile(r"^approved_hash:"))), 0)
            why = "approved under the 2.1 hash" if state.legacy else "changed since it was approved"
            out.append(
                Evidence(project.rel(path), line, f"{why}; approved by {state.approved_by or '?'}")
            )
    return _found(out, "`tuvl ship` refuses these until a person approves them again")


_EXPR = re.compile(r"\{\{.*?\}\}")
_ENV = re.compile(r"\$\{[^}]*\}")
_URL_RULES = {
    "scheme": "the whole URL (or its scheme) comes from a value: refused (tool_args_invalid); write "
    "the scheme and host in the workflow",
    "userinfo": "a value in the user info: refused (tool_args_invalid)",
    "host": "the whole host comes from a value: it has to be a host name, and a ${VAR} in the url or "
    "headers is refused (destination_refused)",
    "label": "a value in part of the host has to be one label",
    "port": "a value in the port has to be digits",
    "path": "a value in the path is now one percent-encoded segment ('/' is encoded, '.' and '..' "
    "refused)",
    "query": "a value in the query is now percent-encoded ('&', '=' and '#' no longer split it)",
    "fragment": "a value in the fragment is now percent-encoded",
}


def url_placeholder_kinds(url: str) -> list[str]:
    """The URL component each ``{{ }}`` of *url* sits in, as the 2.2 http tool reads it."""
    from tuvl.runtime.tool import URL_SLOT, url_parts

    head = "https://env.invalid" if url.startswith("${") else ""
    text = _ENV.sub("x", url[url.find("}") + 1 :] if head else url)
    return url_parts(head + _EXPR.sub(URL_SLOT, text))[0]


def _http_tools(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        if node.get("use") == "http" and isinstance(node.get("url"), str):
            yield node
        for value in node.values():
            yield from _http_tools(value)
    elif isinstance(node, list):
        for value in node:
            yield from _http_tools(value)


def check_http_urls(project: Project) -> Finding:
    out = []
    for doc in project.kind("Workflow"):
        for tool in _http_tools(doc.spec):
            url = tool["url"]
            if "{{" not in url:
                continue
            kinds = sorted(set(url_placeholder_kinds(url)), key=list(_URL_RULES).index)
            rules = [_URL_RULES[k] for k in kinds]
            if "host" in kinds and not any(
                "${" in str(v) for v in [url, *(tool.get("headers") or {}).values()]
            ):
                rules[kinds.index("host")] = rules[kinds.index("host")].split(", and")[0]
            line = doc.line_of(url) if doc.line_of(url) != doc.start else doc.line_of("url:")
            out.append(Evidence(doc.path, line, f"{url}: {'; '.join(rules)}"))
    return _found(out, "the refusals happen only when the step runs; lint does not report them")


def check_shadow_tests(project: Project) -> Finding:
    out = []
    for doc in project.kind("Test"):
        expect = doc.spec.get("expect")
        decisions = expect.get("decisions") if isinstance(expect, dict) else None
        if not isinstance(decisions, dict):
            continue
        for agent, want in decisions.items():
            if isinstance(want, dict) and want.get("source") == "shadow":
                out.append(
                    doc.evidence(
                        f"{agent}:", "source:", text=f"{doc.name}: decisions.{agent}.source: shadow"
                    )
                )
    return _found(out, "expect the rule's `rule#<n>` (or `rules`)")


def check_dev_telemetry(project: Project) -> Finding:
    path = project.root / ".tuvl" / "dev-telemetry.yaml"
    data = project.yaml_file(".tuvl/dev-telemetry.yaml")
    if data is None or "token_env" not in data:
        return Finding("not_applies")
    name = str(data.get("token_env"))
    line = _yaml_line(path, "token_env:")
    text = (
        f"token_env: {name} is no longer read"
        if name == "TUVL_DEV_TELEMETRY_TOKEN"
        else f"token_env: {name}: the token is now read from TUVL_DEV_TELEMETRY_TOKEN only"
    )
    return Finding(
        "applies",
        f"server: {data.get('server') or '?'}",
        [Evidence(".tuvl/dev-telemetry.yaml", line, text)],
    )


def check_multi_tenant(project: Project) -> Finding:
    system = project.yaml_file(".tuvl/system.yaml")
    if system is None:
        return Finding("unknown", "no .tuvl/system.yaml; a deployment may still set multi_tenant")
    mode = str((system.get("spec") or {}).get("deployment_mode") or "single_tenant")
    if mode != "multi_tenant":
        return Finding("not_applies", f"deployment_mode: {mode}")
    line = _yaml_line(project.root / ".tuvl" / "system.yaml", "  deployment_mode:")
    finding = Finding(
        "applies", "", [Evidence(".tuvl/system.yaml", line, "deployment_mode: multi_tenant")]
    )
    finding.commands = ["tuvl generate rls > rls.sql   # apply it before the new engine starts"]
    return finding


def check_roles_manage(project: Project) -> Finding:
    out = []
    for doc in project.kind("RoleSeed"):
        for role in doc.spec.get("roles") or []:
            if isinstance(role, dict) and "roles:manage" in (role.get("scopes") or []):
                out.append(
                    doc.evidence(
                        f"name: {role.get('name')}",
                        "roles:manage",
                        text=f"role {role.get('name')} holds roles:manage",
                    )
                )
    return _found(out, "roles given in the database are not visible here: `tuvl iam roles list`")


# ── 2.3.0 ────────────────────────────────────────────────────────────────────────────────────

#: One `tuvl deploy` call with its arguments, up to the next command on the line (`2>&1` is no end).
_DEPLOY_CALL = re.compile(r"\btuvl\s+deploy(?![\w-])(?:>&|[^;&|])*")
_DEPLOY_NAMED = re.compile(r"(?<![\w-])--(?:prod|archive|bundle|login|logout)(?![\w-])")
#: The same call through a variable (`$TUVL deploy`, `"${TUVL_DEPLOY}" deploy`). Another tool has a `deploy` too, so it
#: counts only when the variable's name holds `tuvl` or the call has an option that only `tuvl deploy` has.
_DEPLOY_BY_VARIABLE = re.compile(r"\"?\$\{?(?P<name>\w+)\}?\"?\s+deploy(?![\w-])(?:>&|[^;&|])*")
_DEPLOY_OWN = re.compile(
    r"(?<![\w-])--(?:set-hostname|check-dns|ui-only|sign-key|token-stdin|no-admin)(?![\w-])"
)
_COMMENT = re.compile(r"(?:^|\s)#.*$")


def _command_lines(path: Path) -> Iterator[tuple[int, str]]:
    """Each line without its comment, a line ending in a backslash joined with the ones after it."""
    start = 0
    parts: list[str] = []
    for number, raw in file_line(path, re.compile("")):
        line = _COMMENT.sub("", raw).strip()
        start = start if parts else number
        parts.append(line.removesuffix("\\").strip())
        if not line.endswith("\\"):
            yield start, " ".join(parts)
            parts = []
    if parts:
        yield start, " ".join(parts)


def check_deploy_without_prod(project: Project) -> Finding:
    out = []
    for path in [*ci_files(project), *script_files(project)]:
        for number, line in _command_lines(path):
            calls = [m.group(0) for m in _DEPLOY_CALL.finditer(line)]
            calls += [
                m.group(0)
                for m in _DEPLOY_BY_VARIABLE.finditer(line)
                if "tuvl" in m["name"].lower() or _DEPLOY_OWN.search(m.group(0))
            ]
            if any(not _DEPLOY_NAMED.search(call) for call in calls):
                out.append(Evidence(project.rel(path), number, line[:160]))
    return _found(out, "without --prod it now goes to the project's development sandbox")


_BOOTSTRAP_ROUTE = re.compile(r"/auth/bootstrap\b")
_TEXT_SUFFIXES = frozenset(
    {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte", ".html"}
    | {".yaml", ".yml", ".json", ".toml", ".tf", ".md", ".txt", ".http"}
)


def check_bootstrap_route(project: Project) -> Finding:
    paths = {*ci_files(project), *script_files(project)}
    for path in project.walk():
        # `tuvl generate ui-spec` writes ui/specs/ and names the route there itself
        if project.rel(path).startswith("ui/specs/") or not path.is_file():
            continue
        if path.suffix in _TEXT_SUFFIXES or path.name.startswith(("Dockerfile", "Containerfile")):
            paths.add(path)
    out = [
        Evidence(project.rel(path), n, line[:160])
        for path in sorted(paths)
        for n, line in file_line(path, _BOOTSTRAP_ROUTE)
    ]
    return _found(
        out, "a development server still serves the route; a production server never does"
    )


def check_ui_framing(project: Project) -> Finding:
    from tuvl.bundle import ui
    from tuvl.core.envconfig import load_manifest

    name = "TUVL_UI_FRAME_ANCESTORS"
    folder = ui.configured(project.root)
    if folder is None:
        return Finding("not_applies", "config.yaml names no web UI (spec.ui.dir)")
    named = re.compile(rf"\b{name}\b")
    for env in (".env.example", ".env"):
        if any(True for _ in file_line(project.root / env, named)):
            return Finding("not_applies", f"{name} is in {env}")
    if name in load_manifest(project.root):
        return Finding("not_applies", f"an EnvConfig declares {name}")
    text = f"spec.ui.dir: {folder}"
    evidence = next(
        (d.evidence("ui:", "dir", text=text) for d in project.docs if d.path == "config.yaml"),
        Evidence("config.yaml", 0, text),
    )
    return Finding("applies", "only an application that another site shows in a frame", [evidence])


_ENABLED = re.compile(r"""["']?enabled["']?\s*:""")


def check_federation_enabled(project: Project) -> Finding:
    from tuvl.core.auth.federation_loader import enabled_problem

    out = []
    for doc in project.kind("FederationProvider"):
        if "enabled" not in doc.data:
            continue
        value = doc.data["enabled"]
        why = ""
        if enabled_problem(value, as_written=True):
            why = "the file no longer loads"
        elif isinstance(value, str) and "${" in value:
            why = "was on whatever the variable said; it is now read, and must give true or false"
        elif isinstance(value, str) and value.strip().lower() == "false":
            why = "was on (text, not a boolean); it is now off"
        if why:
            line = next(
                (n for n, s in enumerate(doc.text.splitlines(), doc.start) if _ENABLED.match(s)),
                doc.start,
            )
            shown = "empty" if value is None else repr(value)
            out.append(Evidence(doc.path, line, f"{doc.name}: enabled is {shown}: {why}"))
    return _found(out)


def check_agent_resources(project: Project) -> Finding:
    from tuvl.bundle.collector import MAX_RESOURCE_BYTES, resource_files

    out = []
    for rel in resource_files(project.root, project.root / "agents", []):
        size = (project.root / rel).stat().st_size
        if size > MAX_RESOURCE_BYTES:
            out.append(Evidence(rel, 0, f"{size / 1024 / 1024:.1f} MiB"))
    return _found(out, "`tuvl ship --format bundle` stops on these with resource_too_large")


# ── 2.3.1 ────────────────────────────────────────────────────────────────────────────────────

_ALLOWED_DOMAINS = re.compile(r"""\s*["']?allowed_domains["']?\s*:""")
#: Provider types whose sign-in says by itself whether the address is verified.
_SAYS_VERIFIED = frozenset({"google", "github", "tuvl"})


def check_federation_verified(project: Project) -> Finding:
    from tuvl.core.auth.federation_loader import names_one_tenant

    out = []
    for doc in project.kind("FederationProvider"):
        spec = doc.spec
        if not spec.get("allowed_domains") or str(doc.data.get("enabled")).lower() == "false":
            continue
        provider = str(spec.get("provider") or doc.name)
        tenant = spec.get("tenant_id")
        why = ""
        if provider == "microsoft":
            if isinstance(tenant, str) and "${" in tenant:
                why = "tenant_id comes from the environment: it must name one tenant there"
            elif not names_one_tenant(spec):
                shown = repr(tenant) if tenant else "not set (common)"
                why = f"tenant_id is {shown}: every sign-in is refused until it names one tenant"
        elif provider not in _SAYS_VERIFIED:
            why = "sign-ins are refused unless the provider sends email_verified"
        if why:
            line = next(
                (
                    n
                    for n, s in enumerate(doc.text.splitlines(), doc.start)
                    if _ALLOWED_DOMAINS.match(s)
                ),
                doc.start,
            )
            out.append(Evidence(doc.path, line, f"{doc.name}: {why}"))
    return _found(out)


_RUN_CALL = re.compile(
    r"(?:\btuvl|\"?\$\{?\w*tuvl\w*\}?\"?)\s+(?:run\s+workflow|follow\s+run)(?![\w-])", re.IGNORECASE
)


def check_run_exit_codes(project: Project) -> Finding:
    out = [
        Evidence(project.rel(path), number, line[:160])
        for path in [*ci_files(project), *script_files(project)]
        for number, line in _command_lines(path)
        if _RUN_CALL.search(line)
    ]
    return _found(
        out, "exit 1 for an aborted or rolled-back run too; before, only for a failed one"
    )


_TAKES_INVITATION = re.compile(r"\btake_invitation\s*\(")
_READS_REASON = re.compile(r"\breason\b")


def check_delivery_reason(project: Project) -> Finding:
    out = []
    for path in project.walk():
        if path.suffix != ".py" or not project.rel(path).startswith("agents/"):
            continue
        calls = list(file_line(path, _TAKES_INVITATION))
        if calls and not any(True for _ in file_line(path, _READS_REASON)):
            number, line = calls[0]
            out.append(Evidence(project.rel(path), number, line[:160]))
    return _found(out, "it now also gets the links of people who have a password")


# ── the list ──────────────────────────────────────────────────────────────────────────────────

STEPS: tuple[Step, ...] = (
    Step(
        "engine-pin",
        "",
        "Pin tuvl and tuvl-insight to the target (lockstep, `standard` extra)",
        "auto",
        check_pin,
        "Rewrite the tuvl/tuvl-insight requirements in pyproject.toml.",
        fix="pin",
    ),
    Step(
        "uv-lock",
        "",
        "Lock and install the target engine",
        "auto",
        check_uv_lock,
        "uv lock --upgrade-package tuvl --upgrade-package tuvl-insight, then uv sync.",
        fix="uv-lock",
    ),
    Step(
        "project-yaml",
        "",
        "Create .tuvl/project.yaml",
        "auto",
        check_project_yaml,
        "Create the project record (never changes an existing id).",
        fix="project-yaml",
    ),
    Step(
        "skills",
        "",
        "Refresh AGENTS.md and the coding-agent skills",
        "auto",
        check_skills,
        "tuvl update skills (with the project's tuvl).",
        fix="skills",
    ),
    Step(
        "tuvl-lock",
        "",
        "Regenerate tuvl.lock",
        "auto",
        check_tuvl_lock,
        "tuvl generate lock --no-mcp (with the project's tuvl; MCP pins are kept).",
        fix="lock",
    ),
    Step(
        "deploy-dockerfile",
        "",
        "deploy/Dockerfile still installs another tuvl",
        "edit",
        check_deploy_dockerfile,
        "Regenerate it: `tuvl ship --no-image --force` (runs the ship gate and overwrites deploy/ and "
        ".dockerignore: carry your own edits over).",
    ),
    Step(
        "ci-pins",
        "",
        "CI workflows pin another tuvl",
        "edit",
        check_ci_pins,
        "Change each pin to the target.",
    ),
    Step(
        "file-pins",
        "",
        "Dockerfiles or requirements files pin another tuvl",
        "edit",
        check_file_pins,
        "Change each pin to the target.",
    ),
    Step(
        "tooling-imports",
        "2.1.0",
        "Imports of tooling modules that moved to tuvl_insight",
        "edit",
        check_tooling_imports,
        "Import from tuvl_insight.<name> instead of tuvl.<name>.",
    ),
    Step(
        "iam-api-group",
        "2.1.0",
        "Calls to /auth/admin or /auth/bootstrap",
        "edit",
        check_iam_api_group,
        "These routes are in the `iam` group, off in production: use `tuvl iam`, or add `iam` to "
        "spec.api.expose in .tuvl/system.yaml (or TUVL_API_EXPOSE).",
    ),
    Step(
        "cryptography-pin",
        "2.1.1",
        "A pin of cryptography below 50.0.0",
        "edit",
        check_cryptography,
        "Lift the pin to cryptography>=50.0.0.",
    ),
    Step(
        "scripted-deploy",
        "2.1.1",
        "`tuvl deploy --prod` run from a script or a CI other than GitHub Actions",
        "person",
        check_scripted_deploy,
        "Without a terminal and without CI=true or GITHUB_ACTIONS=true it exits 3 until a person runs "
        "`tuvl approve deploy DIGEST`; set CI=true in that CI, or deploy yourself.",
    ),
    Step(
        "scripted-approvals",
        "2.2.0",
        "Scripts that approve specs, ship --json or use --token-env",
        "edit",
        check_scripted_approvals,
        "Remove spec approvals from scripts (a person approves at a terminal or in Insight), drop "
        "`--json` unless `--format bundle`, drop `--token-env`.",
    ),
    Step(
        "datasource-url",
        "2.2.0",
        "Connection settings that were ignored now apply",
        "edit",
        check_datasource_url,
        "Check that each url (and pooling setting) is what you mean; remove the parts it replaces.",
    ),
    Step(
        "guardrail-keywords",
        "2.2.0",
        "Guardrails with JSON-Schema keywords the engine refuses",
        "edit",
        check_guardrails,
        "Rewrite each schema with the supported keywords (or a judge).",
    ),
    Step(
        "wide-columns",
        "2.2.0",
        "bigint and numeric model fields keep their old column type",
        "person",
        check_wide_columns,
        "In a maintenance window, after a backup and with the database owner's go, alter each column "
        "(rewrites the table under an exclusive lock). tuvl never runs these.",
    ),
    Step(
        "store-root",
        "2.2.0",
        "Local store roots outside ./data/",
        "person",
        check_store_roots,
        "On every host that holds files, move the directory under ./data/ and change `root` (the start "
        "stops otherwise).",
    ),
    Step(
        "data-documents",
        "2.2.0",
        "Documents under data/ are no longer loaded",
        "edit",
        check_data_documents,
        "Move them into the project's own folders.",
    ),
    Step(
        "deploy-documents",
        "2.2.0",
        "Documents under the top-level deploy/ are no longer loaded",
        "edit",
        check_deploy_documents,
        "Move them into workflows/, models/ or the folder of their kind.",
    ),
    Step(
        "dockerfile-dockerignore",
        "2.2.0",
        "deploy/Dockerfile.dockerignore",
        "edit",
        check_dockerfile_ignore,
        "Delete it (git rm deploy/Dockerfile.dockerignore); the root .dockerignore is the one ignore file.",
    ),
    Step(
        "symlinks",
        "2.2.0",
        "Symbolic links in the shipped folders",
        "edit",
        check_symlinks,
        "Replace each link with the file (or folder) it points to.",
    ),
    Step(
        "spec-approvals",
        "2.2.0",
        "Specs to approve again before the next `tuvl ship`",
        "person",
        check_spec_approvals,
        "Approval belongs to a person: read each spec, then `tuvl approve spec <file>` in your own "
        "terminal (or Approve in Insight).",
    ),
    Step(
        "http-urls",
        "2.2.0",
        "http tool URLs built from values",
        "edit",
        check_http_urls,
        "Write the scheme and host in the workflow; keep each value in one part of the URL; check "
        "values that held '/', '&' or '='.",
    ),
    Step(
        "shadow-tests",
        "2.2.0",
        "Tests that expect a decision source of `shadow`",
        "edit",
        check_shadow_tests,
        "Expect the rule's `rule#<n>` instead (the load refuses `shadow`).",
    ),
    Step(
        "dev-telemetry-token-env",
        "2.2.0",
        "token_env in .tuvl/dev-telemetry.yaml",
        "person",
        check_dev_telemetry,
        "Remove token_env. Where the token comes from the environment (CI, a shared runner), set "
        "TUVL_DEV_TELEMETRY_TOKEN and TUVL_DEV_TELEMETRY_SERVER (the server in that file).",
    ),
    Step(
        "multi-tenant-rls",
        "2.2.0",
        "Multi-tenant: row-level security before the upgrade",
        "person",
        check_multi_tenant,
        "Apply `tuvl generate rls` to the database before the new engine starts, and run as a role "
        "that is neither a superuser nor BYPASSRLS.",
    ),
    Step(
        "roles-manage",
        "2.2.0",
        "roles:manage holders manage only their own roles",
        "person",
        check_roles_manage,
        "Put each such person in the roles they look after (`tuvl iam roles add-user <role> <email>`).",
    ),
    Step(
        "deploy-prod",
        "2.3.0",
        "`tuvl deploy` without --prod no longer deploys to production",
        "edit",
        check_deploy_without_prod,
        "Add `--prod` to each one that means production (before 2.3 every one did); --archive and "
        "--bundle imply it.",
        final_only=True,
    ),
    Step(
        "federation-enabled",
        "2.3.0",
        "Federation providers whose `enabled` is not true or false",
        "edit",
        check_federation_enabled,
        "Write `enabled: true` or `enabled: false`, or `${VAR:false}` where each deployment decides; "
        "a file with any other value is refused.",
    ),
    Step(
        "agent-resources",
        "2.3.0",
        "Files under agents/ over 5 MiB",
        "edit",
        check_agent_resources,
        "Move each file out of agents/ (a Storage, or a download at start) and change the agent that "
        "reads it.",
    ),
    Step(
        "bootstrap-route",
        "2.3.0",
        "Calls to /auth/bootstrap, which a production server never serves",
        "person",
        check_bootstrap_route,
        "Make the first administrator of a production server with TUVL_BOOTSTRAP_ADMIN_EMAIL and "
        "TUVL_BOOTSTRAP_ADMIN_PASSWORD (or TUVL_BOOTSTRAP_ADMIN_PASSWORD_FILE) at the first start, or "
        "with `tuvl iam reset-admin <email>`. A server that has an administrator needs nothing.",
        final_only=True,
    ),
    Step(
        "ui-framing",
        "2.3.0",
        "The web UI can no longer be shown in a frame of another site",
        "person",
        check_ui_framing,
        "If another site shows this application in a frame, set TUVL_UI_FRAME_ANCESTORS where it is "
        "deployed to that site's origin (comma-separated, scheme://host[:port]); otherwise nothing.",
        final_only=True,
    ),
    Step(
        "federation-verified",
        "2.3.1",
        "Providers with `allowed_domains` need an address the provider verified",
        "person",
        check_federation_verified,
        "For Microsoft, set `tenant_id` to your organization's tenant (its id or domain): with `common`, "
        "`organizations` or `consumers` every sign-in is refused while `allowed_domains` is set. A "
        "provider of your own must send `email_verified`: ask whoever runs it.",
    ),
    Step(
        "run-exit-codes",
        "2.3.1",
        "`tuvl run workflow` and `tuvl follow run` exit 1 for every run that did not complete",
        "edit",
        check_run_exit_codes,
        "Where a script goes on after an aborted or rolled-back run on purpose, write that "
        "(`|| true`, or read the status from `tuvl show run --json`); otherwise nothing.",
    ),
    Step(
        "delivery-reason",
        "2.3.1",
        "Delivery agents that do not read why a set-password link is sent",
        "edit",
        check_delivery_reason,
        "Read `reason` from `take_invitation` (`invitation`, `reset` or `forgot`) and word the message "
        "for each; an agent that does not sends its invitation text to people who asked for a new "
        "password.",
    ),
)


@dataclass
class Item:
    """One step's result for this project."""

    step: Step
    finding: Finding

    @property
    def open(self) -> bool:
        return self.finding.status != "not_applies"


def run_checks(project: Project, *, current: Version | None) -> list[Item]:
    items = []
    for step in STEPS:
        if not step.in_range(current, project.target):
            continue
        try:
            finding = step.check(project)
        except Exception as exc:  # a check must not stop the others
            finding = Finding("unknown", f"the check failed: {exc}")
        items.append(Item(step, finding))
    return items
