"""Unified plugin controller: catalog, install, load, unload and hot reload.

Official backends live in a system directory and are implicitly backends; they
never self-declare official status. Third-party plugins live in the user
directory and must declare their role (``backend``, ``feature``, ...).
"""

from __future__ import annotations

from dataclasses import asdict, replace
import importlib
import json
import os
from pathlib import Path
import sys

from sparkle_cubes import __version__
from sparkle_cubes.core.plugins.catalog import BackendCatalog
from sparkle_cubes.core.plugins.installer import (
    METADATA_FILENAME,
    BackendInstaller,
)
from sparkle_cubes.core.plugins.models import (
    BackendInstallError,
    BackendIncompatibleError,
    BackendNotFoundError,
    BackendRecord,
    BackendStatus,
    PluginError,
    version_at_least,
)
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry

SYSTEM_STORE_ENV_VAR = "SPARKLE_CUBES_SYSTEM_PLUGIN_DIR"
USER_STORE_ENV_VAR = "SPARKLE_CUBES_USER_PLUGIN_DIR"


def default_system_store_path() -> Path:
    override = os.environ.get(SYSTEM_STORE_ENV_VAR)
    if override:
        return Path(override).expanduser()
    return Path("/var/lib/sparkle-cubes/plugins")


def default_user_store_path() -> Path:
    override = os.environ.get(USER_STORE_ENV_VAR)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "sparklecubes" / "plugins"


# Backwards-compatible alias for earlier callers.
default_store_path = default_user_store_path


def load_plugin(record: BackendRecord) -> object:
    """Import and instantiate the entrypoint described by ``record``."""

    path = Path(record.path)
    if not path.is_dir():
        raise PluginError(f"Plugin directory is missing: {path}")

    entry = str(path)
    if entry not in sys.path:
        sys.path.insert(0, entry)

    module_name, separator, attribute = record.entrypoint.partition(":")
    if not separator or not attribute:
        raise PluginError(
            f"Plugin '{record.id}' has an invalid entrypoint: {record.entrypoint}"
        )
    module = importlib.import_module(module_name)
    target = getattr(module, attribute, None)
    if target is None:
        raise PluginError(
            f"Plugin '{record.id}' entrypoint {record.entrypoint} was not found"
        )
    return target()


def load_provider(record: BackendRecord) -> PackageProvider:
    """Like :func:`load_plugin`, but require a ``PackageProvider``."""

    plugin = load_plugin(record)
    if not isinstance(plugin, PackageProvider):
        raise PluginError(
            f"Plugin '{record.id}' entrypoint does not return a PackageProvider"
        )
    return plugin


def unload_provider(record: BackendRecord) -> None:
    """Remove a plugin's import path and cached modules (best effort)."""

    entry = str(Path(record.path))
    sys.path[:] = [path for path in sys.path if path != entry]

    root = record.entrypoint.partition(":")[0].partition(".")[0]
    if not root:
        return
    for name in [name for name in sys.modules if name == root or name.startswith(root + ".")]:
        sys.modules.pop(name, None)


class PluginController:
    """Manage every backend plugin, official or third-party.

    Authority lives in ``CoreBackend``. The controller performs the mechanics
    and derives the plugin kind from its install location: the system store is
    official, the user store is third-party.
    """

    def __init__(
        self,
        *,
        registry: ProviderRegistry,
        catalog: BackendCatalog,
        system_store: str | Path | None = None,
        user_store: str | Path | None = None,
        installer_factory=None,
    ) -> None:
        self.registry = registry
        self.catalog = catalog
        self.system_store = (
            Path(system_store).expanduser()
            if system_store is not None
            else default_system_store_path()
        )
        self.user_store = (
            Path(user_store).expanduser()
            if user_store is not None
            else default_user_store_path()
        )
        factory = installer_factory or (lambda path: BackendInstaller(path))
        self.system_installer = factory(self.system_store)
        self.user_installer = factory(self.user_store)
        self._loaded: dict[str, PackageProvider] = {}
        self._features: dict[str, object] = {}
        self._records: dict[str, BackendRecord] = {}

    @property
    def loaded(self) -> tuple[str, ...]:
        return tuple(self._loaded)

    def is_official_id(self, plugin_id: str) -> bool:
        return self.catalog.get(plugin_id) is not None

    def _scan(self, store: Path, kind: str) -> dict[str, BackendRecord]:
        records: dict[str, BackendRecord] = {}
        if not store.is_dir():
            return records
        for entry in sorted(store.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            metadata = entry / METADATA_FILENAME
            if not metadata.is_file():
                continue
            try:
                data = json.loads(metadata.read_text(encoding="utf-8"))
                record = BackendRecord(
                    id=str(data["id"]),
                    name=str(data.get("name", data["id"])),
                    version=str(data.get("version", "0")),
                    entrypoint=str(data["entrypoint"]),
                    repository=str(data.get("repository", "")),
                    path=str(entry),
                    installed_at=str(data.get("installed_at", "")),
                    # Location is authoritative, not any stored/declared value.
                    kind=kind,
                    role=str(data.get("role", "backend")) or "backend",
                    features=tuple(str(item) for item in data.get("features", ()) or ()),
                )
            except (OSError, ValueError, KeyError):
                continue
            records[record.id] = record
        return records

    def discover(self) -> dict[str, BackendRecord]:
        records = self._scan(self.system_store, "official")
        for plugin_id, record in self._scan(self.user_store, "third_party").items():
            records.setdefault(plugin_id, record)
        self._records.update(records)
        return records

    async def load_installed(self) -> list[PackageProvider]:
        loaded: list[PackageProvider] = []
        for record in self.discover().values():
            if record.id in self._loaded:
                loaded.append(self._loaded[record.id])
                continue
            if record.id in self._features:
                continue
            spec = self.catalog.get(record.id)
            if spec is not None and not self._compatible(spec):
                self.registry.warn(
                    "plugins",
                    "load",
                    f"Plugin '{record.id}' requires Core "
                    f"{spec.min_core_version} or newer; this is {__version__}",
                )
                continue
            try:
                plugin, record = self._load_record(record)
            except Exception as exc:
                self.registry.warn(
                    "plugins", "load", f"Could not load plugin '{record.id}': {exc}"
                )
                continue
            if isinstance(plugin, PackageProvider):
                self.registry.register(plugin)
                self._loaded[record.id] = plugin
                loaded.append(plugin)
            else:
                self._features[record.id] = plugin
        return loaded

    async def list_plugins(self) -> list[BackendStatus]:
        records = self.discover()
        statuses: list[BackendStatus] = []
        for spec in self.catalog.specs:
            record = records.get(spec.id)
            compatible = self._compatible(spec)
            installable = spec.is_published and compatible
            reason: str | None = None
            if not spec.is_published:
                reason = "Not published for this Core release"
            elif not compatible:
                reason = (
                    f"Requires Core {spec.min_core_version} or newer; "
                    f"this is {__version__}"
                )
            statuses.append(
                BackendStatus(
                    id=spec.id,
                    name=spec.name,
                    description=spec.description,
                    repository=spec.repository,
                    version=spec.version,
                    kind="official",
                    installed_version=record.version if record else None,
                    compatible=compatible,
                    installable=installable,
                    reason=reason,
                    role="backend",
                )
            )
        official_ids = {spec.id for spec in self.catalog.specs}
        for record in records.values():
            if record.id in official_ids:
                continue
            statuses.append(
                BackendStatus(
                    id=record.id,
                    name=record.name,
                    description="User-installed plugin",
                    repository=record.repository,
                    version=record.version,
                    kind=record.kind,
                    installed_version=record.version,
                    compatible=True,
                    installable=False,
                    reason="Installed user plugin",
                    role=record.role,
                    features=record.features,
                )
            )
        return statuses

    async def install_official(self, plugin_id: str) -> BackendRecord:
        spec = self.catalog.require(plugin_id)
        if not spec.is_published:
            raise BackendInstallError(
                f"Backend '{plugin_id}' is not published for this Core release"
            )
        if not self._compatible(spec):
            raise BackendIncompatibleError(
                f"Backend '{plugin_id}' requires Core {spec.min_core_version} "
                f"or newer; this is {__version__}"
            )
        self._unload(plugin_id)
        record = await self.system_installer.install_spec(spec)
        try:
            plugin, record = self._load_record(record)
        except Exception as exc:
            await self.system_installer.uninstall(record.id)
            raise BackendInstallError(
                f"Backend '{record.id}' installed but could not be loaded: {exc}"
            ) from exc
        if not isinstance(plugin, PackageProvider):
            await self.system_installer.uninstall(record.id)
            raise BackendInstallError(
                f"Official backend '{record.id}' must provide a PackageProvider"
            )
        self.registry.register(plugin)
        self._loaded[record.id] = plugin
        self._records[record.id] = record
        return record

    async def install_url(
        self,
        url: str,
        *,
        sha256: str | None = None,
        confirmed: bool = False,
        plugin_id: str | None = None,
        name: str | None = None,
    ) -> BackendRecord:
        if not sha256 and not confirmed:
            raise BackendInstallError(
                "Refusing to install an unverified plugin without explicit confirmation"
            )
        if plugin_id and self.is_official_id(plugin_id):
            raise BackendInstallError(
                f"'{plugin_id}' is a reserved official backend id"
            )

        record = await self.user_installer.install_url(
            url, sha256=sha256, plugin_id=plugin_id, name=name
        )
        if self.is_official_id(record.id):
            await self.user_installer.uninstall(record.id)
            raise BackendInstallError(
                f"Plugin id '{record.id}' collides with a reserved official backend"
            )

        self._unload(record.id)
        try:
            plugin, record = self._load_record(record)
        except Exception as exc:
            await self.user_installer.uninstall(record.id)
            raise BackendInstallError(
                f"Plugin '{record.id}' installed but could not be loaded: {exc}"
            ) from exc
        if isinstance(plugin, PackageProvider):
            self.registry.register(plugin)
            self._loaded[record.id] = plugin
        else:
            self._features[record.id] = plugin
        self._records[record.id] = record
        return record

    async def uninstall(self, plugin_id: str) -> bool:
        self._unload(plugin_id)
        record = self.discover().get(plugin_id)
        installer = (
            self.system_installer
            if record is not None and record.kind == "official"
            else self.user_installer
        )
        removed = await installer.uninstall(plugin_id)
        if not removed and record is None:
            removed = await self.system_installer.uninstall(plugin_id)
        self._records.pop(plugin_id, None)
        self._features.pop(plugin_id, None)
        return removed

    async def reload(self, plugin_id: str) -> BackendRecord:
        record = self.discover().get(plugin_id)
        if record is None:
            raise BackendNotFoundError(f"Plugin is not installed: {plugin_id}")
        self._unload(plugin_id)
        plugin, record = self._load_record(record)
        if isinstance(plugin, PackageProvider):
            self.registry.register(plugin)
            self._loaded[plugin_id] = plugin
        else:
            self._features[plugin_id] = plugin
        return record

    async def reload_all(self) -> list[BackendRecord]:
        for plugin_id in list(self._loaded) + list(self._features):
            self._unload(plugin_id)
        await self.load_installed()
        records = self.discover()
        return [
            records[plugin_id]
            for plugin_id in set(self._loaded) | set(self._features)
            if plugin_id in records
        ]

    def _load_record(self, record: BackendRecord) -> tuple[object, BackendRecord]:
        plugin = load_plugin(record)

        declared_kind = str(getattr(plugin, "plugin_kind", "")).strip().casefold()
        if declared_kind == "official":
            raise PluginError(
                "Plugins must not declare themselves official; official status "
                "is derived from the system install location"
            )

        if record.kind == "official":
            if not isinstance(plugin, PackageProvider):
                raise PluginError(
                    f"Official backend '{record.id}' must be a PackageProvider"
                )
            if not str(getattr(plugin, "source", "")).strip():
                plugin.source = record.id
            role = "backend"
        else:
            role = str(getattr(plugin, "plugin_role", "")).strip().casefold()
            if not role:
                raise PluginError(
                    f"Third-party plugin '{record.id}' must declare plugin_role"
                )
            if role in ("official", "third_party"):
                raise PluginError(
                    "plugin_role must describe function (e.g. 'backend', "
                    "'feature'), not trust level"
                )
            if role == "backend":
                if not isinstance(plugin, PackageProvider):
                    raise PluginError(
                        f"Backend plugin '{record.id}' must be a PackageProvider"
                    )
                if not str(getattr(plugin, "source", "")).strip():
                    raise PluginError(
                        f"Backend plugin '{record.id}' must declare source"
                    )

        features = tuple(
            str(item) for item in (getattr(plugin, "plugin_features", ()) or ())
        )
        if isinstance(plugin, PackageProvider):
            plugin.backend_id = record.id
            plugin.backend_kind = record.kind
            plugin.backend_name = record.name
            plugin.backend_role = role

        updated = replace(record, role=role, features=features)
        self._persist(updated)
        return plugin, updated

    def _persist(self, record: BackendRecord) -> None:
        metadata = Path(record.path) / METADATA_FILENAME
        if not metadata.parent.is_dir():
            return
        try:
            metadata.write_text(
                json.dumps(asdict(record), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _compatible(self, spec: object) -> bool:
        minimum = getattr(spec, "min_core_version", "")
        return version_at_least(__version__, minimum)

    def _unload(self, plugin_id: str) -> None:
        provider = self._loaded.pop(plugin_id, None)
        if provider is not None:
            self.registry.unregister(provider)
        self._features.pop(plugin_id, None)
        record = self._records.get(plugin_id) or self.discover().get(plugin_id)
        if record is not None:
            unload_provider(record)


# Backwards-compatible alias for earlier callers.
BackendManager = PluginController
