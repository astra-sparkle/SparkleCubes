from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from sparkle_cubes.core.models import Package, UpdateItem


class PackageProvider(ABC):
    # Third-party plugins declare their role (e.g. "backend" or "feature") and
    # a display name. Official backends do not need to declare a role: Core
    # derives official status from the system install location. Plugins must
    # never declare themselves official.
    plugin_role: str = ""
    plugin_features: tuple[str, ...] = ()
    plugin_name: str = ""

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

    async def search(self, query: str) -> list[Package]:
        """Return packages matching an application name or package id.

        Providers should populate available Package metadata such as install and
        download sizes, author, and last update date.
        """
        return []

    async def install(self, package_id: str) -> AsyncIterator[str] | str | None:
        """Install a package. Providers may override this or apply_updates."""
        return None

    async def uninstall(self, package_id: str) -> AsyncIterator[str] | str | None:
        """Uninstall a package. Providers may override this."""
        return None
