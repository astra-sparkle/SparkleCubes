"""User-session D-Bus service exposing the frontend application API.

The service only talks to the session bus and runs with the calling user's
privileges.  It never exposes elevation or credential-handling operations to
frontends: Core providers own any permission request triggered by a
user-initiated package operation.
"""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields, is_dataclass
import json
import os
import signal
import sys
import uuid
from typing import Any

from dbus_fast import BusType, DBusError, ErrorType, NameFlag, RequestNameReply
from dbus_fast.aio import MessageBus
from dbus_fast.constants import PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

from sparkle_cubes import __version__
from sparkle_cubes.application.service import PackageService
from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.config import BackendConfig, ConfigError
from sparkle_cubes.core.models import BackendResult, CoreWarning
from sparkle_cubes.core.plugins import BackendCatalog, PluginController
from sparkle_cubes.core.registry import ProviderRegistry

SERVICE_NAME = "org.sparklecubes.Service"
OBJECT_PATH = "/org/sparklecubes/Service"
INTERFACE_NAME = "org.sparklecubes.Service"
API_VERSION = 1

# Finished operation results are kept for later GetOperation calls.
COMPLETED_OPERATION_HISTORY = 128
MAX_TEXT_LENGTH = 1024
MAX_URL_LENGTH = 4096


def _to_jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _to_jsonable(getattr(value, item.name)) for item in fields(value)
        }
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    return value


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _result_json(result: BackendResult[Any]) -> str:
    return _dumps({"data": _to_jsonable(result.data), "error": result.error})


def _validate_text(
    value: str,
    field_name: str,
    *,
    required: bool = False,
    max_length: int = MAX_TEXT_LENGTH,
) -> str:
    if not isinstance(value, str):
        raise DBusError(ErrorType.INVALID_ARGS, f"{field_name} must be a string")
    if len(value) > max_length:
        raise DBusError(
            ErrorType.INVALID_ARGS,
            f"{field_name} exceeds {max_length} characters",
        )
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise DBusError(
            ErrorType.INVALID_ARGS,
            f"{field_name} must not contain control characters",
        )
    if required and not value.strip():
        raise DBusError(ErrorType.INVALID_ARGS, f"{field_name} must not be empty")
    return value


def _optional_text(
    value: str,
    field_name: str,
    *,
    max_length: int = MAX_TEXT_LENGTH,
) -> str | None:
    value = _validate_text(value, field_name, max_length=max_length)
    return None if value == "" else value


@dataclass
class _Operation:
    id: str
    action: str
    state: str = "queued"
    result_json: str | None = None


class ServiceLogic:
    """Transport-neutral implementation of the D-Bus methods.

    Keeping this logic independent from the D-Bus object makes argument
    validation, JSON envelopes and operation tracking directly testable.
    """

    def __init__(
        self,
        service: PackageService,
        *,
        on_warning: Callable[[CoreWarning], object] | None = None,
        on_operation_finished: Callable[[str, str], object] | None = None,
        completed_history: int = COMPLETED_OPERATION_HISTORY,
    ) -> None:
        self.service = service
        self._on_warning = on_warning
        self._on_operation_finished = on_operation_finished
        self._completed_history = completed_history
        self._operations: dict[str, _Operation] = {}
        self._tasks: set[asyncio.Task[object]] = set()
        self._operation_lock = asyncio.Lock()
        self._closed = False
        self._unsubscribe_warnings: Callable[[], None] | None = (
            service.subscribe_warnings(self._handle_warning)
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._unsubscribe_warnings is not None:
            self._unsubscribe_warnings()
            self._unsubscribe_warnings = None
        for task in tuple(self._tasks):
            task.cancel()

    async def aclose(self) -> None:
        self.close()
        tasks = tuple(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _handle_warning(self, warning: CoreWarning) -> None:
        if self._on_warning is None:
            return
        try:
            self._on_warning(warning)
        except Exception:
            pass

    async def _query(
        self, operation: str, awaitable: Awaitable[BackendResult[Any]]
    ) -> str:
        try:
            result = await awaitable
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            backend = getattr(self.service, "backend", None)
            registry = getattr(backend, "registry", None)
            if registry is not None:
                registry.warn("dbus", operation, message)
            return _dumps({"data": None, "error": message})
        return _result_json(result)

    async def refresh_packages(self) -> str:
        return await self._query("RefreshPackages", self.service.refresh_packages())

    async def refresh_updates(self) -> str:
        return await self._query("RefreshUpdates", self.service.refresh_updates())

    async def search_packages(self, query: str, source: str = "") -> str:
        _validate_text(query, "query", max_length=MAX_TEXT_LENGTH)
        selected_source = _optional_text(source, "source")
        return await self._query(
            "SearchPackages", self.service.search_packages(query, selected_source)
        )

    async def resolve_package(self, package_id: str, source: str = "") -> str:
        _validate_text(package_id, "package_id", required=True)
        selected_source = _optional_text(source, "source")
        return await self._query(
            "ResolvePackage",
            self.service.resolve_package(package_id, selected_source),
        )

    async def reload_providers(self) -> str:
        return await self._query("ReloadProviders", self.service.reload_providers())

    async def list_sources(self) -> str:
        return await self._query("ListSources", self.service.list_sources())

    async def list_plugins(self) -> str:
        return await self._query("ListPlugins", self.service.list_plugins())

    async def load_plugins(self) -> str:
        return await self._query("LoadPlugins", self.service.load_plugins())

    async def reload_plugins(self, plugin_id: str = "") -> str:
        selected_id = _optional_text(plugin_id, "plugin_id")
        return await self._query(
            "ReloadPlugins", self.service.reload_plugins(selected_id)
        )

    def start_install(self, package_id: str, source: str = "") -> str:
        _validate_text(package_id, "package_id", required=True)
        selected_source = _optional_text(source, "source")
        return self._start_operation(
            "install",
            lambda: self.service.install(package_id, selected_source),
        )

    def start_uninstall(self, package_id: str, source: str = "") -> str:
        _validate_text(package_id, "package_id", required=True)
        selected_source = _optional_text(source, "source")
        return self._start_operation(
            "uninstall",
            lambda: self.service.uninstall(package_id, selected_source),
        )

    def start_install_plugin(self, plugin_id: str) -> str:
        _validate_text(plugin_id, "plugin_id", required=True)
        return self._start_operation(
            "install_plugin", lambda: self.service.install_plugin(plugin_id)
        )

    def start_install_plugin_from_url(
        self,
        url: str,
        sha256: str = "",
        confirmed: bool = False,
        name: str = "",
    ) -> str:
        _validate_text(url, "url", required=True, max_length=MAX_URL_LENGTH)
        expected_sha256 = _optional_text(sha256, "sha256")
        plugin_name = _optional_text(name, "name")
        if not isinstance(confirmed, bool):
            raise DBusError(ErrorType.INVALID_ARGS, "confirmed must be a boolean")
        return self._start_operation(
            "install_plugin_from_url",
            lambda: self.service.install_plugin_from_url(
                url,
                sha256=expected_sha256,
                confirmed=confirmed,
                name=plugin_name,
            ),
        )

    def start_uninstall_plugin(self, plugin_id: str) -> str:
        _validate_text(plugin_id, "plugin_id", required=True)
        return self._start_operation(
            "uninstall_plugin", lambda: self.service.uninstall_plugin(plugin_id)
        )

    def get_operation(self, operation_id: str) -> str:
        _validate_text(operation_id, "operation_id", required=True, max_length=128)
        operation = self._operations.get(operation_id)
        if operation is None:
            return _dumps(
                {
                    "operation_id": operation_id,
                    "action": None,
                    "state": "unknown",
                    "result": None,
                }
            )
        result = (
            json.loads(operation.result_json)
            if operation.result_json is not None
            else None
        )
        return _dumps(
            {
                "operation_id": operation.id,
                "action": operation.action,
                "state": operation.state,
                "result": result,
            }
        )

    def _start_operation(
        self,
        action: str,
        factory: Callable[[], Awaitable[BackendResult[Any]]],
    ) -> str:
        if self._closed:
            raise DBusError(ErrorType.FAILED, "The service is shutting down")
        operation = _Operation(id=uuid.uuid4().hex, action=action)
        self._operations[operation.id] = operation
        self._prune_operations()
        task = asyncio.create_task(self._run_operation(operation, factory))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return _dumps(
            {"operation_id": operation.id, "action": action, "error": None}
        )

    async def _run_operation(
        self,
        operation: _Operation,
        factory: Callable[[], Awaitable[BackendResult[Any]]],
    ) -> None:
        try:
            async with self._operation_lock:
                operation.state = "running"
                try:
                    result = await factory()
                    payload = {
                        "data": _to_jsonable(result.data),
                        "error": result.error,
                    }
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}"
                    backend = getattr(self.service, "backend", None)
                    registry = getattr(backend, "registry", None)
                    if registry is not None:
                        registry.warn("dbus", operation.action, message)
                    payload = {"data": None, "error": message}
        except asyncio.CancelledError:
            payload = {"data": None, "error": "Operation cancelled"}
            operation.state = "finished"
            operation.result_json = _dumps(payload)
            self._notify_finished(operation)
            raise
        operation.state = "finished"
        operation.result_json = _dumps(payload)
        self._notify_finished(operation)

    def _notify_finished(self, operation: _Operation) -> None:
        if self._on_operation_finished is None or operation.result_json is None:
            return
        try:
            self._on_operation_finished(operation.id, operation.result_json)
        except Exception:
            pass

    def _prune_operations(self) -> None:
        finished = [
            operation_id
            for operation_id, operation in self._operations.items()
            if operation.state == "finished"
        ]
        excess = len(finished) - self._completed_history
        for operation_id in finished[: max(excess, 0)]:
            self._operations.pop(operation_id, None)


class SparkleCubesDBusInterface(ServiceInterface):
    """D-Bus object exported at ``OBJECT_PATH`` on the session bus."""

    def __init__(self, service: PackageService) -> None:
        super().__init__(INTERFACE_NAME)
        self._logic = ServiceLogic(
            service,
            on_warning=self._emit_warning,
            on_operation_finished=self._emit_operation_finished,
        )

    def close(self) -> None:
        self._logic.close()

    async def aclose(self) -> None:
        await self._logic.aclose()

    def _emit_warning(self, warning: CoreWarning) -> None:
        self.Warning(warning.source, warning.operation, warning.message)

    def _emit_operation_finished(self, operation_id: str, result_json: str) -> None:
        self.OperationFinished(operation_id, result_json)

    @dbus_property(access=PropertyAccess.READ)
    def ApiVersion(self) -> "u":
        return API_VERSION

    @dbus_property(access=PropertyAccess.READ)
    def ServiceVersion(self) -> "s":
        return __version__

    @method()
    async def RefreshPackages(self) -> "s":
        return await self._logic.refresh_packages()

    @method()
    async def RefreshUpdates(self) -> "s":
        return await self._logic.refresh_updates()

    @method()
    async def SearchPackages(self, query: "s", source: "s" = "") -> "s":
        return await self._logic.search_packages(query, source)

    @method()
    async def ResolvePackage(self, package_id: "s", source: "s" = "") -> "s":
        return await self._logic.resolve_package(package_id, source)

    @method()
    async def ReloadProviders(self) -> "s":
        return await self._logic.reload_providers()

    @method()
    async def ListSources(self) -> "s":
        return await self._logic.list_sources()

    @method()
    async def ListPlugins(self) -> "s":
        return await self._logic.list_plugins()

    @method()
    async def LoadPlugins(self) -> "s":
        return await self._logic.load_plugins()

    @method()
    async def ReloadPlugins(self, plugin_id: "s" = "") -> "s":
        return await self._logic.reload_plugins(plugin_id)

    @method()
    def Install(self, package_id: "s", source: "s" = "") -> "s":
        return self._logic.start_install(package_id, source)

    @method()
    def Uninstall(self, package_id: "s", source: "s" = "") -> "s":
        return self._logic.start_uninstall(package_id, source)

    @method()
    def InstallPlugin(self, plugin_id: "s") -> "s":
        return self._logic.start_install_plugin(plugin_id)

    @method()
    def InstallPluginFromUrl(
        self,
        url: "s",
        sha256: "s" = "",
        confirmed: "b" = False,
        name: "s" = "",
    ) -> "s":
        return self._logic.start_install_plugin_from_url(
            url, sha256, confirmed, name
        )

    @method()
    def UninstallPlugin(self, plugin_id: "s") -> "s":
        return self._logic.start_uninstall_plugin(plugin_id)

    @method()
    def GetOperation(self, operation_id: "s") -> "s":
        return self._logic.get_operation(operation_id)

    @signal()
    def Warning(self, source: "s", operation: "s", message: "s") -> "sss":
        return source, operation, message

    @signal()
    def OperationFinished(self, operation_id: "s", result_json: "s") -> "ss":
        return operation_id, result_json


def create_package_service(
    config_path: str | os.PathLike[str] | None = None,
) -> PackageService:
    """Build the same configured application service used by the CLI."""

    registry = ProviderRegistry()
    config = BackendConfig.load(config_path)
    controller = PluginController(
        registry=registry,
        catalog=BackendCatalog.from_config(config),
        system_store=config.system_plugin_dir,
        user_store=config.user_plugin_dir or config.backend_store,
    )
    return PackageService(
        CoreBackend(registry, config=config, plugin_controller=controller)
    )


async def serve(
    service: PackageService,
    *,
    bus_address: str | None = None,
) -> None:
    """Export the interface on the user session bus until disconnected."""

    bus = await MessageBus(
        bus_address=bus_address, bus_type=BusType.SESSION
    ).connect()
    interface = SparkleCubesDBusInterface(service)
    bus.export(OBJECT_PATH, interface)
    reply = await bus.request_name(SERVICE_NAME, flags=NameFlag.DO_NOT_QUEUE)
    if reply not in (RequestNameReply.PRIMARY_OWNER, RequestNameReply.ALREADY_OWNER):
        interface.close()
        bus.disconnect()
        raise RuntimeError(f"Could not own session bus name {SERVICE_NAME}")
    try:
        await bus.wait_for_disconnect()
    finally:
        await interface.aclose()
        if bus.connected:
            bus.disconnect()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sparkle-cubes-service",
        description="Run the SparkleCubes user-session D-Bus service.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Provider config file (default: $XDG_CONFIG_HOME/sparkle-cubes/config.toml)",
    )
    return parser


async def _run_command(args: argparse.Namespace) -> int:
    try:
        service = create_package_service(args.config)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    service_task = asyncio.create_task(serve(service))
    stop_task = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait(
            {service_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if service_task in done:
            service_task.result()
        else:
            service_task.cancel()
    finally:
        stop_task.cancel()
        await asyncio.gather(service_task, stop_task, return_exceptions=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print(
            "sparkle-cubes-service must run as the desktop user, not root",
            file=sys.stderr,
        )
        return 1
    try:
        return asyncio.run(_run_command(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
