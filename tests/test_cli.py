from collections.abc import AsyncIterator
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from sparkle_cubes.cli import main
from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry


class FakeProvider(PackageProvider):
    async def detect(self) -> bool:
        return True

    async def list_installed(self) -> list[Package]:
        return [Package("demo", "Demo", "1.0", "arch")]

    async def check_updates(self) -> list[UpdateItem]:
        return [UpdateItem("demo", "Demo", "1.0", "1.1", "arch")]

    async def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        for item in items:
            yield item.name


class CliTests(unittest.TestCase):
    def test_providers_lists_detected_providers_as_json(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = main(["providers"], registry=ProviderRegistry([FakeProvider()]))

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {"providers": ["FakeProvider"], "error": None},
        )

    def test_list_and_updates_return_core_models_as_json(self) -> None:
        registry = ProviderRegistry([FakeProvider()])

        for command, expected in (
            (
                "list",
                {
                    "packages": [{
                        "id": "demo",
                        "name": "Demo",
                        "version": "1.0",
                        "source": "arch",
                        "description": "",
                        "install_size": None,
                        "download_size": None,
                        "author": None,
                        "last_update": None,
                        "source_warning": None,
                    }],
                    "error": None,
                },
            ),
            (
                "updates",
                {
                    "updates": [{
                        "package_id": "demo",
                        "name": "Demo",
                        "old_version": "1.0",
                        "new_version": "1.1",
                        "source": "arch",
                        "download_size": None,
                    }],
                    "error": None,
                },
            ),
        ):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main([command], registry=registry)

            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output.getvalue()), expected)

    def test_install_and_uninstall_use_registry_provider_actions(self) -> None:
        class ActionProvider(FakeProvider):
            async def install(self, package_id: str) -> AsyncIterator[str]:
                yield f"installed {package_id}"

            async def uninstall(self, package_id: str) -> AsyncIterator[str]:
                yield f"uninstalled {package_id}"

        for command, expected in (
            ("install", "installed demo"),
            ("uninstall", "uninstalled demo"),
        ):
            registry = ProviderRegistry([ActionProvider()])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main([command, "demo"], registry=registry)

            self.assertEqual(result, 0)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["output"], [expected])
            self.assertIsNone(payload["error"])

    def test_resolve_uses_configured_provider_order(self) -> None:
        class SearchProvider(FakeProvider):
            def __init__(self, source: str, package: Package) -> None:
                self.source = source
                self.package = package
                self.search_calls = 0

            async def search(self, query: str) -> list[Package]:
                self.search_calls += 1
                return [self.package]

        aur = SearchProvider("aur", Package("foo-bin", "Foo Bin", "1.0", "aur"))
        arch = SearchProvider("arch", Package("foo", "Foo", "2.0", "arch"))
        registry = ProviderRegistry([aur, arch])

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('providers = ["arch", "aur"]\n', encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(
                    ["--config", str(config), "resolve", "foo"], registry=registry
                )

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "package": {
                    "id": "foo",
                    "name": "Foo",
                    "version": "2.0",
                    "source": "arch",
                    "description": "",
                    "install_size": None,
                    "download_size": None,
                    "author": None,
                    "last_update": None,
                    "source_warning": None,
                },
                "error": None,
            },
        )
        self.assertEqual(arch.search_calls, 1)
        self.assertEqual(aur.search_calls, 0)

    def test_list_returns_partial_data_and_detection_error(self) -> None:
        class OfflineProvider(FakeProvider):
            async def detect(self) -> bool:
                raise ConnectionError("network unavailable")

        warnings: list[object] = []
        registry = ProviderRegistry([OfflineProvider(), FakeProvider()])
        registry.subscribe_warnings(warnings.append)
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = main(["list"], registry=registry)

        self.assertEqual(result, 1)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "packages": [{
                    "id": "demo",
                    "name": "Demo",
                    "version": "1.0",
                    "source": "arch",
                    "description": "",
                    "install_size": None,
                    "download_size": None,
                    "author": None,
                    "last_update": None,
                    "source_warning": None,
                }],
                "error": "detect failed: ConnectionError: network unavailable",
            },
        )
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].operation, "detect")

    def test_list_returns_partial_data_and_operation_error(self) -> None:
        class OfflineProvider(FakeProvider):
            async def list_installed(self) -> list[Package]:
                raise OSError("network unavailable")

        registry = ProviderRegistry([OfflineProvider(), FakeProvider()])
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = main(["list"], registry=registry)

        self.assertEqual(result, 1)
        payload = json.loads(output.getvalue())
        self.assertEqual(len(payload["packages"]), 1)
        self.assertEqual(
            payload["error"],
            "list_installed failed: OSError: network unavailable",
        )

    def test_action_without_provider_returns_error_in_response(self) -> None:
        warnings: list[object] = []
        registry = ProviderRegistry()
        registry.subscribe_warnings(warnings.append)
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = main(["install", "demo"], registry=registry)

        self.assertEqual(result, 1)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "action": "install",
                "package_id": "demo",
                "output": [],
                "error": "No available provider for package demo",
            },
        )
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].operation, "install")
