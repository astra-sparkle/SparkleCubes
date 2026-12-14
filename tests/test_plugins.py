import contextlib
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import uuid

from sparkle_cubes.application.service import PackageService
from sparkle_cubes.cli import main
from sparkle_cubes.core.backend import SOURCE_WARNING_TEMPLATE, CoreBackend
from sparkle_cubes.core.plugins.catalog import BackendCatalog
from sparkle_cubes.core.plugins.installer import BackendInstaller
from sparkle_cubes.core.plugins.manager import PluginController
from sparkle_cubes.core.plugins.models import (
    BackendIncompatibleError,
    BackendInstallError,
    BackendSpec,
    PluginError,
    version_at_least,
)
from sparkle_cubes.core.registry import ProviderRegistry

PROVIDER_SOURCE = """
from collections.abc import AsyncIterator

from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider


class PluginProvider(PackageProvider):
    source = "{source}"
    plugin_kind = "{kind}"
    plugin_role = "{role}"
    plugin_name = "{name}"

    async def detect(self) -> bool:
        return True

    async def list_installed(self) -> list[Package]:
        return [Package("{source}-pkg", "Plugin Pkg", "1.0", "{source}")]

    async def check_updates(self) -> list[UpdateItem]:
        return []

    async def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        for item in items:
            yield item.name
"""

PAYLOAD = b"fake wheel payload"
URL = "https://example.test/plugin.whl"


def unique_module() -> str:
    return f"fake_backend_{uuid.uuid4().hex[:8]}"


def make_fetcher(payload: bytes = PAYLOAD):
    async def fetcher(url: str) -> bytes:
        return payload

    return fetcher


def make_runner(
    module: str,
    *,
    declared_role: str = "",
    declared_kind: str = "",
    distribution: str | None = None,
    version: str = "0.1.0",
):
    distribution = distribution or module

    async def runner(command):
        target = Path(command[command.index("--target") + 1])
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{module}.py").write_text(
            PROVIDER_SOURCE.format(
                source="arch",
                kind=declared_kind,
                role=declared_role,
                name=distribution,
            ),
            encoding="utf-8",
        )
        info = target / f"{distribution}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n",
            encoding="utf-8",
        )
        (info / "entry_points.txt").write_text(
            f"[sparkle_cubes.backends]\n{distribution} = {module}:PluginProvider\n",
            encoding="utf-8",
        )
        return 0, "ok"

    return runner


def make_spec(
    backend_id: str = "demo",
    *,
    module: str | None = None,
    version: str = "0.1.0",
    sha256: str | None = None,
    min_core_version: str = "0.1.0",
) -> BackendSpec:
    module = module or unique_module()
    digest = hashlib.sha256(PAYLOAD).hexdigest() if sha256 is None else sha256
    return BackendSpec(
        id=backend_id,
        name=backend_id.title(),
        description="Test backend",
        repository="owner/repo",
        version=version,
        entrypoint=f"{module}:PluginProvider",
        sha256=digest,
        min_core_version=min_core_version,
    )


def make_controller(
    system_store: Path,
    user_store: Path,
    *specs: BackendSpec,
    declared_role: str = "",
    declared_kind: str = "",
    distribution: str | None = None,
) -> tuple[PluginController, ProviderRegistry]:
    registry = ProviderRegistry()
    catalog = BackendCatalog(tuple(specs))
    module = specs[0].entrypoint.split(":")[0] if specs else unique_module()

    def factory(store: Path) -> BackendInstaller:
        return BackendInstaller(
            store,
            fetcher=make_fetcher(),
            runner=make_runner(
                module,
                declared_role=declared_role,
                declared_kind=declared_kind,
                distribution=distribution,
            ),
        )

    controller = PluginController(
        registry=registry,
        catalog=catalog,
        system_store=system_store,
        user_store=user_store,
        installer_factory=factory,
    )
    return controller, registry


class CatalogTests(unittest.TestCase):
    def test_external_catalog_overrides_and_extends_builtins(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.toml"
            path.write_text(
                """
[[backends]]
id = "arch"
name = "Arch (custom)"
repository = "owner/repo"
version = "0.9.0"
entrypoint = "custom.arch:ArchProvider"
sha256 = "abc"

[[backends]]
id = "demo"
name = "Demo"
repository = "owner/demo"
version = "0.1.0"
entrypoint = "demo:DemoProvider"
""",
                encoding="utf-8",
            )

            catalog = BackendCatalog.from_config(
                SimpleNamespace(backend_catalog=str(path))
            )

        self.assertEqual(catalog.require("arch").version, "0.9.0")
        self.assertEqual(catalog.require("demo").entrypoint, "demo:DemoProvider")

    def test_external_catalog_rejects_missing_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.toml"
            path.write_text(
                '[[backends]]\nid = "demo"\nrepository = "owner/demo"\nversion = "1"\n',
                encoding="utf-8",
            )
            with self.assertRaises(PluginError):
                BackendCatalog.from_config(SimpleNamespace(backend_catalog=str(path)))

    def test_version_comparison(self) -> None:
        self.assertTrue(version_at_least("0.2.0", "0.1.9"))
        self.assertFalse(version_at_least("0.1.0", "0.2.0"))
        self.assertTrue(version_at_least("0.1.0", ""))


class InstallerTests(unittest.IsolatedAsyncioTestCase):
    async def test_checksum_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            module = unique_module()
            installer = BackendInstaller(
                directory,
                fetcher=make_fetcher(),
                runner=make_runner(module, declared_role="backend"),
            )
            with self.assertRaises(BackendInstallError):
                await installer.install_url(URL, sha256="0" * 64)
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_url_install_discovers_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            installer = BackendInstaller(
                directory,
                fetcher=make_fetcher(),
                runner=make_runner(
                    unique_module(), declared_role="backend", distribution="npm-backend"
                ),
            )
            record = await installer.install_url(
                URL,
                sha256=hashlib.sha256(PAYLOAD).hexdigest(),
            )

            self.assertEqual(record.id, "npm-backend")
            self.assertEqual(record.kind, "third_party")
            self.assertTrue(record.entrypoint.endswith(":PluginProvider"))
            self.assertTrue(Path(record.path, "backend.json").is_file())


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_install_uses_system_store(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            system = Path(directory) / "system"
            user = Path(directory) / "user"
            spec = make_spec()
            controller, registry = make_controller(system, user, spec)

            record = await controller.install_official("demo")

            self.assertEqual(record.kind, "official")
            self.assertTrue(record.path.startswith(str(system)))
            self.assertFalse(user.exists())
            self.assertEqual(len(registry.providers), 1)
            self.assertEqual(registry.providers[0].backend_kind, "official")

            removed = await controller.uninstall("demo")
            self.assertTrue(removed)
            self.assertEqual(registry.providers, ())

    async def test_install_rejects_incompatible_backend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec(min_core_version="99.0.0")
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )

            with self.assertRaises(BackendIncompatibleError):
                await controller.install_official("demo")

            self.assertEqual(registry.providers, ())

    async def test_load_installed_reads_both_stores(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            system = Path(directory) / "system"
            user = Path(directory) / "user"
            spec = make_spec()
            first, _ = make_controller(system, user, spec)
            await first.install_official("demo")

            second_registry = ProviderRegistry()
            second = PluginController(
                registry=second_registry,
                catalog=BackendCatalog((spec,)),
                system_store=system,
                user_store=user,
            )
            loaded = await second.load_installed()

            self.assertEqual(len(loaded), 1)
            self.assertEqual(second.loaded, ("demo",))
            self.assertEqual(second_registry.providers[0].backend_kind, "official")
            await second.uninstall("demo")

    async def test_reload_swaps_provider_without_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec()
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )
            await controller.install_official("demo")

            record = await controller.reload("demo")

            self.assertEqual(record.id, "demo")
            self.assertEqual(len(registry.providers), 1)
            self.assertEqual(controller.loaded, ("demo",))
            await controller.uninstall("demo")

    async def test_list_plugins_reports_install_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            published = make_spec("demo")
            unpublished = make_spec("later", sha256="")
            controller, _ = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                published,
                unpublished,
            )
            await controller.install_official("demo")

            statuses = {status.id: status for status in await controller.list_plugins()}

            self.assertEqual(statuses["demo"].installed_version, "0.1.0")
            self.assertEqual(statuses["demo"].kind, "official")
            self.assertTrue(statuses["demo"].installable)
            self.assertFalse(statuses["later"].installable)
            await controller.uninstall("demo")

    async def test_url_install_requires_confirmation_without_checksum(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller, _ = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                declared_role="backend",
            )
            with self.assertRaises(BackendInstallError):
                await controller.install_url(URL)
            self.assertFalse((Path(directory) / "user").exists())

    async def test_url_install_uses_user_store_and_registers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            system = Path(directory) / "system"
            user = Path(directory) / "user"
            controller, registry = make_controller(
                system, user, declared_role="backend"
            )
            record = await controller.install_url(URL, confirmed=True, name="npm backend")

            self.assertEqual(record.kind, "third_party")
            self.assertTrue(record.path.startswith(str(user)))
            self.assertFalse(system.exists())
            self.assertEqual(registry.providers[0].backend_kind, "third_party")
            await controller.uninstall(record.id)

    async def test_url_install_cannot_use_reserved_official_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reserved = make_spec("arch")
            controller, _ = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                reserved,
                declared_role="backend",
            )
            with self.assertRaises(BackendInstallError):
                await controller.install_url(
                    URL,
                    sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                    plugin_id="arch",
                )

    async def test_third_party_plugin_must_declare_role(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user"
            )
            with self.assertRaises(BackendInstallError):
                await controller.install_url(
                    URL, sha256=hashlib.sha256(PAYLOAD).hexdigest()
                )
            self.assertEqual(registry.providers, ())
            user = Path(directory) / "user"
            self.assertEqual(list(user.iterdir()) if user.exists() else [], [])

    async def test_plugin_cannot_declare_itself_official(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller, registry = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                declared_role="backend",
                declared_kind="official",
            )
            with self.assertRaises(BackendInstallError):
                await controller.install_url(
                    URL, sha256=hashlib.sha256(PAYLOAD).hexdigest()
                )
            self.assertEqual(registry.providers, ())
            user = Path(directory) / "user"
            self.assertEqual(list(user.iterdir()) if user.exists() else [], [])


class CoreBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_plugin_management_delegates_to_controller(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec()
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )
            backend = CoreBackend(registry, plugin_controller=controller)

            listing = await backend.plugins()
            self.assertEqual(listing.data[0].id, "demo")

            installed = await backend.install_plugin("demo")
            self.assertEqual(installed.data.version, "0.1.0")

            removed = await backend.uninstall_plugin("demo")
            self.assertTrue(removed.data)

    async def test_without_controller_returns_error(self) -> None:
        backend = CoreBackend(ProviderRegistry())

        result = await backend.plugins()

        self.assertEqual(result.data, [])
        self.assertIn("Plugin controller is not configured", result.error)

    async def test_third_party_packages_carry_source_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller, registry = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                declared_role="backend",
                distribution="npm-backend",
            )
            record = await controller.install_url(URL, confirmed=True)
            backend = CoreBackend(registry, plugin_controller=controller)

            result = await backend.list_installed()

            self.assertEqual(len(result.data), 1)
            self.assertEqual(
                result.data[0].source_warning,
                SOURCE_WARNING_TEMPLATE.format(backend=record.name),
            )

    async def test_official_packages_have_no_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec()
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )
            await controller.install_official("demo")
            backend = CoreBackend(registry, plugin_controller=controller)

            result = await backend.list_installed()

            self.assertIsNone(result.data[0].source_warning)

    async def test_service_exposes_plugin_management(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec()
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )
            service = PackageService(
                CoreBackend(registry, plugin_controller=controller)
            )

            listing = await service.list_plugins()
            self.assertEqual(listing.data[0].id, "demo")

            installed = await service.install_plugin("demo")
            self.assertEqual(installed.data.version, "0.1.0")

            removed = await service.uninstall_plugin("demo")
            self.assertTrue(removed.data)


class CliPluginTests(unittest.TestCase):
    def test_plugins_and_official_install_commands(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            spec = make_spec()
            controller, registry = make_controller(
                Path(directory) / "system", Path(directory) / "user", spec
            )

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(
                    ["plugins"], registry=registry, plugin_controller=controller
                )
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output.getvalue())["plugins"][0]["id"], "demo")

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(
                    ["plugin-install-official", "demo"],
                    registry=registry,
                    plugin_controller=controller,
                )
            self.assertEqual(result, 0)
            self.assertEqual(
                json.loads(output.getvalue())["plugin"]["version"], "0.1.0"
            )

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(
                    ["plugin-uninstall", "demo"],
                    registry=registry,
                    plugin_controller=controller,
                )
            self.assertEqual(result, 0)
            self.assertTrue(json.loads(output.getvalue())["removed"])

    def test_url_install_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller, registry = make_controller(
                Path(directory) / "system",
                Path(directory) / "user",
                declared_role="backend",
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = main(
                    ["plugin-install-url", URL],
                    registry=registry,
                    plugin_controller=controller,
                )
            self.assertEqual(result, 1)
            self.assertIn("confirmation", json.loads(output.getvalue())["error"])


if __name__ == "__main__":
    unittest.main()
