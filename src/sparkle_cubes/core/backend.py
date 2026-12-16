import asyncio
from collections.abc import AsyncIterable, Iterable, Sequence
from dataclasses import replace
from difflib import SequenceMatcher
import inspect

from sparkle_cubes.core.config import BackendConfig
from sparkle_cubes.core.models import BackendResult, CoreWarning, Package, UpdateItem
from sparkle_cubes.core.plugins.manager import PluginController
from sparkle_cubes.core.plugins.models import BackendRecord, BackendStatus
from sparkle_cubes.core.provider import PackageProvider
from sparkle_cubes.core.registry import ProviderRegistry

SOURCE_WARNING_TEMPLATE = "该软件包来自{backend}，请注意风险。"
DEFAULT_SEARCH_RESULT_LIMIT = 100


def _normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _provider_keys(provider: object) -> set[str]:
    keys: set[str] = set()
    source = getattr(provider, "source", None)
    if isinstance(source, str) and source:
        keys.add(source.casefold())
    class_name = type(provider).__name__.casefold()
    if class_name.endswith("provider"):
        class_name = class_name[: -len("provider")]
    if class_name:
        keys.add(class_name)
    return keys


def _provider_matches(provider: object, name: str) -> bool:
    return name.casefold() in _provider_keys(provider)


def _package_matches(package: Package, query: str) -> bool:
    target = _normalize(query)
    return bool(target) and (
        _normalize(package.id) == target or _normalize(package.name) == target
    )


def _select_candidate(candidates: Sequence[Package], query: str) -> Package | None:
    for package in candidates:
        if _package_matches(package, query):
            return package
    target = _normalize(query)
    if not target:
        return None
    partial_matches = [
        package
        for package in candidates
        if any(
            target in normalized
            for normalized in (_normalize(package.id), _normalize(package.name))
        )
    ]
    if not partial_matches:
        return None

    def score(package: Package) -> float:
        return max(
            SequenceMatcher(None, target, normalized).ratio()
            for normalized in (_normalize(package.id), _normalize(package.name))
            if normalized
        )

    return max(partial_matches, key=score)


class CoreBackend:
    """Provider-neutral backend used by CLI and frontend integrations."""

    def __init__(
        self,
        registry: ProviderRegistry,
        *,
        operation_timeout: float = 30.0,
        config: BackendConfig | None = None,
        plugin_controller: PluginController | None = None,
        backend_manager: PluginController | None = None,
    ) -> None:
        self.registry = registry
        self.operation_timeout = operation_timeout
        self.config = config if config is not None else BackendConfig()
        # ``backend_manager`` is accepted as a backwards-compatible alias.
        self.plugin_controller = plugin_controller or backend_manager

    @property
    def backend_manager(self) -> PluginController | None:
        return self.plugin_controller

    @classmethod
    def from_config(
        cls,
        registry: ProviderRegistry,
        *,
        path: str | None = None,
        operation_timeout: float = 30.0,
        plugin_controller: PluginController | None = None,
    ) -> "CoreBackend":
        return cls(
            registry,
            operation_timeout=operation_timeout,
            config=BackendConfig.load(path),
            plugin_controller=plugin_controller,
        )

    def _ordered_providers(
        self, providers: Iterable[PackageProvider]
    ) -> list[PackageProvider]:
        order = self.config.providers
        if not order:
            return list(providers)
        remaining = list(providers)
        ordered: list[PackageProvider] = []
        for name in order:
            for provider in tuple(remaining):
                if _provider_matches(provider, name):
                    ordered.append(provider)
                    remaining.remove(provider)
        return ordered

    async def providers(self) -> BackendResult[tuple[str, ...]]:
        errors: list[CoreWarning] = []
        available = await self.registry.available()
        return BackendResult(
            data=tuple(type(provider).__name__ for provider in available),
            error=errors[0].message if errors else None,
        )

    async def list_sources(self) -> BackendResult[tuple[str, ...]]:
        errors: list[CoreWarning] = []
        available = await self.registry.available(_error_sink=errors)
        labels: list[str] = []
        for provider in self._ordered_providers(available):
            source = getattr(provider, "source", None)
            label = (
                source
                if isinstance(source, str) and source.strip()
                else type(provider).__name__
            )
            if label not in labels:
                labels.append(label)
        return BackendResult(
            data=tuple(labels),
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
                result.extend(
                    self._annotate(provider, packages)
                    if isinstance(packages, Iterable)
                    else ()
                )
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

    async def search_packages(
        self, query: str, source: str | None = None
    ) -> BackendResult[list[Package]]:
        """Search providers in configured order for the GUI.

        Return all matches up to the lower of the backend and config limits.
        With a source, only search that provider.
        """

        errors: list[CoreWarning] = []
        providers = self._ordered_providers(
            await self.registry.available(_error_sink=errors)
        )
        if source is not None:
            providers = [
                provider for provider in providers if _provider_matches(provider, source)
            ]

        if not providers:
            warning = self.registry.warn(
                "core",
                "search",
                f"No available provider for query {query}"
                + (f" in source {source}" if source else ""),
            )
            errors.append(warning)
            return BackendResult(data=[], error=errors[0].message)

        results: list[Package] = []
        result_limit = min(
            DEFAULT_SEARCH_RESULT_LIMIT, self.config.search_result_limit
        )
        for provider in providers:
            try:
                matches = await self.registry.call(
                    provider,
                    "search",
                    "search",
                    query,
                    _error_sink=errors,
                )
            except Exception:
                continue
            if isinstance(matches, str) or not isinstance(matches, Iterable):
                continue
            packages = self._annotate(
                provider, [item for item in matches if isinstance(item, Package)]
            )
            results.extend(packages[: result_limit - len(results)])
            if len(results) >= result_limit:
                break

        return BackendResult(
            data=results,
            error=errors[0].message if errors else None,
        )

    async def resolve_package(
        self, package_id: str, source: str | None = None
    ) -> BackendResult[Package | None]:
        """Find the install target for a package using the configured order.

        Providers are searched in the configured order until one returns an
        exact id/name match. When no exact match exists, the first result of
        each provider is compared again to pick a deterministic candidate.
        """

        errors: list[CoreWarning] = []
        providers = await self.registry.available(_error_sink=errors)
        ordered = self._ordered_providers(providers)
        if source is not None:
            ordered = [
                provider for provider in ordered if _provider_matches(provider, source)
            ]

        if not ordered:
            warning = self.registry.warn(
                "core",
                "resolve",
                f"No available provider for package {package_id}"
                + (f" in source {source}" if source else ""),
            )
            errors.append(warning)
            return BackendResult(data=None, error=errors[0].message)

        first_candidates: list[Package] = []
        for provider in ordered:
            if not callable(getattr(provider, "search", None)):
                continue
            try:
                results = await self.registry.call(
                    provider,
                    "resolve",
                    "search",
                    package_id,
                    _error_sink=errors,
                )
            except Exception:
                continue
            if isinstance(results, str) or not isinstance(results, Iterable):
                continue
            packages = [item for item in results if isinstance(item, Package)]
            match = next(
                (item for item in packages if _package_matches(item, package_id)),
                None,
            )
            if match is not None:
                return BackendResult(
                    data=self._annotate(provider, [match])[0],
                    error=errors[0].message if errors else None,
                )
            if packages:
                first_candidates.append(self._annotate(provider, packages[:1])[0])

        match = _select_candidate(first_candidates, package_id)
        if match is not None:
            return BackendResult(
                data=match,
                error=errors[0].message if errors else None,
            )

        warning = self.registry.warn(
            "core",
            "resolve",
            f"No provider found package {package_id}"
            + (f" in source {source}" if source else ""),
        )
        errors.append(warning)
        return BackendResult(data=None, error=errors[0].message)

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
                if isinstance(result, AsyncIterable):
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

    def _plugin_controller_error(self, operation: str, data: object = None) -> BackendResult:
        warning = self.registry.warn(
            "core", operation, "Plugin controller is not configured"
        )
        return BackendResult(data=data, error=warning.message)

    def _annotate(self, provider: PackageProvider, packages: Iterable[Package]) -> list[Package]:
        """Attach a provenance warning to packages from third-party plugins."""

        kind = getattr(provider, "backend_kind", None)
        if kind != "third_party":
            return list(packages)
        name = (
            getattr(provider, "backend_name", None)
            or getattr(provider, "plugin_name", None)
            or type(provider).__name__
        )
        warning = SOURCE_WARNING_TEMPLATE.format(backend=name)
        return [replace(package, source_warning=warning) for package in packages]

    async def plugins(self) -> BackendResult[list[BackendStatus]]:
        """List official and installed plugins with install state."""

        if self.plugin_controller is None:
            return self._plugin_controller_error("plugins", [])
        try:
            data = await self.plugin_controller.list_plugins()
        except Exception as exc:
            warning = self.registry.warn(
                "core", "plugins", f"{type(exc).__name__}: {exc}"
            )
            return BackendResult(data=[], error=warning.message)
        return BackendResult(data=data)

    async def install_plugin(
        self, plugin_id: str
    ) -> BackendResult[BackendRecord | None]:
        """Install an official backend by its reserved id."""

        if self.plugin_controller is None:
            return self._plugin_controller_error("install_plugin")
        try:
            record = await self.plugin_controller.install_official(plugin_id)
        except Exception as exc:
            warning = self.registry.warn(
                "core", "install_plugin", f"{type(exc).__name__}: {exc}"
            )
            return BackendResult(data=None, error=warning.message)
        return BackendResult(data=record)

    async def install_plugin_from_url(
        self,
        url: str,
        *,
        sha256: str | None = None,
        confirmed: bool = False,
        name: str | None = None,
    ) -> BackendResult[BackendRecord | None]:
        """Install a third-party plugin from a user-supplied URL.

        ``confirmed`` records explicit user consent for unverified installs.
        """

        if self.plugin_controller is None:
            return self._plugin_controller_error("install_plugin_from_url")
        try:
            record = await self.plugin_controller.install_url(
                url, sha256=sha256, confirmed=confirmed, name=name
            )
        except Exception as exc:
            warning = self.registry.warn(
                "core", "install_plugin_from_url", f"{type(exc).__name__}: {exc}"
            )
            return BackendResult(data=None, error=warning.message)
        return BackendResult(data=record)

    async def uninstall_plugin(self, plugin_id: str) -> BackendResult[bool]:
        """Uninstall a plugin and unregister its provider."""

        if self.plugin_controller is None:
            return self._plugin_controller_error("uninstall_plugin", False)
        try:
            removed = await self.plugin_controller.uninstall(plugin_id)
        except Exception as exc:
            warning = self.registry.warn(
                "core", "uninstall_plugin", f"{type(exc).__name__}: {exc}"
            )
            return BackendResult(data=False, error=warning.message)
        return BackendResult(data=removed)

    async def reload_plugins(
        self, plugin_id: str | None = None
    ) -> BackendResult[tuple[str, ...]]:
        """Hot-reload one plugin, or all installed plugins."""

        if self.plugin_controller is None:
            return self._plugin_controller_error("reload_plugins", ())
        try:
            if plugin_id is None:
                providers = await self.plugin_controller.reload_all()
            else:
                providers = [await self.plugin_controller.reload(plugin_id)]
        except Exception as exc:
            warning = self.registry.warn(
                "core", "reload_plugins", f"{type(exc).__name__}: {exc}"
            )
            return BackendResult(data=(), error=warning.message)
        return BackendResult(
            data=tuple(getattr(provider, "backend_id", "") for provider in providers)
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
