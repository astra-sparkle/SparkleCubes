from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from sparkle_cubes.core.models import Package, UpdateItem


class PackageProvider(ABC):
    @abstractmethod
    async def detect(self) -> bool:
        """Return whether this provider is available in the current environment."""

    @abstractmethod
    async def list_installed(self) -> list[Package]:
        """List packages known to this provider."""

    @abstractmethod
    async def check_updates(self) -> list[UpdateItem]:
        """Return available updates."""

    @abstractmethod
    def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        """Apply updates and stream progress messages."""

    async def install(self, package_id: str) -> AsyncIterator[str] | str | None:
        """Install a package. Providers may override this or apply_updates."""
        return None

    async def uninstall(self, package_id: str) -> AsyncIterator[str] | str | None:
        """Uninstall a package. Providers may override this."""
        return None
