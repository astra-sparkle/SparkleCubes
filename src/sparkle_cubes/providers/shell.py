from collections.abc import AsyncIterator

from sparkle_cubes.core.backend import ShellBackend
from sparkle_cubes.core.models import Package, UpdateItem
from sparkle_cubes.core.provider import PackageProvider


class ShellPackageProvider(PackageProvider):
    """Minimal provider adapter for an external package-manager executable."""

    def __init__(
        self,
        executable: str,
        *,
        source: str,
        list_command: tuple[str, ...] = (),
        updates_command: tuple[str, ...] = (),
        install_command: tuple[str, ...] = (),
        uninstall_command: tuple[str, ...] = (),
    ) -> None:
        self.executable = executable
        self.source = source
        self.list_command = list_command
        self.updates_command = updates_command
        self.install_command = install_command
        self.uninstall_command = uninstall_command
        self.shell = ShellBackend()

    async def detect(self) -> bool:
        import shutil

        return shutil.which(self.executable) is not None

    async def list_installed(self) -> list[Package]:
        if not self.list_command:
            return []
        code, _ = await self.shell.run(self.list_command)
        if code != 0:
            raise RuntimeError(f"{self.executable} list command failed")
        return []

    async def check_updates(self) -> list[UpdateItem]:
        if not self.updates_command:
            return []
        code, _ = await self.shell.run(self.updates_command)
        if code != 0:
            raise RuntimeError(f"{self.executable} update query failed")
        return []

    async def apply_updates(
        self, items: list[UpdateItem]
    ) -> AsyncIterator[str]:
        if not items:
            return
        code, text = await self.shell.run(
            (self.executable, "-Syu", "--noconfirm")
        )
        if code != 0:
            raise RuntimeError(text or f"{self.executable} update failed")
        if text:
            yield text

    async def install(self, package_id: str) -> AsyncIterator[str]:
        command = self.install_command + (package_id,)
        code, text = await self.shell.run(command)
        if code != 0:
            raise RuntimeError(text or f"Could not install {package_id}")
        yield text

    async def uninstall(self, package_id: str) -> AsyncIterator[str]:
        command = self.uninstall_command + (package_id,)
        code, text = await self.shell.run(command)
        if code != 0:
            raise RuntimeError(text or f"Could not uninstall {package_id}")
        yield text
