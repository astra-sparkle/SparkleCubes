from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from pkg_hub.core.models import Package, UpdateItem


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
