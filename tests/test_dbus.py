import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict
import inspect
import json
import unittest
from unittest.mock import patch

from dbus_fast import BusType, DBusError, ErrorType, NameFlag, RequestNameReply
from dbus_fast.service import ServiceInterface

from sparkle_cubes.application.service import PackageService
from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry
from sparkle_cubes.ipc import dbus_service
from sparkle_cubes.ipc.dbus_service import (
    INTERFACE_NAME,
    OBJECT_PATH,
    SERVICE_NAME,
    ServiceLogic,
    SparkleCubesDBusInterface,
    serve,
)


class DemoProvider(PackageProvider):
    source = "demo"

    async def detect(self) -> bool:
        return True

    async def list_installed(self) -> list[Package]:
        return [Package("demo", "Demo", "1.0", "demo")]

    async def check_updates(self) -> list[UpdateItem]:
        return [UpdateItem("demo", "Demo", "1.0", "1.1", "demo")]

    async def apply_updates(self, items: list[UpdateItem]) -> AsyncIterator[str]:
        for item in items:
            yield item.name

    async def search(self, query: str) -> list[Package]:
        return [Package("demo", "Demo", "1.0", "demo")]

    async def install(self, package_id: str) -> AsyncIterator[str]:
        yield f"installed {package_id}"

    async def uninstall(self, package_id: str) -> AsyncIterator[str]:
        yield f"uninstalled {package_id}"


class OtherProvider(DemoProvider):
    source = "other"

    async def search(self, query: str) -> list[Package]:
        return [Package("demo-other", "Demo Other", "1.0", "other")]


class NamedProvider(DemoProvider):
    """Provider with no source attribute to exercise the class-name fallback."""

    @property
    def source(self):
        return None


def make_service(*providers: PackageProvider) -> PackageService:
    return PackageService(CoreBackend(ProviderRegistry(providers or [DemoProvider()])))


async def call_method(interface: SparkleCubesDBusInterface, name: str, *args):
    for dbus_method in ServiceInterface._get_methods(interface):
        if dbus_method.name == name:
            result = dbus_method.fn(interface, *args)
            if inspect.isawaitable(result):
                result = await result
            return result
    raise AssertionError(f"Method not found: {name}")


class DBusInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_introspection_lists_documented_methods_signals_and_properties(
        self,
    ) -> None:
        interface = SparkleCubesDBusInterface(make_service())
        try:
            introspection = interface.introspect()
        finally:
            interface.close()

        self.assertEqual(introspection.name, INTERFACE_NAME)
        methods = {method.name: method for method in introspection.methods}
        self.assertEqual(
            set(methods),
            {
                "RefreshPackages",
                "RefreshUpdates",
                "SearchPackages",
                "ResolvePackage",
                "ReloadProviders",
                "ListSources",
                "ListPlugins",
                "LoadPlugins",
                "ReloadPlugins",
                "Install",
                "Uninstall",
                "InstallPlugin",
                "InstallPluginFromUrl",
                "UninstallPlugin",
                "GetOperation",
            },
        )
        self.assertEqual(methods["SearchPackages"].in_signature, "ss")
        self.assertEqual(methods["InstallPluginFromUrl"].in_signature, "ssbs")
        self.assertEqual(methods["Install"].in_signature, "ss")
        self.assertEqual({signal.name for signal in introspection.signals}, {
            "Warning",
            "OperationFinished",
        })
        self.assertEqual(
            {prop.name for prop in introspection.properties},
            {"ApiVersion", "ServiceVersion"},
        )
        self.assertFalse(any("elevat" in name.casefold() for name in methods))

    async def test_query_methods_return_backend_result_json_envelopes(self) -> None:
        interface = SparkleCubesDBusInterface(
            make_service(DemoProvider(), OtherProvider())
        )
        try:
            packages = json.loads(await call_method(interface, "RefreshPackages"))
            updates = json.loads(await call_method(interface, "RefreshUpdates"))
            sources = json.loads(await call_method(interface, "ListSources"))
            search = json.loads(
                await call_method(interface, "SearchPackages", "demo", "")
            )
            resolved = json.loads(
                await call_method(interface, "ResolvePackage", "demo", "demo")
            )
        finally:
            await interface.aclose()

        self.assertIsNone(packages["error"])
        self.assertEqual(
            packages["data"][0], asdict(Package("demo", "Demo", "1.0", "demo"))
        )
        self.assertEqual(updates["data"][0]["package_id"], "demo")
        self.assertEqual(sources, {"data": ["demo", "other"], "error": None})
        self.assertEqual(search["data"][0]["id"], "demo")
        self.assertEqual(resolved["data"]["source"], "demo")

    async def test_empty_string_optional_arguments_mean_none(self) -> None:
        interface = SparkleCubesDBusInterface(
            make_service(DemoProvider(), OtherProvider())
        )
        try:
            filtered = json.loads(
                await call_method(interface, "SearchPackages", "demo", "demo")
            )
            all_sources = json.loads(
                await call_method(interface, "SearchPackages", "demo", "")
            )
        finally:
            await interface.aclose()

        self.assertEqual(len(filtered["data"]), 1)
        self.assertEqual(filtered["data"][0]["source"], "demo")
        self.assertEqual(
            {package["source"] for package in all_sources["data"]},
            {"demo", "other"},
        )

    async def test_list_sources_falls_back_to_provider_class_name(self) -> None:
        service = make_service(NamedProvider())
        logic = ServiceLogic(service)
        try:
            result = json.loads(await logic.list_sources())
        finally:
            await logic.aclose()
        self.assertEqual(result, {"data": ["NamedProvider"], "error": None})

    async def test_install_runs_as_operation_and_exposes_result(self) -> None:
        interface = SparkleCubesDBusInterface(make_service())
        try:
            started = json.loads(
                await call_method(interface, "Install", "demo", "")
            )
            self.assertIsNone(started["error"])
            self.assertEqual(started["action"], "install")
            operation_id = started["operation_id"]

            current = json.loads(
                await call_method(interface, "GetOperation", operation_id)
            )
            for _ in range(50):
                if current["state"] == "finished":
                    break
                await asyncio.sleep(0.01)
                current = json.loads(
                    await call_method(interface, "GetOperation", operation_id)
                )
        finally:
            await interface.aclose()

        self.assertEqual(current["state"], "finished")
        self.assertEqual(
            current["result"],
            {"data": ["installed demo"], "error": None},
        )

    async def test_unknown_operation_is_reported_without_error(self) -> None:
        interface = SparkleCubesDBusInterface(make_service())
        try:
            result = json.loads(
                await call_method(interface, "GetOperation", "missing")
            )
        finally:
            interface.close()
        self.assertEqual(
            result,
            {
                "operation_id": "missing",
                "action": None,
                "state": "unknown",
                "result": None,
            },
        )

    async def test_invalid_arguments_raise_dbus_invalid_args(self) -> None:
        interface = SparkleCubesDBusInterface(make_service())
        try:
            for method, args in (
                ("Install", ("", "")),
                ("Install", ("demo\nrm", "")),
                ("Install", ("x" * 2048, "")),
                ("InstallPlugin", ("",)),
                ("InstallPluginFromUrl", ("https://example.test/p.whl", "a" * 2048)),
            ):
                with self.subTest(method=method, args=args):
                    with self.assertRaises(DBusError) as caught:
                        await call_method(interface, method, *args)
                    self.assertEqual(caught.exception.type, ErrorType.INVALID_ARGS)
        finally:
            interface.close()

    async def test_plugin_operation_returns_core_error_when_unconfigured(self) -> None:
        interface = SparkleCubesDBusInterface(make_service())
        try:
            started = json.loads(
                await call_method(interface, "InstallPluginFromUrl", "https://x/y", "", False, "")
            )
            operation_id = started["operation_id"]
            current = json.loads(
                await call_method(interface, "GetOperation", operation_id)
            )
            for _ in range(50):
                if current["state"] == "finished":
                    break
                await asyncio.sleep(0.01)
                current = json.loads(
                    await call_method(interface, "GetOperation", operation_id)
                )
        finally:
            await interface.aclose()

        self.assertEqual(current["state"], "finished")
        self.assertIsNone(current["result"]["data"])
        self.assertIn("Plugin controller is not configured", current["result"]["error"])

    async def test_warnings_are_forwarded_from_core_subscription(self) -> None:
        class BrokenProvider(DemoProvider):
            async def detect(self) -> bool:
                raise ConnectionError("offline")

        warnings = []
        service = make_service(BrokenProvider(), DemoProvider())
        logic = ServiceLogic(service, on_warning=warnings.append)
        try:
            result = json.loads(await logic.refresh_packages())
        finally:
            await logic.aclose()
        self.assertEqual(len(result["data"]), 1)
        self.assertIn("offline", result["error"])
        self.assertEqual(warnings[0].source, "BrokenProvider")
        self.assertEqual(warnings[0].operation, "detect")


class DBusServiceRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_serve_uses_session_bus_and_exports_service(self) -> None:
        recorded = {}

        class FakeBus:
            connected = True

            async def connect(self):
                return self

            def export(self, path, interface):
                recorded["path"] = path
                recorded["interface"] = interface

            async def request_name(self, name, flags=NameFlag.NONE):
                recorded["name"] = name
                recorded["flags"] = flags
                return RequestNameReply.PRIMARY_OWNER

            async def wait_for_disconnect(self):
                return None

            def disconnect(self):
                recorded["disconnected"] = True

        class FakeMessageBus:
            def __init__(self, **kwargs):
                recorded["bus_kwargs"] = kwargs
                self._bus = FakeBus()

            async def connect(self):
                return self._bus

        with patch.object(dbus_service, "MessageBus", FakeMessageBus):
            await serve(make_service())

        self.assertEqual(recorded["bus_kwargs"].get("bus_type"), BusType.SESSION)
        self.assertNotIn("bus_address", {
            key: value for key, value in recorded["bus_kwargs"].items()
            if value is not None
        })
        self.assertEqual(recorded["name"], SERVICE_NAME)
        self.assertEqual(recorded["path"], OBJECT_PATH)
        self.assertIsInstance(recorded["interface"], SparkleCubesDBusInterface)
        self.assertEqual(recorded["flags"], NameFlag.DO_NOT_QUEUE)
        self.assertTrue(recorded["disconnected"])


if __name__ == "__main__":
    unittest.main()
