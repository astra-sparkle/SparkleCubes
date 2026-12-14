import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import asdict
import json

from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.config import BackendConfig, ConfigError, default_config_path
from sparkle_cubes.core.plugins.catalog import BackendCatalog
from sparkle_cubes.core.plugins.manager import PluginController
from sparkle_cubes.core.registry import ProviderRegistry


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sparkle-cubes-cli",
        description="Inspect package providers and manage backend plugins.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help=f"Provider config file (default: {default_config_path()})",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("providers", help="List providers available on this system")
    commands.add_parser("list", help="List installed packages")
    commands.add_parser("updates", help="Check for available package updates")
    install = commands.add_parser("install", help="Install a package")
    install.add_argument("package_id")
    install.add_argument("--source")
    uninstall = commands.add_parser("uninstall", help="Uninstall a package")
    uninstall.add_argument("package_id")
    uninstall.add_argument("--source")
    remove = commands.add_parser("remove", help="Alias for uninstall")
    remove.add_argument("package_id")
    remove.add_argument("--source")
    resolve = commands.add_parser(
        "resolve", help="Resolve a package to an install source"
    )
    resolve.add_argument("package_id")
    resolve.add_argument("--source")
    commands.add_parser("reload", help="Reload and detect package providers")

    commands.add_parser("plugins", help="List official and installed plugins")
    official = commands.add_parser(
        "plugin-install-official", help="Install an official backend by id"
    )
    official.add_argument("plugin_id")
    from_url = commands.add_parser(
        "plugin-install-url", help="Install a third-party plugin from a URL"
    )
    from_url.add_argument("url")
    from_url.add_argument("--sha256", help="Expected SHA-256 of the artifact")
    from_url.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm installing an artifact without a checksum",
    )
    from_url.add_argument("--name", help="Display name for the plugin")
    plugin_uninstall = commands.add_parser(
        "plugin-uninstall", help="Uninstall a plugin"
    )
    plugin_uninstall.add_argument("plugin_id")
    plugin_reload = commands.add_parser(
        "plugin-reload", help="Hot-reload one plugin or all installed plugins"
    )
    plugin_reload.add_argument("plugin_id", nargs="?")
    return parser


async def _execute(
    args: argparse.Namespace,
    registry: ProviderRegistry,
    config: BackendConfig,
    controller: PluginController,
    *,
    load_plugins: bool,
) -> dict[str, object]:
    if load_plugins:
        try:
            await controller.load_installed()
        except Exception as exc:
            registry.warn("cli", "load_plugins", f"{type(exc).__name__}: {exc}")

    backend = CoreBackend(registry, config=config, plugin_controller=controller)

    if args.command == "plugins":
        result = await backend.plugins()
        return {
            "plugins": [asdict(status) for status in result.data],
            "error": result.error,
        }

    if args.command == "plugin-install-official":
        result = await backend.install_plugin(args.plugin_id)
        return {
            "action": args.command,
            "plugin_id": args.plugin_id,
            "plugin": asdict(result.data) if result.data is not None else None,
            "error": result.error,
        }

    if args.command == "plugin-install-url":
        result = await backend.install_plugin_from_url(
            args.url,
            sha256=args.sha256,
            confirmed=args.confirm,
            name=args.name,
        )
        return {
            "action": args.command,
            "url": args.url,
            "plugin": asdict(result.data) if result.data is not None else None,
            "error": result.error,
        }

    if args.command == "plugin-uninstall":
        result = await backend.uninstall_plugin(args.plugin_id)
        return {
            "action": args.command,
            "plugin_id": args.plugin_id,
            "removed": result.data,
            "error": result.error,
        }

    if args.command == "plugin-reload":
        result = await backend.reload_plugins(args.plugin_id)
        return {
            "action": args.command,
            "plugins": list(result.data),
            "error": result.error,
        }

    if args.command in ("install", "uninstall", "remove"):
        try:
            if args.command == "install":
                result = await backend.install(args.package_id, args.source)
            else:
                result = await backend.uninstall(args.package_id, args.source)
            return {
                "action": args.command,
                "package_id": args.package_id,
                "output": result.data,
                "error": result.error,
            }
        except Exception as exc:
            warning = registry.warn(
                "cli", args.command, f"{type(exc).__name__}: {exc}"
            )
            return {
                "action": args.command,
                "package_id": args.package_id,
                "output": [],
                "error": warning.message,
            }

    if args.command == "resolve":
        result = await backend.resolve_package(args.package_id, args.source)
        return {
            "package": asdict(result.data) if result.data is not None else None,
            "error": result.error,
        }

    if args.command == "providers":
        result = await backend.providers()
        return {"providers": list(result.data), "error": result.error}

    if args.command == "list":
        result = await backend.list_installed()
        return {
            "packages": [asdict(package) for package in result.data],
            "error": result.error,
        }

    if args.command == "updates":
        result = await backend.check_updates()
        return {
            "updates": [asdict(update) for update in result.data],
            "error": result.error,
        }

    if args.command == "reload":
        result = await backend.reload()
        return {"providers": list(result.data), "error": result.error}

    return {}


def main(
    argv: Sequence[str] | None = None,
    *,
    registry: ProviderRegistry | None = None,
    plugin_controller: PluginController | None = None,
) -> int:
    args = _parser().parse_args(argv)
    active_registry = registry or ProviderRegistry()
    try:
        config = BackendConfig.load(args.config)
    except ConfigError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1

    try:
        controller = plugin_controller or PluginController(
            registry=active_registry,
            catalog=BackendCatalog.from_config(config),
            system_store=config.system_plugin_dir,
            user_store=config.user_plugin_dir or config.backend_store,
        )
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1

    try:
        result = asyncio.run(
            _execute(
                args,
                active_registry,
                config,
                controller,
                load_plugins=registry is None,
            )
        )
    except Exception as exc:
        warning = active_registry.warn(
            "cli", args.command, f"{type(exc).__name__}: {exc}"
        )
        result = {"error": warning.message}

    print(json.dumps(result, ensure_ascii=False))
    return 1 if isinstance(result, dict) and result.get("error") is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())
