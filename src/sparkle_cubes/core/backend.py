import asyncio
from collections.abc import Iterable, Sequence
import inspect
from sparkle_cubes.core.models import BackendResult, CoreWarning, Package, UpdateItem
from sparkle_cubes.core.registry import ProviderRegistry


class CoreBackend:
    """Provider-neutral backend used by CLI and frontend integrations."""

    def __init__(
        self,
        registry: ProviderRegistry,
        *,
        operation_timeout: float = 30.0,
    ) -> None:
        self.registry = registry
        self.operation_timeout = operation_timeout

    async def providers(self) -> BackendResult[tuple[str, ...]]:
        errors: list[CoreWarning] = []
        available = await self.registry.available(_error_sink=errors)
        return BackendResult(
            data=tuple(type(provider).__name__ for provider in available),
            error=errors[0].message if errors else None,
        )

    async def list_installed(self) -> BackendResult[list[Package]]:
        errors: list[CoreWarning] = []
        providers = await self.registry.available(_error_sink=errors)
        result: list[Package] = []
        for provider in providers:
            try:
                packages = await self.registry.call(
                    provider,
                    "list_installed",
                    "list_installed",
                    _error_sink=errors,
                )
                result.extend(packages if isinstance(packages, Iterable) else ())
            except Exception:
                continue
        return BackendResult(
            data=result,
            error=errors[0].message if errors else None,
        )

    async def check_updates(self) -> BackendResult[list[UpdateItem]]:
        errors: list[CoreWarning] = []
        providers = await self.registry.available(_error_sink=errors)
        result: list[UpdateItem] = []
        for provider in providers:
            try:
                updates = await self.registry.call(
                    provider,
                    "check_updates",
                    "check_updates",
                    _error_sink=errors,
                )
                result.extend(updates if isinstance(updates, Iterable) else ())
            except Exception:
                continue
        return BackendResult(
            data=result,
            error=errors[0].message if errors else None,
        )

    async def _action(
        self,
        action: str,
        package_id: str,
        source: str | None = None,
    ) -> BackendResult[list[str]]:
        errors: list[CoreWarning] = []
        providers = await self.registry.available(_error_sink=errors)
        selected = [
            provider
            for provider in providers
            if source is None or getattr(provider, "source", None) == source
            or type(provider).__name__.lower().replace("provider", "") == source.lower()
        ]
        if not selected:
            warning = self.registry.warn(
                "core",
                action,
                f"No available provider for package {package_id}"
                + (f" in source {source}" if source else ""),
            )
            errors.append(warning)
            return BackendResult(data=[], error=errors[0].message)

        output: list[str] = []
        for provider in selected:
            method = getattr(provider, action, None)
            if not callable(method):
                continue
            try:
                result = method(package_id)
                if inspect.isawaitable(result):
                    result = await asyncio.wait_for(
                        result, timeout=self.operation_timeout
                    )
                if hasattr(result, "__aiter__"):
                    iterator = result.__aiter__()
                    while True:
                        try:
                            line = await asyncio.wait_for(
                                iterator.__anext__(), timeout=self.operation_timeout
                            )
                            output.append(str(line))
                        except StopAsyncIteration:
                            break
                elif isinstance(result, str):
                    output.append(result)
            except Exception as exc:
                warning = self.registry.mark_unavailable(provider, action, exc)
                errors.append(warning)
                continue
        if not output and not errors:
            warning = self.registry.warn(
                "core", action, f"{action} did not produce a result"
            )
            errors.append(warning)
        return BackendResult(
            data=output,
            error=errors[0].message if errors else None,
        )

    async def install(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[list[str]]:
        return await self._action("install", package_id, source)

    async def uninstall(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[list[str]]:
        return await self._action("uninstall", package_id, source)

    async def reload(self) -> BackendResult[tuple[str, ...]]:
        errors: list[CoreWarning] = []
        providers = await self.registry.reload(_error_sink=errors)
        return BackendResult(
            data=tuple(type(provider).__name__ for provider in providers),
            error=errors[0].message if errors else None,
        )


class ShellBackend:
    """Run package-manager commands in an isolated asyncio subprocess."""

    def __init__(self, timeout: float = 30.0) -> None:
        self.timeout = timeout

    async def run(self, command: Sequence[str]) -> tuple[int, str]:
        try:
            process = await asyncio.wait_for(
                asyncio.create_subprocess_exec(
                    *command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                ),
                timeout=self.timeout,
            )
            stdout, _ = await asyncio.wait_for(
                process.communicate(), timeout=self.timeout
            )
            text = stdout.decode("utf-8", errors="replace").strip()
            return process.returncode or 0, text
        except Exception as exc:
            raise RuntimeError(f"Shell command failed: {exc}") from exc
