"""Hardcoded backend catalog plus optional distribution-supplied additions.

Core owns the list of installable backends so the frontend can never ask the
installer to fetch an arbitrary URL. Distributions may extend the list with a
TOML file (``backend_catalog`` in the config or ``SPARKLE_CUBES_BACKEND_CATALOG``)
using the same schema; entries there replace built-in entries with the same id.
"""

from __future__ import annotations

from pathlib import Path
import os

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib

from sparkle_cubes.core.plugins.models import (
    BackendNotFoundError,
    BackendSpec,
    PluginError,
)

CATALOG_ENV_VAR = "SPARKLE_CUBES_BACKEND_CATALOG"

# Backends curated by Core. The artifacts live in a companion repository and
# are published per Core release; entries without a sha256 are intentionally
# not installable until release engineering pins the digest.
BUILTIN_BACKENDS: tuple[BackendSpec, ...] = (
    BackendSpec(
        id="arch",
        name="Arch Linux",
        description="Native pacman/ALPM packages, optionally accelerated by rust_alpm.",
        repository="astra-sparkle/sparkle-cubes-backends",
        version="0.1.0",
        entrypoint="sparkle_backends.arch:ArchProvider",
        min_core_version="0.1.0",
    ),
    BackendSpec(
        id="aur",
        name="Arch User Repository",
        description="AUR packages via the AUR RPC v5 interface.",
        repository="astra-sparkle/sparkle-cubes-backends",
        version="0.1.0",
        entrypoint="sparkle_backends.aur:AurProvider",
        min_core_version="0.1.0",
    ),
    BackendSpec(
        id="flatpak",
        name="Flatpak",
        description="Flatpak applications using the flatpak subprocess interface.",
        repository="astra-sparkle/sparkle-cubes-backends",
        version="0.1.0",
        entrypoint="sparkle_backends.flatpak:FlatpakProvider",
        min_core_version="0.1.0",
    ),
    BackendSpec(
        id="plasmoid",
        name="KDE Plasmoids",
        description="KDE Store plasmoids managed through kpackagetool6.",
        repository="astra-sparkle/sparkle-cubes-backends",
        version="0.1.0",
        entrypoint="sparkle_backends.plasmoid:PlasmoidProvider",
        min_core_version="0.1.0",
    ),
)

_REQUIRED = ("id", "repository", "version", "entrypoint")


class BackendCatalog:
    """Ordered collection of known backend specs keyed by id."""

    def __init__(self, specs: tuple[BackendSpec, ...] = ()) -> None:
        self._specs = list(specs)

    @classmethod
    def builtin(cls) -> "BackendCatalog":
        return cls(BUILTIN_BACKENDS)

    @classmethod
    def from_config(cls, config: object) -> "BackendCatalog":
        """Build a catalog from built-ins plus an optional external file."""

        specs = list(BUILTIN_BACKENDS)
        path = getattr(config, "backend_catalog", None)
        override = os.environ.get(CATALOG_ENV_VAR)
        if override:
            path = override
        if path:
            specs = _merge(specs, _load_file(Path(path).expanduser()))
        return cls(tuple(specs))

    @property
    def specs(self) -> tuple[BackendSpec, ...]:
        return tuple(self._specs)

    def get(self, backend_id: str) -> BackendSpec | None:
        for spec in self._specs:
            if spec.id == backend_id:
                return spec
        return None

    def require(self, backend_id: str) -> BackendSpec:
        spec = self.get(backend_id)
        if spec is None:
            raise BackendNotFoundError(f"Unknown backend: {backend_id}")
        return spec


def _merge(base: list[BackendSpec], extra: list[BackendSpec]) -> list[BackendSpec]:
    merged = list(base)
    for spec in extra:
        for index, existing in enumerate(merged):
            if existing.id == spec.id:
                merged[index] = spec
                break
        else:
            merged.append(spec)
    return merged


def _load_file(path: Path) -> list[BackendSpec]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PluginError(f"Could not read backend catalog {path}: {exc}") from exc

    entries = data.get("backends", [])
    if not isinstance(entries, list):
        raise PluginError(f"Catalog {path} must define 'backends' as a list of tables")

    specs: list[BackendSpec] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise PluginError(f"Catalog {path} has a non-table backends entry")
        missing = [field for field in _REQUIRED if not entry.get(field)]
        if missing:
            raise PluginError(
                f"Catalog {path} entry is missing required fields: {', '.join(missing)}"
            )
        specs.append(
            BackendSpec(
                id=str(entry["id"]).strip(),
                name=str(entry.get("name") or entry["id"]).strip(),
                description=str(entry.get("description", "")).strip(),
                repository=str(entry["repository"]).strip(),
                version=str(entry["version"]).strip(),
                entrypoint=str(entry["entrypoint"]).strip(),
                sha256=str(entry.get("sha256", "")).strip(),
                asset=str(entry.get("asset", "")).strip(),
                min_core_version=str(entry.get("min_core_version", "")).strip(),
                url=str(entry.get("url", "")).strip(),
            )
        )
    return specs
