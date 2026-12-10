import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import asdict
import json

from sparkle_cubes.core.backend import CoreBackend
from sparkle_cubes.core.registry import ProviderRegistry


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sparkle-cubes-cli",
        description="Inspect package providers and package state.",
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
    commands.add_parser("reload", help="Reload and detect package providers")
    return parser


async def _execute(command: str, registry: ProviderRegistry) -> dict[str, object]:
    backend = CoreBackend(registry)

    if command == "providers":
        result = await backend.providers()
        return {
            "providers": list(result.data),
            "error": result.error,
        }

    if command == "list":
        result = await backend.list_installed()
        return {
            "packages": [asdict(package) for package in result.data],
            "error": result.error,
        }

    if command == "updates":
        result = await backend.check_updates()
        return {
            "updates": [asdict(update) for update in result.data],
            "error": result.error,
        }

    if command == "reload":
        result = await backend.reload()
        return {"providers": list(result.data), "error": result.error}

    return {}


def main(
    argv: Sequence[str] | None = None,
    *,
    registry: ProviderRegistry | None = None,
) -> int:
    args = _parser().parse_args(argv)
    active_registry = registry or ProviderRegistry()
    if args.command in ("install", "uninstall", "remove"):
        backend = CoreBackend(active_registry)

        async def execute_action() -> dict[str, object]:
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
                warning = active_registry.warn(
                    "cli", args.command, f"{type(exc).__name__}: {exc}"
                )
                return {
                    "action": args.command,
                    "package_id": args.package_id,
                    "output": [],
                    "error": warning.message,
                }

        result = asyncio.run(execute_action())
    else:
        result = asyncio.run(_execute(args.command, active_registry))
    print(json.dumps(result, ensure_ascii=False))
    return 1 if isinstance(result, dict) and result.get("error") is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())
