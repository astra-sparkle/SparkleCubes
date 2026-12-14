from dataclasses import dataclass
from typing import Generic, TypeVar


# Provider-defined source label, e.g. "arch", "aur", "flatpak", "plasmoid",
# or a third-party backend such as "npm". Plugins are not limited to this list.
PackageSource = str
T = TypeVar("T")


@dataclass(frozen=True)
class BackendResult(Generic[T]):
    data: T
    error: str | None = None


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    version: str
    source: PackageSource
    description: str = ""
    install_size: int | None = None
    download_size: int | None = None
    author: str | None = None
    last_update: str | None = None
    source_warning: str | None = None


@dataclass(frozen=True)
class UpdateItem:
    package_id: str
    name: str
    old_version: str
    new_version: str
    source: PackageSource
    download_size: int | None = None


@dataclass(frozen=True)
class CoreWarning:
    source: str
    message: str
    operation: str
