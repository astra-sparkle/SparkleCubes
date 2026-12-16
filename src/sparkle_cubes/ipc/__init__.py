"""Frontend IPC adapters."""

from sparkle_cubes.ipc.dbus_service import (
    API_VERSION,
    INTERFACE_NAME,
    OBJECT_PATH,
    SERVICE_NAME,
    SparkleCubesDBusInterface,
    ServiceLogic,
    serve,
)

__all__ = [
    "API_VERSION",
    "INTERFACE_NAME",
    "OBJECT_PATH",
    "SERVICE_NAME",
    "ServiceLogic",
    "SparkleCubesDBusInterface",
    "serve",
]
