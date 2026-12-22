"""Choose the files a bundle carries and describe them, without running any project code.

Only runtime contracts, ``code`` agents, the files next to them, their local helpers and the
dependency locks are collected. Agent sources are read with :func:`ast.parse`; nothing is imported.
"""

from __future__ import annotations

import ast
import fnmatch
import functools
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml

from tuvl.bundle import BundleError, ui

RUNTIME_KINDS = frozenset(
    {
        "Workflow",
        "ModelDefinition",
        "AgentModel",
        "DataSource",
        "RedisConfig",
        "EmbeddingRegistry",
        "EmbeddingConfig",
        "CollectionRegistry",
        "CollectionConfig",
        "FederationProvider",
        "OIDCClient",
        "RoleSeed",
        "EnvConfig",
        "Artifact",
        "Storage",
        "SystemConfig",
        "TelemetryConfig",
        "ProjectConfig",
    }
)

RUNTIME_CONFIG = ("config.yaml", ".tuvl/system.yaml", ".tuvl/telemetry.yaml")

# Directories never walked: development material, VCS, caches and build output.
_PRUNE_DIRS = frozenset(
    {
        "idea",
        "specs",
        "tests",
        "fixtures",
        "deploy",
        "dist",
        "build",
        "node_modules",
        "__pycache__",
        "site-packages",
        "venv",
        "env",
    }
)
_CACHE_DIRS = frozenset({"node_modules", "__pycache__", "site-packages"})
# Files that never ship, whatever directory they are in; matching one is a hard failure.
_SECRET_NAMES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*signing_key*",
    "id_ed25519*",
)
# Development files skipped quietly when they sit among collected files.
_DEV_NAMES = frozenset({"AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md", "RUN.md"})
# Largest resource file (a font, a template) a bundle carries; a stray dataset is caught as itself.
MAX_RESOURCE_BYTES = 5 * 1024 * 1024
_SNIFF_BYTES = 8192

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an OpenAI-style API key (sk-…)", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("an AWS access key id (AKIA…)", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a GitHub token (ghp_…)", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("a Slack token (xox…)", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("a Stripe secret key (sk_live_…)", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16,}")),
    ("a Google API key (AIza…)", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
)
_VALUE_BLOCKS = frozenset({"with", "headers", "auth", "env"})
# YAML keys whose value must be a ${VAR} reference, never the secret itself
_SECRET_KEYS = frozenset(
    {
        "password",
        "api_key",
        "apikey",
        "secret",
        "client_secret",
        "secret_key",
        "access_key",
        "private_key",
        "token",
        "auth_token",
    }
)

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:[^}]*)?\}")
_URL_KEYS = frozenset({"url", "base_url", "api_base", "endpoint", "server_url"})
_URL_KEY_SUFFIXES = ("_url", "_uri", "_base", "_endpoint")
_EGRESS_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_EGRESS_HOST = re.compile(rf"(\*\.)?{_EGRESS_LABEL}(\.{_EGRESS_LABEL})+")
_SECRET_HINT = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)


@dataclass
class Collection:
    root: Path
    files: list[str] = field(default_factory=list)
    #: ``migrations/*.sql`` in apply order
    migrations: list[str] = field(default_factory=list)
    #: the web UI folder carried under ``ui/``
    ui: ui.Selection | None = None
    code_agents: list[dict[str, Any]] = field(default_factory=list)
    workflows: list[str] = field(default_factory=list)
    #: ``{workflow, cron, timezone, tenants}`` of every schedule that fires, by workflow
    schedules: list[dict[str, Any]] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    env_vars: list[dict[str, Any]] = field(default_factory=list)
    egress_hosts: list[str] = field(default_factory=list)
    data_points: dict[str, Any] = field(default_factory=dict)
    egress_vars: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def read(self, rel: str) -> bytes:
        if self.ui is not None and rel.startswith(f"{ui.PREFIX}/"):
            return (self.ui.source / rel[len(ui.PREFIX) + 1 :]).read_bytes()
        return (self.root / rel).read_bytes()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_secret_name(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_NAMES)


def _check_path(root: Path, rel: str) -> None:
    """Every component a real directory or regular file inside *root*: no symlink anywhere."""
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise BundleError("symlink", f"{rel}: symlinks are not allowed in a bundle")
    if not current.is_file():
        raise BundleError("not_a_file", f"{rel}: not a regular file")
    if _is_secret_name(current.name):
        raise BundleError("denied_file", f"{rel}: secret material never enters a bundle")


def _holds_any(top: Path, suffixes: tuple[str, ...]) -> bool:
    for _dirpath, dirnames, filenames in os.walk(top):
        if any(name.endswith(suffixes) for name in filenames):
            return True
        dirnames[:] = [d for d in dirnames if d not in _CACHE_DIRS and not d.startswith(".")]
    return False


def _walk(
    root: Path, start: Path, suffixes: tuple[str, ...], skipped: list[str] | None = None
) -> list[str]:
    """Files under *start* with *suffixes*, pruning development and hidden directories.

    A pruned directory below the top level that holds such files is added to *skipped*."""
    out: list[str] = []
    if not start.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(start):
        here = Path(dirpath)
        kept = []
        for d in sorted(dirnames):
            if d.startswith("."):
                continue
            if d in _PRUNE_DIRS:
                pruned = here / d
                if (
                    skipped is not None
                    and here != root
                    and d not in _CACHE_DIRS
                    and not pruned.is_symlink()
                    and _holds_any(pruned, suffixes)
                ):
                    rel = pruned.relative_to(root).as_posix() + "/"
                    if rel not in skipped:
                        skipped.append(rel)
                continue
            if (here / d).is_symlink():
                raise BundleError(
                    "symlink",
                    f"{(here / d).relative_to(root).as_posix()}: symlinks are not allowed",
                )
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            if not name.endswith(suffixes):
                continue
            path = here / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise BundleError("symlink", f"{rel}: symlinks are not allowed in a bundle")
            out.append(rel)
    return out


def _load_documents(root: Path, rel: str) -> list[dict[str, Any]]:
    try:
        docs = list(yaml.safe_load_all((root / rel).read_text(encoding="utf-8")))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise BundleError("bad_yaml", f"{rel}: {exc}") from exc
    return [d for d in docs if isinstance(d, dict)]


_SWITCHABLE_KINDS = frozenset({"FederationProvider", "OIDCClient"})


def _switch(doc: dict[str, Any]) -> str | None:
    """``enabled`` of a document whose loader reads it as text (``"false"``, ``${VAR:false}``)."""
    value = doc.get("enabled")
    return value if isinstance(value, str) and doc.get("kind") in _SWITCHABLE_KINDS else None


def _is_off(doc: dict[str, Any]) -> bool:
    switch = _switch(doc)
    return doc.get("enabled") is False or (switch is not None and switch.strip().lower() == "false")


def _off_unless_set(doc: dict[str, Any]) -> bool:
    """``enabled: ${VAR:false}``: the document is off wherever the deployment does not turn it on."""
    match = _ENV_REF.fullmatch((_switch(doc) or "").strip())
    return match is not None and (match.group(2) or "")[1:].strip().lower() == "false"


def _strings(node: Any) -> list[str]:
    out: list[str] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return out


def _is_url_key(key: str) -> bool:
    key = key.lower()
    return key in _URL_KEYS or key.endswith(_URL_KEY_SUFFIXES)


def parse_egress(value: Any) -> list[str]:
    """The host names of ``spec.egress`` in config.yaml; ``ValueError`` names an entry that is not one."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("spec.egress must be a list of host names")
    out: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not _EGRESS_HOST.fullmatch(entry):
            raise ValueError(
                f"spec.egress entry {entry!r} is not a host name: lower case letters, digits and '-' "
                "in at least two dot-separated labels, no scheme, port or path; "
                "a leading '*.' allows subdomains"
            )
        out.append(entry)
    return out


def _url_values(node: Any) -> list[str]:
    out: list[str] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if isinstance(value, str) and _is_url_key(str(key)):
                    out.append(value)
                else:
                    stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return out


def _host(url: str) -> str | None:
    if "${" in url.split("//", 1)[-1].split("/", 1)[0] or "{{" in url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https", "ws", "wss") or not parts.hostname:
        return None
    return parts.hostname.lower()


def _url_hosts(value: str, hosts: set[str], env_vars: dict[str, str | None]) -> None:
    """Hosts of a URL field; for ``${VAR:default}`` the default's host, and the variable itself."""
    ref = _ENV_REF.match(value.strip())
    if ref is None:
        host = _host(value)
        if host:
            hosts.add(host)
        return
    default = (ref.group(2) or "")[1:]
    host = _host(default) if default else None
    if host:
        hosts.add(host)
    name = ref.group(1)
    known = env_vars.get(name)
    env_vars[name] = host if known is None or (host and host < known) else known


def _provider_needs(spec: dict[str, Any], hosts: set[str], refs: dict[str, bool]) -> None:
    """Default endpoint host and key variable of an AgentModel or embedding ``model``."""
    from tuvl.llm.routes import KEYLESS, PROVIDERS, base_env_vars, split_model

    model = spec.get("model")
    if not isinstance(model, str) or not model:
        return
    if isinstance(spec.get("provider"), str) and spec["provider"] and "/" not in model:
        model = f"{spec['provider']}/{model}"
    provider = PROVIDERS.get(split_model(model)[0])
    if provider is None:
        return
    if not spec.get("api_base") and not provider.base_required:
        host = _host(provider.base_url)
        if host:
            hosts.add(host)
        for name in base_env_vars(provider):
            refs.setdefault(name, True)
    if provider.key_env and provider.name not in KEYLESS and not spec.get("api_key"):
        refs.setdefault(provider.key_env, True)


def is_text(data: bytes) -> bool:
    """Whether *data* is UTF-8 text without NUL bytes; only text is scanned for credentials."""
    if b"\0" in data[:_SNIFF_BYTES]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _resource_files(root: Path, start: Path, skipped: list[str]) -> list[str]:
    """Regular non-Python files under *start* that are not development files or caches."""
    out = []
    for rel in _walk(root, start, ("",)):
        name = PurePosixPath(rel).name
        if name.startswith(".") or name.endswith((".py", ".pyc")):
            continue
        if name in _DEV_NAMES:
            skipped.append(rel)
            continue
        out.append(rel)
    return out


def _secret_scan(rel: str, data: bytes) -> list[str]:
    text = data.decode("utf-8", errors="replace")
    found = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(line):
                found.append(f"{rel}:{lineno}: looks like {label}; use an ${{ENV_VAR}} reference")
    return found


def _secret_spots(doc: dict[str, Any]) -> list[str]:
    """Literal secrets in a document: anywhere in configuration, and in a workflow only where values
    are sent (``with``, ``headers``, ``auth``, ``env``), not where names are given types."""
    if doc.get("kind") == "Storage":
        return _literal_secrets(doc, keys=_point_secret_keys())
    if doc.get("kind") not in ("Workflow", "ModelDefinition"):
        return _literal_secrets(doc)
    found: list[str] = []
    stack: list[tuple[Any, str]] = [(doc, "")]
    while stack:
        node, path = stack.pop()
        items = (
            node.items()
            if isinstance(node, dict)
            else enumerate(node)
            if isinstance(node, list)
            else []
        )
        for key, value in items:
            where = f"{path}.{key}" if path else str(key)
            if key in _VALUE_BLOCKS:
                found += _literal_secrets(value, where)
            else:
                stack.append((value, where))
    return sorted(found)


def _literal_secrets(node: Any, path: str = "", keys: frozenset[str] = _SECRET_KEYS) -> list[str]:
    """Keys like ``password`` or ``api_key`` holding a value instead of a ``${VAR}`` reference."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            where = f"{path}.{key}" if path else str(key)
            if (
                str(key).lower() in keys
                and isinstance(value, str | int)
                and not isinstance(value, bool)
                and str(value).strip()
                and "${" not in str(value)
                and "{{" not in str(value)
            ):
                found.append(where)
            else:
                found += _literal_secrets(value, where, keys)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found += _literal_secrets(item, f"{path}[{index}]", keys)
    return found


def _module_imports(tree: ast.Module) -> list[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return sorted(names)


def _parse(root: Path, rel: str) -> ast.Module:
    try:
        return ast.parse((root / rel).read_bytes(), filename=rel)
    except SyntaxError as exc:
        raise BundleError("bad_python", f"{rel}:{exc.lineno}: {exc.msg}") from exc


def _agent_name(decorator: ast.expr) -> str | None | bool:
    """The ``@agent("name")`` argument; ``False`` when *decorator* is not ``@agent``."""
    if not isinstance(decorator, ast.Call):
        return False
    func = decorator.func
    called = (isinstance(func, ast.Name) and func.id == "agent") or (
        isinstance(func, ast.Attribute) and func.attr == "agent"
    )
    if not called:
        return False
    args = list(decorator.args) + [k.value for k in decorator.keywords if k.arg == "name"]
    if args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
        return args[0].value
    return None


def _code_agents(root: Path, rel: str, tree: ast.Module) -> list[dict[str, Any]]:
    imports = _module_imports(tree)
    module = rel[: -len(".py")].replace("/", ".")
    out = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            name = _agent_name(decorator)
            if name is False:
                continue
            if name is None:
                raise BundleError(
                    "agent_name_not_literal",
                    f"{rel}:{decorator.lineno}: @agent needs a string literal name to be bundled",
                )
            out.append(
                {
                    "agent_id": name,
                    "module": module,
                    "function": node.name,
                    "file": rel,
                    "is_async": isinstance(node, ast.AsyncFunctionDef),
                    "imports": imports,
                }
            )
    return out


def _local_helpers(
    root: Path, trees: dict[str, ast.Module], skipped: list[str] | None = None
) -> list[str]:
    """Project modules outside ``agents/`` that agent code imports, followed transitively."""
    seen: set[str] = set()
    found: list[str] = []
    queue = list(trees.items())
    while queue:
        _, tree = queue.pop()
        for top in _module_imports(tree):
            if top in seen or top == "agents":
                continue
            seen.add(top)
            candidates: list[str] = []
            if (root / f"{top}.py").is_file() or (root / f"{top}.py").is_symlink():
                candidates = [f"{top}.py"]
            elif (root / top).is_dir() and not (root / top).is_symlink():
                if top in _PRUNE_DIRS or top.startswith("."):
                    raise BundleError(
                        "denied_import", f"agent code imports {top}/, which never ships"
                    )
                candidates = _walk(root, root / top, (".py",), skipped)
            elif (root / top).is_symlink():
                raise BundleError("symlink", f"{top}: symlinks are not allowed in a bundle")
            for rel in candidates:
                _check_path(root, rel)
                if rel not in found:
                    found.append(rel)
                    queue.append((rel, _parse(root, rel)))
    return found


def _migrations(root: Path, skipped: list[str]) -> list[str]:
    """``migrations/*.sql`` in apply order, the byte order of the name; the folder is flat."""
    from tuvl.core.migrations import FOLDER, MigrationError, check_name

    top = root / FOLDER
    if top.is_symlink():
        raise BundleError("symlink", f"{FOLDER}: symlinks are not allowed in a bundle")
    if not top.is_dir():
        return []
    found = []
    for name in sorted(os.listdir(top)):
        rel = f"{FOLDER}/{name}"
        if name.startswith("."):
            continue
        if (top / name).is_dir():
            if _holds_any(top / name, (".sql",)):
                skipped.append(rel + "/")
            continue
        if not name.endswith(".sql"):
            continue
        try:
            check_name(name)
        except MigrationError as exc:
            raise BundleError("bad_migration_name", f"{rel}: {exc.message}") from None
        _check_path(root, rel)
        try:
            (root / rel).read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise BundleError("bad_migration", f"{rel}: not UTF-8 text") from None
        found.append(rel)
    return found


def collect(
    root: Path,
    *,
    require_uv_lock: bool = True,
    ui_dir: str | Path | Literal[False] | None = None,
) -> Collection:
    """The bundle's files and static summary; :class:`BundleError` on anything unsafe.

    *ui_dir* is the web UI folder carried under ``ui/`` (relative to *root*): ``None`` takes ``spec.ui.dir`` from
    config.yaml, ``False`` carries none."""
    root = root.resolve()
    out = Collection(root=root)
    files: set[str] = set()

    for rel in ("pyproject.toml", "tuvl.lock", "uv.lock"):
        if (root / rel).exists() or (root / rel).is_symlink():
            _check_path(root, rel)
            files.add(rel)
        elif rel != "uv.lock" or require_uv_lock:
            raise BundleError("missing_file", f"{rel} is required in a bundle")

    documents: dict[str, list[dict[str, Any]]] = {}
    for rel in RUNTIME_CONFIG:
        if (root / rel).exists() or (root / rel).is_symlink():
            _check_path(root, rel)
            files.add(rel)
            documents[rel] = _load_documents(root, rel)

    for rel in _walk(root, root, (".yaml", ".yml"), out.skipped):
        if rel in files:
            continue
        docs = _load_documents(root, rel)
        kinds = {str(d.get("kind")) for d in docs if "kind" in d}
        runtime = kinds & RUNTIME_KINDS
        if not runtime:
            continue
        if kinds - RUNTIME_KINDS:
            raise BundleError(
                "mixed_documents",
                f"{rel}: runtime and non-runtime documents ({', '.join(sorted(kinds - RUNTIME_KINDS))}) "
                "in one file; split them",
            )
        _check_path(root, rel)
        files.add(rel)
        documents[rel] = docs

    for rel in _walk(root, root / "artifacts", (".md",), out.skipped):
        if PurePosixPath(rel).name in _DEV_NAMES:
            out.skipped.append(rel)
            continue
        _check_path(root, rel)
        files.add(rel)

    out.migrations = _migrations(root, out.skipped)
    files.update(out.migrations)

    trees: dict[str, ast.Module] = {}
    for rel in _walk(root, root / "agents", (".py",), out.skipped):
        _check_path(root, rel)
        files.add(rel)
        trees[rel] = _parse(root, rel)
    files.update(_local_helpers(root, trees, out.skipped))

    resources = _resource_files(root, root / "agents", out.skipped)
    for rel in resources:
        _check_path(root, rel)
        size = (root / rel).stat().st_size
        if size > MAX_RESOURCE_BYTES:
            raise BundleError(
                "resource_too_large",
                f"{rel}: {size} bytes is over the {MAX_RESOURCE_BYTES}-byte limit for a file "
                "an agent reads; keep it outside agents/",
            )
    files.update(resources)

    for rel, tree in sorted(trees.items()):
        top_level = rel.count("/") == 1 and not PurePosixPath(rel).name.startswith("_")
        if top_level:
            out.code_agents.extend(_code_agents(root, rel, tree))

    problems: list[str] = []
    for rel in sorted(files):
        data = (root / rel).read_bytes()
        if rel in resources and not is_text(data):
            continue
        problems += _secret_scan(rel, data)
    for rel, docs in sorted(documents.items()):
        for doc in docs:
            problems += [
                f"{rel}: {key} holds a value; use a ${{VAR}}" for key in _secret_spots(doc)
            ]
    if problems:
        raise BundleError("secret_found", "hardcoded credentials:\n  " + "\n  ".join(problems))

    _summarise(out, documents)
    out.files = sorted(files)
    if ui_dir is not False:
        _add_ui(out, ui_dir)
    return out


def _summarise(out: Collection, documents: dict[str, list[dict[str, Any]]]) -> None:
    from tuvl.core.envconfig import parse_env_config

    declared: dict[str, dict[str, Any]] = {}
    refs: dict[str, bool] = {}
    hosts: set[str] = set()
    url_vars: dict[str, str | None] = {}
    workflows: set[str] = set()
    schedules: dict[str, dict[str, Any]] = {}
    models: set[str] = set()
    for rel, docs in sorted(documents.items()):
        for doc in docs:
            if _is_off(doc):
                continue
            kind = doc.get("kind")
            meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
            name = meta.get("name") if isinstance(meta, dict) else None
            spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
            if kind == "Workflow" and isinstance(name, str):
                workflows.add(name)
                entry = _schedule(rel, name, spec)
                if entry is not None:
                    schedules[name] = entry
            elif kind == "ModelDefinition" and isinstance(name, str):
                models.add(name)
            elif kind == "EnvConfig":
                try:
                    variables = parse_env_config(doc)
                except ValueError as exc:
                    raise BundleError("bad_envconfig", f"{rel}: {exc}") from exc
                for var in variables:
                    declared[var.name] = {
                        "name": var.name,
                        "secret": var.secret,
                        "required": var.required,
                    }
            if kind in ("AgentModel", "EmbeddingConfig", "EmbeddingRegistry") and spec:
                _provider_needs(spec, hosts, refs)
                for entry in spec.get("embeddings") or []:
                    if isinstance(entry, dict):
                        _provider_needs(entry, hosts, refs)
            # a deployment that leaves the document off must start without its variables
            optional = _off_unless_set(doc)
            for text in _strings(doc):
                for match in _ENV_REF.finditer(text):
                    required = match.group(2) is None and not optional
                    refs[match.group(1)] = refs.get(match.group(1), False) or required
            for url in _url_values(doc):
                _url_hosts(url, hosts, url_vars)
            if kind == "ProjectConfig":
                try:
                    hosts.update(parse_egress((spec or {}).get("egress")))
                except ValueError as exc:
                    raise BundleError("bad_egress", f"{rel}: {exc}") from exc
    for name, required in refs.items():
        declared.setdefault(
            name,
            {"name": name, "secret": bool(_SECRET_HINT.search(name)), "required": required},
        )
    out.env_vars = [declared[k] for k in sorted(declared)]
    out.egress_hosts = sorted(hosts)
    out.egress_vars = [{"var": k, "default_host": url_vars[k]} for k in sorted(url_vars)]
    out.workflows = sorted(workflows)
    out.schedules = [schedules[k] for k in sorted(schedules)]
    out.models = sorted(models)
    out.data_points = _data_points(documents)


_VECTOR_KINDS = frozenset(
    {"EmbeddingConfig", "EmbeddingRegistry", "CollectionConfig", "CollectionRegistry"}
)


@functools.cache
def _point_secret_keys() -> frozenset[str]:
    from tuvl.storage.spec import SECRET_FIELDS

    return _SECRET_KEYS | frozenset(SECRET_FIELDS)


def _as_written(node: Any, secret: bool = False) -> Any:
    """*node* with every string as written: a literal, ``{"var", "default"}`` for one ``${VAR}``, or
    ``{"template"}``. Under a secret key only variable names are written, never a value or a default:
    ``{"var", "optional"}``, ``{"vars"}`` for text mixed with references, ``{"literal": true}`` otherwise."""
    if isinstance(node, dict):
        keys = _point_secret_keys()
        return {str(k): _as_written(v, secret or str(k).lower() in keys) for k, v in node.items()}
    if isinstance(node, list):
        return [_as_written(item, secret) for item in node]
    if node is None or isinstance(node, bool) or node == "":
        return node
    if isinstance(node, int | float):
        return {"literal": True} if secret else node
    text = str(node)
    refs = list(_ENV_REF.finditer(text))
    if len(refs) == 1 and refs[0].group(0) == text:
        point: dict[str, Any] = {"var": refs[0].group(1)}
        default = refs[0].group(2)
        if default is not None:
            point.update({"optional": True} if secret else {"default": default[1:]})
        return point
    if secret:
        return {"vars": sorted({m.group(1) for m in refs})} if refs else {"literal": True}
    return {"template": text} if "${" in text else text


def _model_point(name: str, kind: str, spec: dict[str, Any]) -> dict[str, Any]:
    from tuvl.llm.routes import KEYLESS, PROVIDERS, split_model

    model = spec.get("model")
    provider = None
    if isinstance(model, str) and model:
        if isinstance(spec.get("provider"), str) and spec["provider"] and "/" not in model:
            model = f"{spec['provider']}/{model}"
        provider = PROVIDERS.get(split_model(model)[0])
    key_env = host = None
    if provider is not None:
        if provider.key_env and provider.name not in KEYLESS and not spec.get("api_key"):
            key_env = provider.key_env
        if not spec.get("api_base"):
            host = _host(provider.base_url)
    return {
        "name": name,
        "kind": kind,
        "spec": _as_written(spec),
        "key_env": key_env,
        # an endpoint built from the environment (bedrock's region, vertex_ai's location) has no fixed host
        "default_host": host if host and "{" not in host else None,
    }


def _mcp_refs(node: Any) -> set[str]:
    """Artifact names a workflow reaches as an MCP server: ``tool.server`` and loop ``tools[].mcp``."""
    names: set[str] = set()
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            ref = item.get("server") if item.get("use") == "mcp" else item.get("mcp")
            if isinstance(ref, str) and ref.startswith("artifact://"):
                names.add(ref.removeprefix("artifact://").partition("@")[0])
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return names


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _mappings(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _data_points(documents: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """The resources the contracts name, for a host to provide; nothing is read from the environment."""
    datasources: list[dict[str, Any]] = []
    stores: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    federation: list[dict[str, Any]] = []
    servers: list[dict[str, Any]] = []
    webhooks: list[dict[str, Any]] = []
    reached: set[str] = set()
    vector: dict[str, Any] = {"needed": False, "datasource": ""}
    for rel, docs in sorted(documents.items()):
        for doc in docs:
            if _is_off(doc):
                continue
            kind = doc.get("kind")
            meta, spec = _mapping(doc.get("metadata")), _mapping(doc.get("spec"))
            name = str(meta.get("name") or "")
            if kind in ("DataSource", "RedisConfig"):
                datasources.append(
                    {
                        "name": name,
                        "kind": kind,
                        "type": _as_written(spec.get("type", "")),
                        "primary": bool(meta.get("primary")),
                        "spec": _as_written(spec),
                    }
                )
            elif kind == "Storage":
                stores.append(
                    {
                        "name": name,
                        "provider": _as_written(spec.get("provider", "")),
                        "spec": _as_written(spec),
                    }
                )
            elif kind in ("AgentModel", "EmbeddingConfig"):
                models.append(_model_point(name, kind, spec))
            elif kind == "EmbeddingRegistry":
                models += [
                    _model_point(str(entry.get("name") or ""), kind, entry)
                    for entry in _mappings(spec.get("embeddings"))
                ]
            elif kind == "FederationProvider":
                federation.append({"name": name, "spec": _as_written(spec)})
            elif kind == "Artifact" and spec.get("type") == "mcp":
                transport = "stdio" if spec.get("transport") == "stdio" else "sse"
                servers.append({"name": name, "transport": transport, "spec": _as_written(spec)})
            elif kind == "Workflow":
                reached |= _mcp_refs(spec)
                webhooks += [
                    {
                        "workflow": name,
                        "name": str(hook.get("name") or ""),
                        "url": _as_written(hook.get("url", "")),
                    }
                    for hook in _mappings(spec.get("webhooks"))
                ]
            elif kind == "ProjectConfig" and rel == "config.yaml":
                vector["datasource"] = str(spec.get("vector_datasource") or "")
            if kind in _VECTOR_KINDS:
                vector["needed"] = True
    return {
        "datasources": sorted(datasources, key=lambda p: (p["name"], p["kind"])),
        "stores": sorted(stores, key=lambda p: p["name"]),
        "models": sorted(models, key=lambda p: (p["name"], p["kind"])),
        "vector": vector,
        "federation": sorted(federation, key=lambda p: p["name"]),
        "mcp_servers": sorted(
            (s for s in servers if s["name"] in reached), key=lambda p: p["name"]
        ),
        "webhooks": sorted(webhooks, key=lambda p: (p["workflow"], p["name"])),
    }


def _schedule(rel: str, workflow: str, spec: Any) -> dict[str, Any] | None:
    """The manifest entry of *workflow*'s schedule; ``None`` when it has none or it is turned off."""
    from pydantic import ValidationError

    from tuvl.contract.schema import Schedule

    trigger = spec.get("trigger") if isinstance(spec, dict) else None
    if not isinstance(trigger, dict) or trigger.get("schedule") is None:
        return None
    raw = trigger["schedule"]
    try:
        schedule = Schedule.model_validate({"cron": raw} if isinstance(raw, str) else raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in ('schedule', *e['loc']))}: {e['msg']}"
            for e in exc.errors(include_url=False)
        )
        raise BundleError("bad_schedule", f"{rel}: workflow {workflow}: {problems}") from None
    if not schedule.enabled:
        return None
    tenants = trigger.get("tenants")
    return {
        "workflow": workflow,
        "cron": schedule.cron,
        "timezone": schedule.timezone,
        "tenants": [str(t) for t in tenants] if isinstance(tenants, list) else [],
    }


def project_info(root: Path) -> dict[str, str]:
    """``name``, ``version`` and ``python_requires`` from pyproject.toml."""
    try:
        meta = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise BundleError("bad_pyproject", f"pyproject.toml: {exc}") from exc
    project = meta.get("project") or {}
    return {
        "name": str(project.get("name") or root.name),
        "version": str(project.get("version") or "0.0.0"),
        "python_requires": str(project.get("requires-python") or ""),
    }


def _add_ui(out: Collection, ui_dir: str | Path | None) -> None:
    if ui_dir is None:
        named = ui.configured(out.root)
        if named is None:
            return
        selection = ui.select(out.root, named)
    else:
        selection = ui.select(out.root, ui_dir, what="the web UI folder")
    inside = selection.source.relative_to(out.root).as_posix()
    for rel in out.files:
        folded = rel.casefold()
        if folded.split("/", 1)[0] == ui.PREFIX or folded.startswith(inside.casefold() + "/"):
            raise BundleError(
                "ui_path_conflict",
                f"{rel}: the web UI comes from {inside}/ and goes under {ui.PREFIX}/, where no other "
                "file of the bundle may be",
            )
    problems: list[str] = []
    for rel in selection.files:
        where = f"{inside}/{rel}"
        if _is_secret_name(PurePosixPath(rel).name):
            raise BundleError("denied_file", f"{where}: secret material never enters a bundle")
        data = (selection.source / rel).read_bytes()
        if is_text(data):
            problems += _secret_scan(where, data)
    if problems:
        raise BundleError("secret_found", "hardcoded credentials:\n  " + "\n  ".join(problems))
    out.ui = selection
    out.files = sorted([*out.files, *(f"{ui.PREFIX}/{rel}" for rel in selection.files)])
