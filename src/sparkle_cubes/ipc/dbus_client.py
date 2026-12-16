"""Asyncio client adapter for the SparkleCubes session D-Bus service."""

import asyncio
from collections.abc import Callable
import json
from typing import Any

from dbus_fast import BusType
from dbus_fast.aio import MessageBus

from sparkle_cubes.ipc.dbus_service import (
    INTERFACE_NAME,
    OBJECT_PATH,
    SERVICE_NAME,
)


class DBusClient:
    """Typed convenience wrapper around the ``org.sparklecubes.Service`` API."""

    def __init__(self, bus: MessageBus, interface: Any) -> None:
        self._bus = bus
        self._interface = interface

    @classmethod
    async def connect(cls, *, bus_address: str | None = None) -> "DBusClient":
        bus = await MessageBus(
            bus_address=bus_address, bus_type=BusType.SESSION
        ).connect()
        try:
            introspection = await bus.introspect(SERVICE_NAME, OBJECT_PATH)
            proxy = bus.get_proxy_object(
                SERVICE_NAME, OBJECT_PATH, introspection
            )
            interface = proxy.get_interface(INTERFACE_NAME)
        except Exception:
            bus.disconnect()
            raise
        return cls(bus, interface)

    def close(self) -> None:
        self._bus.disconnect()

    async def api_version(self) -> int:
        return int(await self._interface.get_api_version())

    async def service_version(self) -> str:
        return str(await self._interface.get_service_version())

    async def refresh_packages(self) -> dict[str, Any]:
        return _decode(await self._interface.call_refresh_packages())

    async def refresh_updates(self) -> dict[str, Any]:
        return _decode(await self._interface.call_refresh_updates())

    async def search_packages(
        self, query: str, source: str = ""
    ) -> dict[str, Any]:
        return _decode(await self._interface.call_search_packages(query, source))

    async def resolve_package(
        self, package_id: str, source: str = ""
    ) -> dict[str, Any]:
        return _decode(
            await self._interface.call_resolve_package(package_id, source)
        )

    async def reload_providers(self) -> dict[str, Any]:
        return _decode(await self._interface.call_reload_providers())

    async def list_sources(self) -> dict[str, Any]:
        return _decode(await self._interface.call_list_sources())

    async def list_plugins(self) -> dict[str, Any]:
        return _decode(await self._interface.call_list_plugins())

    async def load_plugins(self) -> dict[str, Any]:
        return _decode(await self._interface.call_load_plugins())

    async def reload_plugins(self, plugin_id: str = "") -> dict[str, Any]:
        return _decode(await self._interface.call_reload_plugins(plugin_id))

    async def install(
        self, package_id: str, source: str = ""
    ) -> dict[str, Any]:
        return _decode(await self._interface.call_install(package_id, source))

    async def uninstall(
        self, package_id: str, source: str = ""
    ) -> dict[str, Any]:
        return _decode(await self._interface.call_uninstall(package_id, source))

    async def install_plugin(self, plugin_id: str) -> dict[str, Any]:
        return _decode(await self._interface.call_install_plugin(plugin_id))

    async def install_plugin_from_url(
        self,
        url: str,
        sha256: str = "",
        confirmed: bool = False,
        name: str = "",
    ) -> dict[str, Any]:
        return _decode(
            await self._interface.call_install_plugin_from_url(
                url, sha256, confirmed, name
            )
        )

    async def uninstall_plugin(self, plugin_id: str) -> dict[str, Any]:
        return _decode(
            await self._interface.call_uninstall_plugin(plugin_id)
        )

    async def get_operation(self, operation_id: str) -> dict[str, Any]:
        return _decode(await self._interface.call_get_operation(operation_id))

    async def wait_operation(
        self,
        operation_id: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Return the finished operation's ``{"data", "error"}`` envelope."""

        current = await self.get_operation(operation_id)
        if current.get("state") == "finished":
            return current["result"]
        if current.get("state") == "unknown":
            raise KeyError(f"Unknown operation: {operation_id}")

        loop = asyncio.get_running_loop()
        result: asyncio.Future[dict[str, Any]] = loop.create_future()

        def on_finished(finished_id: str, result_json: str) -> None:
            if finished_id == operation_id and not result.done():
                result.set_result(_decode(result_json))

        self._interface.on_operation_finished(on_finished)
        try:
            current = await self.get_operation(operation_id)
            if current.get("state") == "finished":
                return current["result"]
            if timeout is None:
                return await result
            return await asyncio.wait_for(result, timeout)
        finally:
            self._interface.off_operation_finished(on_finished)

    def on_warning(
        self, handler: Callable[[str, str, str], None]
    ) -> None:
        self._interface.on_warning(handler)

    def off_warning(
        self, handler: Callable[[str, str, str], None]
    ) -> None:
        self._interface.off_warning(handler)

    def on_operation_finished(
        self, handler: Callable[[str, str], None]
    ) -> None:
        self._interface.on_operation_finished(handler)

    def off_operation_finished(
        self, handler: Callable[[str, str], None]
    ) -> None:
        self._interface.off_operation_finished(handler)


def _decode(payload: str) -> dict[str, Any]:
    value = json.loads(payload)
    if not isinstance(value, dict):
        raise TypeError("D-Bus method returned a non-object JSON payload")
    return value
