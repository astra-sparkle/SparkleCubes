from collections.abc import AsyncIterator
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.config import (
    CONFIG_ENV_VAR,
    BackendConfig,
    ConfigError,
)
from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry


class SearchProvider(PackageProvider):
    def __init__(self, source: str, results: list[Package]) -> None:
        self.source = source
        self.results = results
        self.search_calls: list[str] = []

    async def detect(self) -> bool:
        return True

    async def list_installed(self) -> list[Package]:
        return []

    async def check_updates(self) -> list[UpdateItem]:
        return []

    async def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        for item in items:
            yield item.name

    async def search(self, query: str) -> list[Package]:
        self.search_calls.append(query)
        return list(self.results)


class BackendConfigTests(unittest.TestCase):
    def test_load_reads_provider_order_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(
                'providers = ["flatpak", "aur", "flatpak"]\n',
                encoding="utf-8",
            )

            config = BackendConfig.load(path)

        self.assertEqual(config.providers, ("flatpak", "aur"))

    def test_load_reads_positive_search_result_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("search_result_limit = 7\n", encoding="utf-8")

            config = BackendConfig.load(path)

        self.assertEqual(config.search_result_limit, 7)

    def test_load_rejects_non_positive_search_result_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("search_result_limit = 0\n", encoding="utf-8")

            with self.assertRaises(ConfigError):
                BackendConfig.load(path)

    def test_load_uses_environment_override(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "custom.toml"
            path.write_text('providers = ["plasmoid"]\n', encoding="utf-8")

            with mock.patch.dict(os.environ, {CONFIG_ENV_VAR: str(path)}):
                config = BackendConfig.load()

        self.assertEqual(config.providers, ("plasmoid",))

    def test_load_missing_default_file_keeps_registry_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": directory},
                clear=False,
            ):
                os.environ.pop(CONFIG_ENV_VAR, None)
                config = BackendConfig.load()

        self.assertEqual(config.providers, ())

    def test_load_rejects_missing_explicit_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ConfigError):
                BackendConfig.load(Path(directory) / "missing.toml")

    def test_load_rejects_invalid_provider_list(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('providers = "arch"\n', encoding="utf-8")

            with self.assertRaises(ConfigError):
                BackendConfig.load(path)


class ResolvePackageTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_returns_all_results_from_each_provider_in_order(self) -> None:
        aur = SearchProvider(
            "aur",
            [
                Package(
                    "foo-bin",
                    "Foo",
                    "1.0",
                    "aur",
                    install_size=1024,
                    download_size=512,
                    author="Example Author",
                    last_update="2026-01-02",
                ),
                Package("foo-debug", "Foo Debug", "1.0", "aur"),
            ],
        )
        arch = SearchProvider(
            "arch",
            [Package("foo", "Foo", "2.0", "arch"), Package("foo-extra", "Extra", "1.0", "arch")],
        )
        backend = CoreBackend(
            ProviderRegistry([aur, arch]),
            config=BackendConfig(("arch", "aur")),
        )

        result = await backend.search_packages("foo")

        self.assertEqual(
            result.data,
            [*arch.results, *aur.results],
        )
        self.assertEqual(result.data[2].author, "Example Author")
        self.assertEqual(arch.search_calls, ["foo"])
        self.assertEqual(aur.search_calls, ["foo"])

    async def test_search_uses_smaller_configured_result_limit(self) -> None:
        aur = SearchProvider(
            "aur",
            [Package(f"foo-{index}", f"Foo {index}", "1.0", "aur") for index in range(3)],
        )
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(
            ProviderRegistry([aur, arch]),
            config=BackendConfig(search_result_limit=2),
        )

        result = await backend.search_packages("foo")

        self.assertEqual(result.data, aur.results[:2])
        self.assertEqual(aur.search_calls, ["foo"])
        self.assertEqual(arch.search_calls, [])

    async def test_search_never_exceeds_backend_default_limit(self) -> None:
        aur = SearchProvider(
            "aur",
            [
                Package(f"foo-{index}", f"Foo {index}", "1.0", "aur")
                for index in range(101)
            ],
        )
        backend = CoreBackend(
            ProviderRegistry([aur]),
            config=BackendConfig(search_result_limit=101),
        )

        result = await backend.search_packages("foo")

        self.assertEqual(len(result.data), 100)

    async def test_search_with_source_calls_only_that_provider(self) -> None:
        aur = SearchProvider(
            "aur",
            [Package("foo-bin", "Foo", "1.0", "aur"), Package("foo-extra", "Extra", "1.0", "aur")],
        )
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(ProviderRegistry([aur, arch]))

        result = await backend.search_packages("foo", source="aur")

        self.assertEqual(result.data, aur.results)
        self.assertEqual(aur.search_calls, ["foo"])
        self.assertEqual(arch.search_calls, [])

    async def test_stops_after_first_exact_match_in_configured_order(self) -> None:
        aur = SearchProvider("aur", [Package("foo-bin", "Foo Bin", "1.0", "aur")])
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(
            ProviderRegistry([aur, arch]),
            config=BackendConfig(("arch", "aur")),
        )

        result = await backend.resolve_package("foo")

        self.assertEqual(result.data, Package("foo", "Foo", "2.0", "arch"))
        self.assertIsNone(result.error)
        self.assertEqual(arch.search_calls, ["foo"])
        self.assertEqual(aur.search_calls, [])

    async def test_resolve_matches_application_name_exactly(self) -> None:
        aur = SearchProvider("aur", [Package("other", "Other App", "1.0", "aur")])
        flatpak = SearchProvider(
            "flatpak",
            [Package("org.example.app", "Example-App", "2.0", "flatpak")],
        )
        backend = CoreBackend(
            ProviderRegistry([aur, flatpak]),
            config=BackendConfig(("aur", "flatpak")),
        )

        result = await backend.resolve_package("example app")

        self.assertEqual(result.data, flatpak.results[0])
        self.assertEqual(aur.search_calls, ["example app"])
        self.assertEqual(flatpak.search_calls, ["example app"])

    async def test_searches_past_provider_without_exact_match(self) -> None:
        aur = SearchProvider("aur", [Package("foo-bin", "Foo Bin", "1.0", "aur")])
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(
            ProviderRegistry([aur, arch]),
            config=BackendConfig(("aur", "arch")),
        )

        result = await backend.resolve_package("foo")

        self.assertEqual(result.data.source, "arch")
        self.assertEqual(aur.search_calls, ["foo"])
        self.assertEqual(arch.search_calls, ["foo"])

    async def test_compares_first_results_when_no_exact_match(self) -> None:
        aur = SearchProvider(
            "aur", [Package("foo-suite", "Foo Suite", "1.0", "aur")]
        )
        flatpak = SearchProvider(
            "flatpak", [Package("bar", "Bar", "1.0", "flatpak")]
        )
        backend = CoreBackend(
            ProviderRegistry([aur, flatpak]),
            config=BackendConfig(("aur", "flatpak")),
        )

        result = await backend.resolve_package("foo")

        self.assertEqual(result.data, Package("foo-suite", "Foo Suite", "1.0", "aur"))

    async def test_resolve_chooses_closest_partial_match_across_providers(self) -> None:
        aur = SearchProvider(
            "aur",
            [Package("firefox-browser-suite", "Firefox Browser Suite", "1.0", "aur")],
        )
        flatpak = SearchProvider(
            "flatpak", [Package("firefoxes", "Firefoxes", "1.0", "flatpak")]
        )
        backend = CoreBackend(
            ProviderRegistry([aur, flatpak]),
            config=BackendConfig(("aur", "flatpak")),
        )

        result = await backend.resolve_package("firefox")

        self.assertEqual(result.data, flatpak.results[0])

    async def test_source_limits_search_to_that_provider(self) -> None:
        aur = SearchProvider("aur", [Package("foo", "Foo", "1.0", "aur")])
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(
            ProviderRegistry([aur, arch]),
            config=BackendConfig(("arch", "aur")),
        )

        result = await backend.resolve_package("foo", source="aur")

        self.assertEqual(result.data.source, "aur")
        self.assertEqual(arch.search_calls, [])
        self.assertEqual(aur.search_calls, ["foo"])

    async def test_unconfigured_provider_is_not_searched(self) -> None:
        arch = SearchProvider("arch", [Package("foo", "Foo", "2.0", "arch")])
        backend = CoreBackend(
            ProviderRegistry([arch]),
            config=BackendConfig(("flatpak",)),
        )

        result = await backend.resolve_package("foo")

        self.assertIsNone(result.data)
        self.assertIn("No available provider", result.error or "")
        self.assertEqual(arch.search_calls, [])

    async def test_missing_package_returns_error(self) -> None:
        aur = SearchProvider("aur", [Package("bar", "Bar", "1.0", "aur")])
        backend = CoreBackend(
            ProviderRegistry([aur]),
            config=BackendConfig(("aur",)),
        )

        result = await backend.resolve_package("foo")

        self.assertIsNone(result.data)
        self.assertEqual(result.error, "No provider found package foo")


if __name__ == "__main__":
    unittest.main()
