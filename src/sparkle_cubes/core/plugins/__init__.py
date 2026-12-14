"""Backend (provider plugin) catalog, installation and lifecycle management."""

from sparkle_cubes.core.plugins.catalog import BUILTIN_BACKENDS, BackendCatalog
from sparkle_cubes.core.plugins.installer import BackendInstaller
from sparkle_cubes.core.plugins.manager import (
    BackendManager,
    PluginController,
    default_store_path,
    default_system_store_path,
    default_user_store_path,
    load_plugin,
    load_provider,
    unload_provider,
)
from sparkle_cubes.core.plugins.models import (
    BACKEND_ENTRYPOINT_GROUP,
    BackendIncompatibleError,
    BackendInstallError,
    BackendNotFoundError,
    BackendRecord,
    BackendSpec,
    BackendStatus,
    PluginError,
    PluginKind,
    normalize_kind,
    slug_id,
    version_at_least,
)

__all__ = [
    "BACKEND_ENTRYPOINT_GROUP",
    "BUILTIN_BACKENDS",
    "BackendCatalog",
    "BackendIncompatibleError",
    "BackendInstallError",
    "BackendInstaller",
    "BackendManager",
    "BackendNotFoundError",
    "BackendRecord",
    "BackendSpec",
    "BackendStatus",
    "PluginController",
    "PluginError",
    "PluginKind",
    "default_store_path",
    "default_system_store_path",
    "default_user_store_path",
    "load_plugin",
    "load_provider",
    "normalize_kind",
    "slug_id",
    "unload_provider",
    "version_at_least",
]
