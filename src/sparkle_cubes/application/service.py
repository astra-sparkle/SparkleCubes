from collections.abc import Callable

from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.models import (
    BackendResult,
    CoreWarning,
    Package,
    UpdateItem,
)
from sparkle_cubes.core.plugins.models import BackendRecord, BackendStatus


class PackageService:
    """Frontend-neutral application service."""

    def __init__(self, backend: CoreBackend) -> None:
        self.backend = backend

    async def refresh_packages(self) -> BackendResult[list[Package]]:
        return await self.backend.list_installed()

    async def refresh_updates(self) -> BackendResult[list[UpdateItem]]:
        return await self.backend.check_updates()

    async def search_packages(
        self, query: str, source: str | None = None
    ) -> BackendResult[list[Package]]:
        return await self.backend.search_packages(query, source)

    async def resolve_package(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[Package | None]:
        return await self.backend.resolve_package(package_id, source)

    async def install(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[list[str]]:
        return await self.backend.install(package_id, source)

    async def uninstall(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[list[str]]:
        return await self.backend.uninstall(package_id, source)

    async def reload_providers(self) -> BackendResult[tuple[str, ...]]:
        return await self.backend.reload()

    async def list_sources(self) -> BackendResult[tuple[str, ...]]:
        return await self.backend.list_sources()

    async def list_plugins(self) -> BackendResult[list[BackendStatus]]:
        return await self.backend.plugins()

    async def install_plugin(
        self, plugin_id: str
    ) -> BackendResult[BackendRecord | None]:
        return await self.backend.install_plugin(plugin_id)

    async def install_plugin_from_url(
        self,
        url: str,
        *,
        sha256: str | None = None,
        confirmed: bool = False,
        name: str | None = None,
    ) -> BackendResult[BackendRecord | None]:
        return await self.backend.install_plugin_from_url(
            url, sha256=sha256, confirmed=confirmed, name=name
        )

    async def uninstall_plugin(self, plugin_id: str) -> BackendResult[bool]:
        return await self.backend.uninstall_plugin(plugin_id)

    async def reload_plugins(
        self, plugin_id: str | None = None
    ) -> BackendResult[tuple[str, ...]]:
        return await self.backend.reload_plugins(plugin_id)

    async def load_plugins(self) -> BackendResult[list[str]]:
        """Register providers for plugins already installed on disk."""

        controller = self.backend.plugin_controller
        if controller is None:
            return BackendResult(data=[], error="Plugin controller is not configured")
        await controller.load_installed()
        return BackendResult(data=list(controller.loaded))

    def subscribe_warnings(
        self, handler: Callable[[CoreWarning], object]
    ) -> Callable[[], None]:
        return self.backend.registry.subscribe_warnings(handler)
