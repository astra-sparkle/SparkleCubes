import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from inspect import isawaitable

from sparkle_cubes.core.models import CoreWarning
from sparkle_cubes.core.provider import PackageProvider

WarningHandler = Callable[[CoreWarning], object]
_LOGGER = logging.getLogger(__name__)


class ProviderRegistry:
    def __init__(
        self,
        providers: Iterable[PackageProvider] = (),
        *,
        operation_timeout: float = 30.0,
    ) -> None:
        self._providers: list[PackageProvider] = list(providers)
        self.operation_timeout = operation_timeout
        self._unavailable: set[int] = set()
        self._warning_handlers: list[WarningHandler] = []

    def register(self, provider: PackageProvider) -> None:
        self._providers.append(provider)

    def unregister(self, provider: PackageProvider) -> None:
        try:
            self._providers.remove(provider)
        except ValueError:
            pass
        self._unavailable.discard(id(provider))

    @property
    def providers(self) -> tuple[PackageProvider, ...]:
        return tuple(self._providers)

    @property
    def unavailable_providers(self) -> tuple[PackageProvider, ...]:
        return tuple(
            provider
            for provider in self._providers
            if id(provider) in self._unavailable
        )

    def subscribe_warnings(self, handler: WarningHandler) -> Callable[[], None]:
        self._warning_handlers.append(handler)

        def unsubscribe() -> None:
            if handler in self._warning_handlers:
                self._warning_handlers.remove(handler)

        return unsubscribe

    def warn(self, source: object, operation: str, message: str) -> CoreWarning:
        warning = CoreWarning(
            source=source if isinstance(source, str) else type(source).__name__,
            operation=operation,
            message=message,
        )
        for handler in tuple(self._warning_handlers):
            try:
                result = handler(warning)
                if isawaitable(result):
                    asyncio.create_task(self._resolve_callback(result))
            except Exception:
                _LOGGER.exception("Could not deliver warning to a subscriber")
        return warning

    async def _resolve_callback(self, awaitable: Awaitable[object]) -> None:
        try:
            await awaitable
        except Exception:
            _LOGGER.exception("Could not deliver warning to an async subscriber")

    def _provider_source(self, provider: PackageProvider) -> str:
        return type(provider).__name__

    def is_available_now(self, provider: PackageProvider) -> bool:
        return id(provider) not in self._unavailable

    def mark_unavailable(
        self, provider: PackageProvider, operation: str, error: BaseException
    ) -> CoreWarning:
        self._unavailable.add(id(provider))
        message = f"{operation} failed: {type(error).__name__}: {error}"
        if isinstance(error, TimeoutError):
            message = f"{operation} timed out after {self.operation_timeout:g}s"
        return self.warn(provider, operation, message)

    async def reload(
        self, *, _error_sink: list[CoreWarning] | None = None
    ) -> tuple[PackageProvider, ...]:
        """Manually reload providers; unavailable state is cleared for this call."""
        self._unavailable.clear()
        return await self.available(_error_sink=_error_sink)

    async def reload_provider(
        self,
        provider: PackageProvider,
        *,
        _error_sink: list[CoreWarning] | None = None,
    ) -> tuple[PackageProvider, ...] | None:
        self._unavailable.discard(id(provider))
        try:
            detected = await asyncio.wait_for(
                provider.detect(), timeout=self.operation_timeout
            )
        except Exception as exc:
            warning = self.mark_unavailable(provider, "reload", exc)
            if _error_sink is not None:
                _error_sink.append(warning)
            return None
        if not detected:
            self._unavailable.add(id(provider))
            warning = self.warn(provider, "reload", "Provider remains unavailable")
            if _error_sink is not None:
                _error_sink.append(warning)
            return None
        return (provider,)

    async def available(
        self, *, _error_sink: list[CoreWarning] | None = None
    ) -> tuple[PackageProvider, ...]:
        async def detect(provider: PackageProvider) -> bool:
            if id(provider) in self._unavailable:
                return False
            try:
                return await asyncio.wait_for(
                    provider.detect(), timeout=self.operation_timeout
                )
            except Exception as exc:
                warning = self.mark_unavailable(provider, "detect", exc)
                if _error_sink is not None:
                    _error_sink.append(warning)
                return False

        detected = await asyncio.gather(*(detect(provider) for provider in self._providers))
        return tuple(
            provider
            for provider, is_available in zip(self._providers, detected, strict=True)
            if is_available and id(provider) not in self._unavailable
        )

    async def call(
        self,
        provider: PackageProvider,
        operation: str,
        method: str,
        *args: object,
        _error_sink: list[CoreWarning] | None = None,
        **kwargs: object,
    ) -> object:
        if id(provider) in self._unavailable:
            warning = self.warn(
                provider, operation, f"Provider {type(provider).__name__} is unavailable"
            )
            if _error_sink is not None:
                _error_sink.append(warning)
            raise RuntimeError(warning.message)
        callable_method = getattr(provider, method)
        try:
            result = await asyncio.wait_for(
                callable_method(*args, **kwargs),
                timeout=self.operation_timeout,
            )
            return result
        except Exception as exc:
            warning = self.mark_unavailable(provider, operation, exc)
            if _error_sink is not None:
                _error_sink.append(warning)
            raise
