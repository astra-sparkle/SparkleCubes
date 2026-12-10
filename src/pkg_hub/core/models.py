from dataclasses import dataclass
from typing import Literal


PackageSource = Literal["arch", "aur", "flatpak", "plasmoid"]


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    version: str
    source: PackageSource
    description: str = ""


@dataclass(frozen=True)
class UpdateItem:
    package_id: str
    name: str
    old_version: str
    new_version: str
    source: PackageSource
    download_size: int | None = None
