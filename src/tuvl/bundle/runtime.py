"""Load and serve a ``.tuvlpkg`` bundle in two phases.

``BundleRuntime.prepare()`` verifies, decrypts and extracts the bundle, checks the engine version,
parses the contracts and imports the code agents. It reads no environment variable, opens no
connection and starts nothing. ``PreparedBundle.start(env=..., resources=...)`` then installs the
explicit environment and the host's data points, builds the ASGI app and returns a
:class:`RunningBundle`; database and Redis pools open in the app's lifespan.

The engine keeps its registries, settings and SQL metadata per process, so one bundle runs at a
time in a process. Prepared bundles that are started and closed one after another do not see each
other's environment, agents, signing key or pools.
"""

from __future__ import annotations

import importlib
import os
import re
import shutil
import stat
import sys
import tempfile
import types
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import yaml

from tuvl.bundle import BundleError, crypto, ui, verifier

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tuvl.runtime.activity import Activity
    from tuvl.runtime.code_executor import CodeExecutor

Role = Literal["all", "api", "worker"]

ENGINE_SECRETS = (
    "TUVL_SIGNING_KEY",
    "TUVL_SIGNING_KEY_PREVIOUS",
    "TUVL_OIDC_RSA_KEY",
    "TUVL_DEV_API_KEY",
    "TUVL_BOOTSTRAP_ADMIN_PASSWORD",
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "REDIS_URL",
)
_SECRET_HINT = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)
_VERSION = re.compile(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?")
_PLAIN_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


class BundleVersionError(BundleError):
    def __init__(self, message: str) -> None:
        super().__init__("version_mismatch", message)


class MissingRuntimeEnvError(BundleError):
    """Required variables are missing; it carries their names, never any value."""

    def __init__(self, missing_vars: list[str], *, where: Mapping[str, str] | None = None) -> None:
        self.missing_vars = sorted(missing_vars)
        named = [f"{n} ({where[n]})" if where and n in where else n for n in self.missing_vars]
        super().__init__("missing_env", "required variables are not set: " + ", ".join(named))


class BundleRuntimeError(BundleError):
    def __init__(self, message: str) -> None:
        super().__init__("runtime_busy", message)


KeyInput = Path | bytes | str


def _key(value: KeyInput, *, what: str) -> bytes:
    if isinstance(value, bytes):
        if len(value) != crypto.KEY_BYTES:
            raise BundleError("bad_key_length", f"{what} must be {crypto.KEY_BYTES} raw bytes")
        return value
    return crypto.resolve_key(str(value), what=what)


def _version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION.match(text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def check_engine_version(required: str, installed: str, *, strict: bool) -> None:
    want, have = _version(required), _version(installed)
    if want is None or have is None:
        raise BundleVersionError(
            f"cannot compare the bundle's tuvl {required!r} with the installed {installed!r}"
        )
    if want[0] != have[0]:
        raise BundleVersionError(
            f"the bundle needs tuvl {required}; this engine is {installed} (another major version)"
        )
    if strict and have < want:
        raise BundleVersionError(
            f"the bundle needs tuvl {required} or newer; this engine is {installed}"
        )


def _installed_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("tuvl")
    except PackageNotFoundError:
        return "0.0.0"


def _private_dir(path: Path | None) -> tuple[Path, bool]:
    """``(directory, owned)``: a new 0700 temporary directory, or the caller's checked one."""
    if path is None:
        return Path(tempfile.mkdtemp(prefix="tuvl-bundle-")), True
    if path.is_symlink():
        raise BundleError("bad_extract_dir", f"{path} is a symlink")
    if path.exists():
        info = path.stat()
        if not path.is_dir():
            raise BundleError("bad_extract_dir", f"{path} is not a directory")
        getuid = getattr(os, "getuid", None)
        # Windows has no owner id or POSIX mode bits to check
        if getuid is not None:
            if info.st_uid != getuid():
                raise BundleError("bad_extract_dir", f"{path} is not owned by this user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise BundleError("bad_extract_dir", f"{path} must be private (mode 0700)")
        if any(path.iterdir()):
            raise BundleError("bad_extract_dir", f"{path} is not empty")
    else:
        path.mkdir(mode=0o700, parents=True)
    return path, False


def _read_only(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            os.chmod(Path(dirpath, name), 0o444)
        if Path(dirpath) != root:
            os.chmod(dirpath, 0o555)  # noqa: S103 — no write; the 0700 root keeps others out
    os.chmod(root, 0o700)


def _remove(root: Path) -> None:
    def writable(func: Any, path: str, _exc: BaseException) -> None:
        os.chmod(path, 0o700)
        if func is not os.rmdir:
            os.chmod(os.path.dirname(path), 0o700)
        func(path)

    for dirpath, _dirs, _files in os.walk(root):
        os.chmod(dirpath, 0o700)
    shutil.rmtree(root, onexc=writable)


@dataclass
class _Imports:
    """What importing a bundle's agents changed in ``sys``, to undo it."""

    root: str
    stashed: dict[str, types.ModuleType] = field(default_factory=dict)
    added: list[str] = field(default_factory=list)

    def undo(self) -> None:
        for name in self.added:
            sys.modules.pop(name, None)
        for name in [n for n, m in sys.modules.items() if _under(m, self.root)]:
            sys.modules.pop(name, None)
        sys.modules.update(self.stashed)
        while self.root in sys.path:
            sys.path.remove(self.root)
        importlib.invalidate_caches()


def _under(module: Any, root: str) -> bool:
    file = getattr(module, "__file__", None) or ""
    return bool(file) and os.path.abspath(file).startswith(root + os.sep)


def _import_agents(root: Path, manifest: Mapping[str, Any]) -> tuple[dict[str, Any], _Imports]:
    from tuvl.runtime import code

    state = _Imports(root=str(root))
    for name in [n for n in sys.modules if n == "agents" or n.startswith("agents.")]:
        state.stashed[name] = sys.modules.pop(name)
    sys.path.insert(0, state.root)
    importlib.invalidate_caches()
    package = types.ModuleType("agents")
    package.__path__ = [str(root / "agents")]
    package.__package__ = "agents"
    sys.modules["agents"] = package
    state.added.append("agents")
    try:
        with code.collecting() as registry:
            for entry in manifest.get("runtime_summary", {}).get("code_agents", []):
                module = str(entry["module"])
                if not module.startswith("agents."):
                    raise BundleError(
                        "bad_manifest", f"code agent module {module!r} is outside agents/"
                    )
                importlib.import_module(module)
                state.added.append(module)
        missing = sorted(
            str(e["agent_id"])
            for e in manifest.get("runtime_summary", {}).get("code_agents", [])
            if e["agent_id"] not in registry
        )
        if missing:
            raise BundleError(
                "agent_missing", f"the manifest lists agents the code does not register: {missing}"
            )
    except BaseException:
        state.undo()
        raise
    return dict(registry), state


def _documents(root: Path) -> tuple[tuple[tuple[str, dict[str, Any]], ...], dict[str, Any]]:
    """Every YAML document of the bundle and the validated workflows; ``${VAR}`` left as written."""
    from pydantic import ValidationError

    from tuvl.contract.schema import WorkflowDocument

    documents: list[tuple[str, dict[str, Any]]] = []
    workflows: dict[str, Any] = {}
    for path in sorted(root.rglob("*")):
        if path.suffix not in (".yaml", ".yml") or not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        try:
            docs = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            raise BundleError("bad_contract", f"{rel}: {exc}") from exc
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            documents.append((rel, doc))
            if doc.get("kind") == "Workflow":
                try:
                    workflow = WorkflowDocument.model_validate(doc)
                except ValidationError as exc:
                    raise BundleError(
                        "bad_contract", f"{rel}: {exc.error_count()} error(s): {exc}"
                    ) from exc
                workflows[workflow.metadata.name] = workflow
    return tuple(documents), workflows


def _data_point_names(documents: tuple[tuple[str, dict[str, Any]], ...]) -> dict[str, set[str]]:
    """What a host can override, by group: ``metadata.name`` of each document with a ``spec``, and the
    ``name`` of each ``EmbeddingRegistry`` entry."""
    from tuvl.core.config_loader import OVERRIDE_GROUPS

    names: dict[str, set[str]] = {group: set() for group in OVERRIDE_GROUPS.values()}
    for _rel, doc in documents:
        kind, spec, metadata = doc.get("kind"), doc.get("spec"), doc.get("metadata")
        group = OVERRIDE_GROUPS.get(str(kind))
        if group is None or not isinstance(spec, dict):
            continue
        if kind == "EmbeddingRegistry":
            entries = spec.get("embeddings")
            found = (
                [e.get("name") for e in entries if isinstance(e, dict)]
                if isinstance(entries, list)
                else []
            )
        else:
            found = [metadata.get("name")] if isinstance(metadata, dict) else []
        names[group].update(str(name) for name in found if name)
    return names


def _url_password(text: str) -> bool:
    """Whether *text* is a URL whose password is written out rather than a ``${NAME}`` reference."""
    if "://" not in text:
        return False
    try:
        password = urlsplit(text).password
    except ValueError:
        return False
    return bool(password) and not _PLAIN_REF.match(password or "")


def _checked_resources(
    resources: Mapping[str, Any], documents: tuple[tuple[str, dict[str, Any]], ...]
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, str]]:
    """*resources* as plain data, and where each variable they refer to is used. Refuses a group or
    a name the bundle does not have and a secret written as a value; the messages name the data
    point and the key, never a value."""
    from tuvl.bundle.collector import _point_secret_keys
    from tuvl.core.engine.templating import ENV_RE

    if not isinstance(resources, Mapping):
        raise BundleError("bad_resources", "resources must map datasources, stores or models")
    known = _data_point_names(documents)
    secret_keys = _point_secret_keys()
    used: dict[str, str] = {}

    def plain(node: Any, where: str, secret: bool) -> Any:
        if isinstance(node, Mapping):
            return {
                str(k): plain(v, f"{where}.{k}", secret or str(k).lower() in secret_keys)
                for k, v in node.items()
            }
        if isinstance(node, list | tuple):
            return [plain(item, f"{where}[{i}]", secret) for i, item in enumerate(node)]
        names: list[str] = []
        if secret and node is not None and node != "":
            match = _PLAIN_REF.match(node) if isinstance(node, str) else None
            if match is None:
                raise BundleError(
                    "literal_secret",
                    f"{where} takes a ${{NAME}} reference to a variable in env, not a value",
                )
            names = [match.group(1)]
        elif isinstance(node, str):
            if _url_password(node):
                raise BundleError(
                    "literal_secret",
                    f"{where} holds a password: write ${{NAME}} in its place and put it in env",
                )
            names = [m.group(1) for m in ENV_RE.finditer(node)]
        for name in names:
            used.setdefault(name, where)
        return node

    checked: dict[str, dict[str, dict[str, Any]]] = {}
    for group, points in resources.items():
        if group not in known:
            raise BundleError(
                "unknown_data_point", f"resources: no group {group!r} (datasources, stores, models)"
            )
        if not isinstance(points, Mapping):
            raise BundleError("bad_resources", f"{group} must map data point names to spec keys")
        for name, keys in points.items():
            where = f"{group}.{name}"
            if str(name) not in known[group]:
                listed = ", ".join(sorted(known[group])) or "none"
                raise BundleError(
                    "unknown_data_point",
                    f"{where}: the bundle has no such data point ({group}: {listed})",
                )
            if not isinstance(keys, Mapping):
                raise BundleError("bad_resources", f"{where} must map spec keys to values")
            checked.setdefault(group, {})[str(name)] = plain(keys, where, False)
    return checked, used


def _required_with(
    documents: tuple[tuple[str, dict[str, Any]], ...],
    overrides: Mapping[str, Mapping[str, dict[str, Any]]],
) -> set[str]:
    """The variables the contracts require once *overrides* are applied, by the rule of the manifest's
    ``declared_env_vars``: a key an override replaced no longer counts, its own references do."""
    from tuvl.bundle import collector
    from tuvl.core.config_loader import overridden
    from tuvl.core.engine.templating import ENV_RE

    required = {
        m.group(1)
        for text in collector._strings(overrides)
        for m in ENV_RE.finditer(text)
        if m.group(2) is None
    }
    files: dict[str, list[dict[str, Any]]] = {}
    for rel, doc in documents:
        files.setdefault(rel, []).append(overridden(str(doc.get("kind")), doc, overrides))
    contracts = {
        rel: docs
        for rel, docs in files.items()
        if rel in collector.RUNTIME_CONFIG
        or any(doc.get("kind") in collector.RUNTIME_KINDS for doc in docs)
    }
    summary = collector.Collection(root=Path())
    collector._summarise(summary, contracts)
    return required | {str(v["name"]) for v in summary.env_vars if v.get("required")}


class BundleRuntime:
    @staticmethod
    def prepare(
        bundle_path: Path,
        *,
        verify_key: KeyInput | None,
        decrypt_key: KeyInput | None = None,
        extract_dir: Path | None = None,
        preimport_agents: bool = True,
        strict_version_check: bool = True,
    ) -> PreparedBundle:
        """Verify, extract, check and import: no environment, no connection, no server."""
        from tuvl.core import env as runtime_env

        if verify_key is None:
            raise BundleError(
                "verify_key_missing", "a bundle is never loaded without a trusted verify key"
            )
        runtime_env.enter_host_mode()
        trusted = _key(verify_key, what="verify key")
        private = _key(decrypt_key, what="decrypt key") if decrypt_key is not None else None
        verified = verifier.verify(
            verifier.read_bundle(Path(bundle_path)), verify_key=trusted, decrypt_key=private
        )
        if verified.manifest is None:
            raise BundleError(
                "decrypt_key_missing", "the bundle is encrypted: a decrypt key is required"
            )
        check_engine_version(
            str(verified.envelope.get("tuvl_version", "")),
            _installed_version(),
            strict=strict_version_check,
        )
        root, owned = _private_dir(Path(extract_dir) if extract_dir is not None else None)
        root = root.resolve()
        imports: _Imports | None = None
        try:
            verifier.extract(verified, root)
            _read_only(root)
            documents, workflows = _documents(root)
            registry: dict[str, Any] = {}
            if preimport_agents:
                registry, imports = _import_agents(root, verified.manifest)
        except BaseException:
            if owned:
                _remove(root)
            raise
        return PreparedBundle(
            envelope=MappingProxyType(dict(verified.envelope)),
            manifest=MappingProxyType(dict(verified.manifest)),
            content_sha256=str(verified.content_sha256),
            extract_dir=root.resolve(),
            documents=documents,
            workflows=MappingProxyType(workflows),
            _registry=registry,
            _imports=imports,
            _owned=owned,
        )


@dataclass
class PreparedBundle:
    envelope: Mapping[str, Any]
    manifest: Mapping[str, Any]
    content_sha256: str
    extract_dir: Path
    #: ``(file, document)`` for every YAML document, ``${VAR}`` unresolved
    documents: tuple[tuple[str, dict[str, Any]], ...]
    workflows: Mapping[str, Any]
    _registry: dict[str, Any] = field(repr=False)
    _imports: _Imports | None = field(repr=False)
    _owned: bool = field(repr=False)
    _cleaned: bool = field(default=False, repr=False)
    _started: bool = field(default=False, repr=False)

    @property
    def declared_env_vars(self) -> list[dict[str, Any]]:
        return list(self.manifest.get("runtime_summary", {}).get("declared_env_vars", []))

    @property
    def declared_egress_hosts(self) -> list[str]:
        return list(self.manifest.get("runtime_summary", {}).get("declared_egress_hosts", []))

    @property
    def data_points(self) -> dict[str, Any]:
        """``runtime_summary.data_points``; empty for a bundle built before they were listed."""
        return dict(self.manifest.get("runtime_summary", {}).get("data_points", {}))

    @property
    def egress_vars(self) -> list[dict[str, Any]]:
        return list(self.manifest.get("runtime_summary", {}).get("egress_vars", []))

    @property
    def schedules(self) -> list[dict[str, Any]]:
        """``{workflow, cron, timezone, tenants}`` per schedule that fires; empty for a bundle that lists none."""
        return list(self.manifest.get("runtime_summary", {}).get("schedules", []))

    @property
    def agents(self) -> Mapping[str, Any]:
        """The pre-imported ``@agent`` functions, by name."""
        return MappingProxyType(self._registry)

    def agent_names(self) -> list[str]:
        from tuvl.runtime.code_executor import agent_names

        return agent_names()

    @property
    def migrations(self) -> list[dict[str, str]]:
        """``[{"name", "sha256"}]`` of the bundle's ``migrations/*.sql``, in apply order; the files
        are in ``extract_dir / "migrations"``. Empty for a bundle without them."""
        return [dict(entry) for entry in self.manifest.get("migrations", [])]

    @property
    def ui_dir(self) -> Path | None:
        """The extracted web UI (the manifest's ``ui`` entry), or ``None`` when the bundle carries none."""
        return None if ui.from_manifest(self.manifest) is None else self.extract_dir / ui.PREFIX

    def cleanup(self) -> None:
        """Undo the imports and remove the extraction directory if this runtime created it."""
        if self._cleaned:
            return
        self._cleaned = True
        if self._imports is not None:
            self._imports.undo()
        if self._owned and self.extract_dir.exists():
            _remove(self.extract_dir)

    def missing_env(
        self,
        env: Mapping[str, str],
        *,
        production: bool,
        resources: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """Required variables *env* does not set. With *resources*, a variable counts only where it is
        still in effect once they are applied, and every one they refer to without a default counts."""
        if resources:
            overrides, _used = _checked_resources(resources, self.documents)
            required = _required_with(self.documents, overrides)
        else:
            required = {str(v["name"]) for v in self.declared_env_vars if v.get("required")}
        if production:
            required.add("TUVL_SIGNING_KEY")
        return sorted(name for name in required if not env.get(name))

    def secret_names(self, env: Mapping[str, str]) -> set[str]:
        """Secrets the manifest declares, and the engine's own."""
        declared = {str(v["name"]) for v in self.declared_env_vars if v.get("secret")}
        return declared | set(ENGINE_SECRETS)

    def guessed_secret_names(self, env: Mapping[str, str]) -> set[str]:
        """Other variables named like a key, secret, token, password or credential."""
        return {n for n in env if _SECRET_HINT.search(n)} - self.secret_names(env)

    def start(
        self,
        *,
        env: Mapping[str, str],
        resources: Mapping[str, Any] | None = None,
        role: Role = "all",
        code_executor: CodeExecutor | None = None,
        lazy_pools: bool = True,
        production: bool = True,
    ) -> RunningBundle:
        """Install *env* and the host's *resources*, wire the executor and build the ASGI app. Pools
        open in its lifespan.

        *resources* replaces spec keys of data points, by group and name:
        ``{"datasources": {...}, "stores": {...}, "models": {...}}`` (see docs/bundles.md)."""
        global _running
        if self._cleaned or self._started:
            raise BundleRuntimeError("this prepared bundle was already started or cleaned up")
        if _running is not None:
            raise BundleRuntimeError("another bundle is running in this process; close it first")
        if role not in ("all", "api", "worker"):
            raise ValueError("role must be all, api or worker")
        if not lazy_pools:
            raise ValueError("pools open in the ASGI lifespan; lazy_pools=False is not supported")
        overrides, used = _checked_resources(resources or {}, self.documents)
        missing = self.missing_env(env, production=production, resources=overrides)
        if missing:
            raise MissingRuntimeEnvError(missing, where=used)
        values = dict(env)
        if not values.get("TUVL_SIGNING_KEY"):
            from tuvl.core.auth.keys import generate_private_key_hex

            values["TUVL_SIGNING_KEY"] = generate_private_key_hex()

        from tuvl.core import config, config_loader
        from tuvl.core import env as runtime_env
        from tuvl.core.auth.keys import swap_key_manager
        from tuvl.core.oidc.keys import swap_rsa_key
        from tuvl.runtime import code_executor as cx

        executor = code_executor or cx.InProcessCodeExecutor(self._registry)
        index = {
            str(e["agent_id"]): (str(e["module"]), str(e["function"]))
            for e in self.manifest.get("runtime_summary", {}).get("code_agents", [])
        }
        from pydantic import ValidationError

        try:
            explicit = config.settings_from(
                values,
                tuvl_project_dir=str(self.extract_dir),
                tuvl_role=role,
                tuvl_dev_mode=False,
                tuvl_env="production" if production else values.get("TUVL_ENV", "production"),
            )
        except ValidationError as exc:
            problems = [
                f"{'.'.join(str(p) for p in e['loc']).upper()}: {e['msg']}"
                for e in exc.errors(include_url=False, include_input=False)
            ]
            raise BundleError("bad_env", "invalid values: " + "; ".join(problems)) from None
        runtime_env.install(
            values,
            secret_names=self.secret_names(values) | set(used),
            guessed_names=self.guessed_secret_names(values),
        )
        config_loader.install_overrides(overrides)
        previous = config.replace_settings(explicit)
        previous_keys = swap_key_manager(None)
        previous_rsa_key = swap_rsa_key(None)
        try:
            cx.set_executor(executor, index=index, bundle_sha256=self.content_sha256)
            from tuvl.core.app import create_app

            app = create_app(bundle=self)
        except BaseException:
            cx.set_executor(None)
            config.restore_settings(previous)
            runtime_env.uninstall()
            config_loader.clear_overrides()
            swap_key_manager(previous_keys)
            swap_rsa_key(previous_rsa_key)
            raise
        self._started = True
        context = RuntimeContext(
            env=runtime_env.environ(),
            role=role,
            production=production,
            code_executor=executor,
            extract_dir=self.extract_dir,
            content_sha256=self.content_sha256,
            declared_env_vars=tuple(self.declared_env_vars),
            declared_egress_hosts=tuple(self.declared_egress_hosts),
        )
        running = RunningBundle(
            asgi_app=app,
            context=context,
            _prepared=self,
            _settings=previous,
            _keys=previous_keys,
            _rsa_key=previous_rsa_key,
        )
        _running = running
        return running


@dataclass(frozen=True)
class RuntimeContext:
    """The explicit configuration a started bundle runs with."""

    env: Mapping[str, str] = field(repr=False)
    role: Role
    production: bool
    code_executor: Any
    extract_dir: Path
    content_sha256: str
    declared_env_vars: tuple[Mapping[str, Any], ...]
    declared_egress_hosts: tuple[str, ...]

    def resolve(self, value: str) -> str | None:
        """``${VAR}`` / ``${VAR:default}`` in *value*, from this context's environment only."""
        from tuvl.core.engine.templating import ENV_RE

        def replace(match: re.Match[str]) -> str:
            found = self.env.get(match.group(1))
            if found is not None:
                return found
            if match.group(2) is not None:
                return match.group(2)
            raise KeyError(match.group(1))

        return ENV_RE.sub(replace, value)


_running: RunningBundle | None = None


@dataclass
class RunningBundle:
    asgi_app: FastAPI
    context: RuntimeContext
    _prepared: PreparedBundle = field(repr=False)
    _settings: dict[str, Any] = field(repr=False)
    _keys: Any = field(repr=False)
    _rsa_key: Any = field(repr=False)
    _closed: bool = field(default=False, repr=False)

    async def activity(self) -> Activity:
        """Whether the app has work now and when it next will (:func:`tuvl.runtime.activity.current`). Ask on
        the event loop that serves ``asgi_app``, once its lifespan has started."""
        from tuvl.runtime.activity import current

        return await current()

    async def close(self) -> None:
        """Close pools and background work (when the server's lifespan did not), restore the
        process and remove the extraction directory this runtime created."""
        global _running
        if self._closed:
            return
        self._closed = True
        try:
            if not getattr(self.asgi_app.state, "shut_down", False):
                await _close_pools()
        finally:
            from tuvl.core import config, config_loader
            from tuvl.core import env as runtime_env
            from tuvl.core.auth.keys import swap_key_manager
            from tuvl.core.oidc.keys import swap_rsa_key
            from tuvl.runtime import code_executor as cx

            cx.set_executor(None)
            config.restore_settings(self._settings)
            runtime_env.uninstall()
            config_loader.clear_overrides()
            swap_key_manager(self._keys)
            swap_rsa_key(self._rsa_key)
            self._prepared.cleanup()
            if _running is self:
                _running = None


async def _close_pools() -> None:
    from tuvl import llm
    from tuvl.core.app import _stop_runtime
    from tuvl.core.datasources.postgres import close_db
    from tuvl.core.infra.http_client import aclose_all as close_http
    from tuvl.core.infra.redis import close_redis
    from tuvl.runtime.mcp_pool import aclose_all as close_mcp

    await _stop_runtime()
    await close_mcp()
    await close_http()
    await llm.aclose()
    await close_redis()
    await close_db()
