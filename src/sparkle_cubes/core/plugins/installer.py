"""Download and install backend plugins into an isolated per-plugin directory."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Awaitable, Callable, Sequence
from urllib.parse import urlparse
import urllib.request
import uuid

from sparkle_cubes.core.plugins.models import (
    BACKEND_ENTRYPOINT_GROUP,
    BackendInstallError,
    BackendRecord,
    BackendSpec,
    PluginKind,
    slug_id,
)

Fetcher = Callable[[str], Awaitable[bytes]]
Runner = Callable[[Sequence[str]], Awaitable[tuple[int, str]]]

METADATA_FILENAME = "backend.json"
_ALLOWED_SCHEMES = {"http", "https", "file"}


async def default_fetcher(url: str) -> bytes:
    def read() -> bytes:
        request = urllib.request.Request(
            url, headers={"User-Agent": "sparkle-cubes"}
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()

    return await asyncio.to_thread(read)


async def default_runner(command: Sequence[str]) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await process.communicate()
    return process.returncode or 0, stdout.decode("utf-8", errors="replace").strip()


class BackendInstaller:
    """Install a backend wheel from a URL into ``<store>/<id>``.

    Official specs are checksum-pinned. User-supplied URLs may omit the
    checksum, but Core must obtain explicit confirmation before calling here.
    pip only ever receives a local file, never the remote URL.
    """

    def __init__(
        self,
        store: str | Path,
        *,
        fetcher: Fetcher | None = None,
        runner: Runner | None = None,
        operation_timeout: float = 180.0,
    ) -> None:
        self.store = Path(store)
        self._fetcher = fetcher or default_fetcher
        self._runner = runner or default_runner
        self.operation_timeout = operation_timeout

    def target_path(self, backend_id: str) -> Path:
        return self.store / backend_id

    async def install_spec(self, spec: BackendSpec) -> BackendRecord:
        if not spec.is_published:
            raise BackendInstallError(
                f"Backend '{spec.id}' is not published for this Core release "
                "(missing checksum)"
            )
        return await self._install(
            url=spec.download_url(),
            sha256=spec.sha256,
            kind=spec.kind,
            plugin_id=spec.id,
            name=spec.name,
            version=spec.version,
            entrypoint=spec.entrypoint,
            repository=spec.repository,
        )

    async def install_url(
        self,
        url: str,
        *,
        sha256: str | None = None,
        plugin_id: str | None = None,
        name: str | None = None,
        kind: PluginKind = "third_party",
        repository: str = "",
    ) -> BackendRecord:
        return await self._install(
            url=url,
            sha256=sha256 or "",
            kind=kind,
            plugin_id=plugin_id,
            name=name,
            version="",
            entrypoint="",
            repository=repository,
        )

    async def _install(
        self,
        *,
        url: str,
        sha256: str,
        kind: PluginKind,
        plugin_id: str | None,
        name: str | None,
        version: str,
        entrypoint: str,
        repository: str,
    ) -> BackendRecord:
        if urlparse(url).scheme not in _ALLOWED_SCHEMES:
            raise BackendInstallError(f"Unsupported plugin URL scheme: {url}")

        try:
            payload = await asyncio.wait_for(
                self._fetcher(url), timeout=self.operation_timeout
            )
        except Exception as exc:
            raise BackendInstallError(f"Could not download plugin from {url}: {exc}") from exc

        expected = sha256.strip().lower()
        if expected:
            actual = hashlib.sha256(payload).hexdigest()
            if not hmac.compare_digest(actual, expected):
                raise BackendInstallError(
                    f"Checksum mismatch: expected {expected}, got {actual}"
                )

        self.store.mkdir(parents=True, exist_ok=True)
        staging = self.store / f".staging-{uuid.uuid4().hex}"
        staging.mkdir(parents=True)

        asset_name = Path(urlparse(url).path).name or "plugin.whl"
        with tempfile.TemporaryDirectory() as temp_dir:
            asset = Path(temp_dir) / asset_name
            asset.write_bytes(payload)
            try:
                code, output = await asyncio.wait_for(
                    self._runner(
                        [
                            sys.executable,
                            "-m",
                            "pip",
                            "install",
                            "--no-deps",
                            "--upgrade",
                            "--disable-pip-version-check",
                            "--target",
                            str(staging),
                            str(asset),
                        ]
                    ),
                    timeout=self.operation_timeout,
                )
            except Exception as exc:
                shutil.rmtree(staging, ignore_errors=True)
                raise BackendInstallError(f"Could not run pip: {exc}") from exc
            if code != 0:
                shutil.rmtree(staging, ignore_errors=True)
                raise BackendInstallError(f"pip failed: {output or code}")

        try:
            resolved = _resolve_metadata(
                staging,
                entrypoint=entrypoint,
                version=version,
                name=name,
                plugin_id=plugin_id,
                url=url,
            )
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        backend_id, resolved_name, resolved_version, resolved_entrypoint = resolved
        record = BackendRecord(
            id=backend_id,
            name=resolved_name,
            version=resolved_version,
            entrypoint=resolved_entrypoint,
            repository=repository,
            path=str(self.target_path(backend_id)),
            installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            kind=kind,
        )
        (staging / METADATA_FILENAME).write_text(
            json.dumps(_record_to_dict(record), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        target = self.target_path(backend_id)
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
        return record

    async def uninstall(self, backend_id: str) -> bool:
        target = self.target_path(backend_id)
        if not target.exists():
            return False
        shutil.rmtree(target)
        return True


def _resolve_metadata(
    staging: Path,
    *,
    entrypoint: str,
    version: str,
    name: str | None,
    plugin_id: str | None,
    url: str,
) -> tuple[str, str, str, str]:
    distributions = list(importlib.metadata.distributions(path=[str(staging)]))
    dist_name = ""
    dist_version = ""
    candidates: list[str] = []
    for distribution in distributions:
        metadata = distribution.metadata
        dist_name = dist_name or (metadata.get("Name") or "")
        dist_version = dist_version or distribution.version or ""
        for entry_point in distribution.entry_points:
            if entry_point.group == BACKEND_ENTRYPOINT_GROUP:
                candidates.append(entry_point.value)

    resolved_entrypoint = entrypoint.strip()
    if not resolved_entrypoint:
        if len(candidates) == 1:
            resolved_entrypoint = candidates[0]
        elif not candidates:
            raise BackendInstallError(
                "Plugin declares no entry point in group "
                f"'{BACKEND_ENTRYPOINT_GROUP}'"
            )
        else:
            raise BackendInstallError(
                "Plugin declares multiple entry points; specify one: "
                + ", ".join(sorted(candidates))
            )

    fallback = Path(urlparse(url).path).stem
    backend_id = slug_id(plugin_id or dist_name or fallback)
    if not backend_id:
        backend_id = f"plugin-{uuid.uuid4().hex[:8]}"
    resolved_name = name or dist_name or backend_id
    resolved_version = version or dist_version or "0"
    return backend_id, resolved_name, resolved_version, resolved_entrypoint


def _record_to_dict(record: BackendRecord) -> dict[str, str]:
    return {
        "id": record.id,
        "name": record.name,
        "version": record.version,
        "entrypoint": record.entrypoint,
        "repository": record.repository,
        "path": record.path,
        "installed_at": record.installed_at,
        "kind": record.kind,
        "role": record.role,
        "features": list(record.features),
    }
