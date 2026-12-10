from collections.abc import AsyncIterator
import unittest

from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry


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

    async def test_exception_marks_provider_unavailable_for_session(self) -> None:
        class BrokenProvider(FakeProvider):
            async def detect(self) -> bool:
                raise RuntimeError("not responding")

        provider = BrokenProvider(True)
        registry = ProviderRegistry([provider])
        warnings: list[object] = []
        registry.subscribe_warnings(warnings.append)

        self.assertEqual(await registry.available(), ())
        self.assertFalse(registry.is_available_now(provider))
        self.assertEqual(await registry.available(), ())
        self.assertEqual(len(warnings), 1)
        self.assertIn("not responding", warnings[0].message)

    async def test_reload_clears_unavailable_provider(self) -> None:
        provider = FakeProvider(True)
        registry = ProviderRegistry([provider], operation_timeout=0.01)

        registry.mark_unavailable(provider, "test", RuntimeError("failure"))
        reloaded = await registry.reload()

        self.assertEqual(reloaded, (provider,))


if __name__ == "__main__":
    unittest.main()
