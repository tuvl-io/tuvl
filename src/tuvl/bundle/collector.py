"""Choose the files a bundle carries and describe them, without running any project code.

Only runtime contracts, ``code`` agents, their local helpers and the dependency locks
are collected. Agent sources are read with :func:`ast.parse`; nothing is imported.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import yaml

from tuvl.bundle import BundleError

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
    code_agents: list[dict[str, Any]] = field(default_factory=list)
    workflows: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    env_vars: list[dict[str, Any]] = field(default_factory=list)
    egress_hosts: list[str] = field(default_factory=list)
    egress_vars: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def read(self, rel: str) -> bytes:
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


def _literal_secrets(node: Any, path: str = "") -> list[str]:
    """Keys like ``password`` or ``api_key`` holding a value instead of a ``${VAR}`` reference."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            where = f"{path}.{key}" if path else str(key)
            if (
                str(key).lower() in _SECRET_KEYS
                and isinstance(value, str | int)
                and not isinstance(value, bool)
                and str(value).strip()
                and "${" not in str(value)
                and "{{" not in str(value)
            ):
                found.append(where)
            else:
                found += _literal_secrets(value, where)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found += _literal_secrets(item, f"{path}[{index}]")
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


def collect(root: Path, *, require_uv_lock: bool = True) -> Collection:
    """The bundle's files and static summary; :class:`BundleError` on anything unsafe."""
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

    trees: dict[str, ast.Module] = {}
    for rel in _walk(root, root / "agents", (".py",), out.skipped):
        _check_path(root, rel)
        files.add(rel)
        trees[rel] = _parse(root, rel)
    files.update(_local_helpers(root, trees, out.skipped))

    for rel, tree in sorted(trees.items()):
        top_level = rel.count("/") == 1 and not PurePosixPath(rel).name.startswith("_")
        if top_level:
            out.code_agents.extend(_code_agents(root, rel, tree))

    problems: list[str] = []
    for rel in sorted(files):
        problems += _secret_scan(rel, (root / rel).read_bytes())
    for rel, docs in sorted(documents.items()):
        for doc in docs:
            problems += [
                f"{rel}: {key} holds a value; use a ${{VAR}}" for key in _secret_spots(doc)
            ]
    if problems:
        raise BundleError("secret_found", "hardcoded credentials:\n  " + "\n  ".join(problems))

    _summarise(out, documents)
    out.files = sorted(files)
    return out


def _summarise(out: Collection, documents: dict[str, list[dict[str, Any]]]) -> None:
    from tuvl.core.envconfig import parse_env_config

    declared: dict[str, dict[str, Any]] = {}
    refs: dict[str, bool] = {}
    hosts: set[str] = set()
    url_vars: dict[str, str | None] = {}
    workflows: set[str] = set()
    models: set[str] = set()
    for rel, docs in sorted(documents.items()):
        for doc in docs:
            if doc.get("enabled") is False:
                continue
            kind = doc.get("kind")
            meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
            name = meta.get("name") if isinstance(meta, dict) else None
            spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
            if kind == "Workflow" and isinstance(name, str):
                workflows.add(name)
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
            for text in _strings(doc):
                for match in _ENV_REF.finditer(text):
                    required = match.group(2) is None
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
    out.models = sorted(models)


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
