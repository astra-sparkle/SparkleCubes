"""Data models for backend (provider plugin) management."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

PluginKind = Literal["official", "third_party"]

# Entry point group that third-party backend wheels use to declare themselves.
BACKEND_ENTRYPOINT_GROUP = "sparkle_cubes.backends"

_VALID_KINDS = ("official", "third_party")


class PluginError(RuntimeError):
    """Base error for backend plugin management."""


class BackendNotFoundError(PluginError):
    """Raised when a requested plugin id is not in the catalog or store."""


class BackendIncompatibleError(PluginError):
    """Raised when a backend requires a newer Core version."""


class BackendInstallError(PluginError):
    """Raised when a backend cannot be downloaded, verified or installed."""


@dataclass(frozen=True)
class BackendSpec:
    """An official backend curated by Core.

    Official specs are the only way to install a reserved backend id; their
    artifacts must come from the project-controlled repository and are always
    checksum-pinned.
    """

    id: str
    name: str
    description: str
    repository: str
    version: str
    entrypoint: str
    sha256: str = ""
    asset: str = ""
    min_core_version: str = ""
    url: str = ""
    kind: PluginKind = "official"

    @property
    def is_published(self) -> bool:
        return bool(self.sha256.strip())

    def download_url(self) -> str:
        if self.url:
            return self.url
        asset = self.asset or f"{self.id}-{self.version}.whl"
        return (
            f"https://github.com/{self.repository}/releases/download/"
            f"v{self.version}/{asset}"
        )


@dataclass(frozen=True)
class BackendRecord:
    """An installed backend plugin on disk."""

    id: str
    name: str
    version: str
    entrypoint: str
    repository: str
    path: str
    installed_at: str
    kind: PluginKind = "third_party"
    role: str = "backend"
    features: tuple[str, ...] = ()


@dataclass(frozen=True)
class BackendStatus:
    """Catalog or installed plugin state, for frontends."""

    id: str
    name: str
    description: str
    repository: str
    version: str
    kind: PluginKind
    installed_version: str | None
    compatible: bool
    installable: bool
    reason: str | None = None
    role: str = "backend"
    features: tuple[str, ...] = ()


def normalize_kind(value: str | None) -> PluginKind | None:
    """Return a valid plugin kind, or ``None`` when it is not declared."""

    if value is None:
        return None
    normalized = value.strip().casefold()
    return normalized if normalized in _VALID_KINDS else None  # type: ignore[return-value]


def slug_id(value: str) -> str:
    """Turn a plugin/distribution name into a safe store directory name."""

    slug = re.sub(r"[^a-z0-9_-]+", "-", value.strip().casefold()).strip("-")
    return slug


def _version_key(value: str) -> list[tuple[int, object]]:
    key: list[tuple[int, object]] = []
    for chunk in re.split(r"[.\-+~]", value.strip().casefold()):
        for token in re.findall(r"\d+|[a-z]+", chunk):
            if token.isdigit():
                key.append((0, int(token)))
            else:
                key.append((1, token))
    return key


def version_at_least(current: str, minimum: str) -> bool:
    """Return whether ``current`` is at least ``minimum``.

    A pragmatic comparison for numeric/alphabetic versions; an empty minimum
    always passes.
    """

    if not minimum.strip():
        return True
    return _version_key(current) >= _version_key(minimum)
