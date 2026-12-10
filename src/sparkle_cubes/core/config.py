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
    """Provider priority list loaded from the configuration file.

    An empty ``providers`` tuple means "use the registry's registration order".
    """

    providers: tuple[str, ...] = ()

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

        providers = data.get("providers")
        if providers is None:
            return cls()
        if not isinstance(providers, list) or not all(
            isinstance(name, str) and name.strip() for name in providers
        ):
            raise ConfigError(
                f"Config {config_path} must define 'providers' as a list of "
                "non-empty provider names"
            )
        ordered: list[str] = []
        for name in providers:
            name = name.strip()
            if name not in ordered:
                ordered.append(name)
        return cls(tuple(ordered))
