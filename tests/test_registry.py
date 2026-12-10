from collections.abc import AsyncIterator
import unittest

from pkg_hub.core.models import Package, UpdateItem
from pkg_hub.core.provider import PackageProvider
from pkg_hub.core.registry import ProviderRegistry


class FakeProvider(PackageProvider):
    def __init__(self, is_available: bool) -> None:
        self.is_available = is_available

    async def detect(self) -> bool:
        return self.is_available

    async def list_installed(self) -> list[Package]:
        return []

    async def check_updates(self) -> list[UpdateItem]:
        return []

    async def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        for item in items:
            yield item.name


class ProviderRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_available_returns_only_detected_providers(self) -> None:
        available = FakeProvider(True)
        unavailable = FakeProvider(False)
        registry = ProviderRegistry([available, unavailable])

        self.assertEqual(await registry.available(), (available,))


if __name__ == "__main__":
    unittest.main()
