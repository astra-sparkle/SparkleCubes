"""Backend configuration loading."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib

CONFIG_ENV_VAR = "SPARKLE_CUBES_CONFIG"
CONFIG_FILENAME = "config.toml"
CONFIG_DIRNAME = "sparkle-cubes"
DEFAULT_SEARCH_RESULT_LIMIT = 100


class ConfigError(ValueError):
    """Raised when the backend configuration file cannot be used."""


def default_config_path() -> Path:
    """Return the configuration path, honoring environment overrides."""

    override = os.environ.get(CONFIG_ENV_VAR)
    if override:
        return Path(override).expanduser()
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return base / CONFIG_DIRNAME / CONFIG_FILENAME


@dataclass(frozen=True)
class BackendConfig:
    """Provider priority list and backend plugin locations.

    An empty ``providers`` tuple means "use the registry's registration order".
    ``system_plugin_dir`` holds official backends; ``user_plugin_dir`` holds
    third-party plugins. ``backend_store`` is a legacy alias for the user
    directory. ``backend_catalog`` points at an extra TOML catalog merged over
    the built-in official backend sources.
    """

    providers: tuple[str, ...] = ()
    backend_store: str | None = None
    backend_catalog: str | None = None
    system_plugin_dir: str | None = None
    user_plugin_dir: str | None = None
    search_result_limit: int = DEFAULT_SEARCH_RESULT_LIMIT

    def __post_init__(self) -> None:
        if type(self.search_result_limit) is not int or self.search_result_limit < 1:
            raise ConfigError("search_result_limit must be a positive integer")

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None) -> "BackendConfig":
        explicit = path is not None or bool(os.environ.get(CONFIG_ENV_VAR))
        config_path = (
            Path(path).expanduser() if path is not None else default_config_path()
        )
        if not config_path.exists():
            if explicit:
                raise ConfigError(f"Config file not found: {config_path}")
            return cls()
        try:
            data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Could not read config {config_path}: {exc}") from exc

        ordered: list[str] = []
        providers = data.get("providers")
        if providers is not None:
            if not isinstance(providers, list) or not all(
                isinstance(name, str) and name.strip() for name in providers
            ):
                raise ConfigError(
                    f"Config {config_path} must define 'providers' as a list of "
                    "non-empty provider names"
                )
            for name in providers:
                name = name.strip()
                if name not in ordered:
                    ordered.append(name)

        values: dict[str, str | None] = {}
        for field in (
            "backend_store",
            "backend_catalog",
            "system_plugin_dir",
            "user_plugin_dir",
        ):
            value = data.get(field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ConfigError(
                    f"Config {config_path} must define '{field}' as a non-empty path"
                )
            values[field] = value.strip() if isinstance(value, str) else None
        search_result_limit = data.get(
            "search_result_limit", DEFAULT_SEARCH_RESULT_LIMIT
        )
        if type(search_result_limit) is not int or search_result_limit < 1:
            raise ConfigError(
                f"Config {config_path} must define 'search_result_limit' "
                "as a positive integer"
            )
        return cls(
            tuple(ordered),
            backend_store=values["backend_store"],
            backend_catalog=values["backend_catalog"],
            system_plugin_dir=values["system_plugin_dir"],
            user_plugin_dir=values["user_plugin_dir"],
            search_result_limit=search_result_limit,
        )
