import asyncio
from collections.abc import Iterable

from pkg_hub.core.provider import PackageProvider


class ProviderRegistry:
    def __init__(self, providers: Iterable[PackageProvider] = ()) -> None:
        self._providers: list[PackageProvider] = list(providers)

    def register(self, provider: PackageProvider) -> None:
        self._providers.append(provider)

    async def available(self) -> tuple[PackageProvider, ...]:
        detected = await asyncio.gather(
            *(provider.detect() for provider in self._providers)
        )
        return tuple(
            provider
            for provider, is_available in zip(self._providers, detected, strict=True)
            if is_available
        )
