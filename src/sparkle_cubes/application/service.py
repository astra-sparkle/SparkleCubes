from collections.abc import Callable

from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.models import (
    BackendResult,
    CoreWarning,
    Package,
    UpdateItem,
)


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

    def subscribe_warnings(
        self, handler: Callable[[CoreWarning], object]
    ) -> Callable[[], None]:
        return self.backend.registry.subscribe_warnings(handler)
