"""Per-user workspace: файлы на диске, метаданные в PostgreSQL.

Содержимое файлов в БД не хранится. В таблице workspace_files лежат только
путь, размер, sha256, content-type и служебные поля.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from runtime.errors import (
    FileTooLarge,
    InvalidPath,
    InvalidUserId,
    PathOutsideWorkspace,
    QuotaExceeded,
    RuntimeFailure,
    WorkspaceNotFound,
)
from runtime.schemas import OperationCheck, WorkspaceFile, WorkspaceInfo
from storage.models import WorkspaceFileRow


def _as_uuid(value: str | uuid.UUID) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InvalidUserId(f"Некорректный user_id: {value!r}") from exc


def _normalize_relative(path: str) -> str:
    """Приводит путь к безопасному POSIX-виду внутри workspace."""
    if not isinstance(path, str) or not path.strip():
        raise InvalidPath("Путь не может быть пустым")
    if "\x00" in path:
        raise InvalidPath("Путь содержит недопустимый символ")

    raw = path.replace("\\", "/").strip()
    pure = PurePosixPath(raw)
    if pure.is_absolute():
        raise PathOutsideWorkspace("Абсолютные пути запрещены")

    parts: list[str] = []
    for part in pure.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise PathOutsideWorkspace("Выход за пределы workspace запрещён")
        if ":" in part:
            raise InvalidPath("Путь с буквой диска запрещён")
        parts.append(part)

    if not parts:
        raise InvalidPath("Путь указывает на корень workspace")
    return "/".join(parts)


def _row_to_file(row: WorkspaceFileRow) -> WorkspaceFile:
    return WorkspaceFile(
        id=str(row.id),
        user_id=str(row.user_id),
        path=row.path,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        content_type=row.content_type,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class WorkspaceManager:
    """Управляет каталогом пользователя и метаданными его файлов."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        root: str | Path,
        *,
        container_path: str = "/workspace",
        max_file_bytes: int = 10 * 1024 * 1024,
        quota_bytes: int = 100 * 1024 * 1024,
        max_read_bytes: int = 2 * 1024 * 1024,
    ) -> None:
        self.session_factory = session_factory
        self.root = Path(root).expanduser().resolve()
        self.container_path = container_path
        self.max_file_bytes = max_file_bytes
        self.quota_bytes = quota_bytes
        self.max_read_bytes = max_read_bytes

    # ------------------------------------------------------------------ paths

    def user_root(self, user_id: str, *, create: bool = False) -> Path:
        uid = _as_uuid(user_id)
        path = self.root / str(uid)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve(
        self,
        user_id: str,
        relative_path: str,
        *,
        create_parents: bool = False,
    ) -> tuple[Path, str]:
        """Возвращает (абсолютный путь, нормализованный относительный путь)."""
        uid = _as_uuid(user_id)
        relative = _normalize_relative(relative_path)
        base = (self.root / str(uid)).resolve()
        target = (base / Path(*relative.split("/"))).resolve(strict=False)
        if target != base and base not in target.parents:
            raise PathOutsideWorkspace("Выход за пределы workspace запрещён")
        if create_parents:
            target.parent.mkdir(parents=True, exist_ok=True)
        return target, relative

    async def ensure_workspace(self, user_id: str) -> WorkspaceInfo:
        await asyncio.to_thread(self.user_root, user_id, create=True)
        return await self.info(user_id)

    # --------------------------------------------------------------- operation

    async def check_operation(
        self,
        *,
        user_id: str,
        action: str,
        path: str | None = None,
        size_bytes: int | None = None,
    ) -> OperationCheck:
        used = await self.disk_usage(user_id)
        free = max(0, self.quota_bytes - used)
        if action not in {"write", "edit", "delete", "read", "shell"}:
            return OperationCheck(
                allowed=False,
                error_code="invalid_request",
                message=f"Неизвестное действие: {action}",
                free_bytes=free,
                used_bytes=used,
            )

        target: Path | None = None
        if action != "shell":
            if not isinstance(path, str):
                return OperationCheck(
                    allowed=False,
                    error_code="invalid_path",
                    message="Путь не задан",
                    free_bytes=free,
                    used_bytes=used,
                )
            try:
                target, _ = self.resolve(user_id, path)
            except RuntimeFailure as exc:
                return OperationCheck(
                    allowed=False,
                    error_code=exc.code,
                    message=str(exc),
                    free_bytes=free,
                    used_bytes=used,
                )

        if action == "read":
            if target is None or not await asyncio.to_thread(target.is_file):
                return OperationCheck(
                    allowed=False,
                    error_code="not_found",
                    message=f"Файл не найден: {path}",
                    free_bytes=free,
                    used_bytes=used,
                )

        if action in {"write", "edit"}:
            old_size = 0
            if target is not None and await asyncio.to_thread(target.is_file):
                old_size = await asyncio.to_thread(lambda: target.stat().st_size)

            if size_bytes is not None:
                if size_bytes < 0:
                    return OperationCheck(
                        allowed=False,
                        error_code="invalid_request",
                        message="Размер файла не может быть отрицательным",
                        free_bytes=free,
                        used_bytes=used,
                    )
                if size_bytes > self.max_file_bytes:
                    return OperationCheck(
                        allowed=False,
                        error_code="file_too_large",
                        message=(
                            f"Файл больше лимита {self.max_file_bytes} байт"
                        ),
                        free_bytes=free,
                        used_bytes=used,
                    )
                projected = used - old_size + size_bytes
                if projected > self.quota_bytes:
                    return OperationCheck(
                        allowed=False,
                        error_code="quota_exceeded",
                        message=(
                            f"Квота workspace превышена: {projected} > "
                            f"{self.quota_bytes} байт"
                        ),
                        free_bytes=free,
                        used_bytes=used,
                    )
            elif used >= self.quota_bytes:
                return OperationCheck(
                    allowed=False,
                    error_code="quota_exceeded",
                    message="Квота workspace уже заполнена",
                    free_bytes=free,
                    used_bytes=used,
                )

        if action == "shell" and used >= self.quota_bytes:
            return OperationCheck(
                allowed=False,
                error_code="quota_exceeded",
                message="Квота workspace уже заполнена",
                free_bytes=free,
                used_bytes=used,
            )

        return OperationCheck(
            allowed=True,
            free_bytes=free,
            used_bytes=used,
        )

    async def disk_usage(self, user_id: str) -> int:
        root = self.user_root(user_id)
        files = await asyncio.to_thread(self._scan_workspace, root)
        return sum(stat.st_size for stat in files.values())

    async def sync_workspace(
        self,
        *,
        user_id: str,
        paths: list[str] | None = None,
    ) -> WorkspaceInfo:
        root = self.user_root(user_id)
        disk = await asyncio.to_thread(self._scan_workspace, root)
        uid = _as_uuid(user_id)

        if paths is None:
            target_files = disk
            requested: set[str] | None = None
        else:
            target_files: dict[str, os.stat_result] = {}
            requested = set()
            for path in paths:
                if not isinstance(path, str):
                    raise InvalidPath("Путь изменённого файла должен быть строкой")
                _, relative = self.resolve(user_id, path)
                requested.add(relative)
                if relative in disk:
                    target_files[relative] = disk[relative]

        now = datetime.now(UTC)
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(WorkspaceFileRow).where(WorkspaceFileRow.user_id == uid)
                )
            ).scalars().all()
            by_path = {row.path: row for row in rows}

            for relative, stat in target_files.items():
                row = by_path.pop(relative, None)
                try:
                    digest = await asyncio.to_thread(
                        self._sha256_file,
                        root / Path(*relative.split("/")),
                    )
                except OSError:
                    continue
                if row is None:
                    row = WorkspaceFileRow(
                        id=uuid.uuid4(),
                        user_id=uid,
                        path=relative,
                        size_bytes=stat.st_size,
                        sha256=digest,
                        content_type=None,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(row)
                else:
                    row.size_bytes = stat.st_size
                    row.sha256 = digest
                    row.updated_at = now

            if requested is None:
                for row in by_path.values():
                    await session.delete(row)
            else:
                for relative, row in by_path.items():
                    if relative in requested:
                        await session.delete(row)

            await session.commit()

        info = self._info_from_disk(user_id, disk)
        oversized = [
            relative
            for relative, stat in target_files.items()
            if stat.st_size > self.max_file_bytes
        ]
        if oversized:
            raise FileTooLarge(
                "Файлы больше лимита: " + ", ".join(sorted(oversized))
            )
        if info.used_bytes > self.quota_bytes:
            raise QuotaExceeded(
                f"Квота workspace превышена: {info.used_bytes} > "
                f"{self.quota_bytes} байт"
            )
        return info

    @staticmethod
    def _scan_workspace(root: Path) -> dict[str, os.stat_result]:
        result: dict[str, os.stat_result] = {}
        if not root.exists():
            return result
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name
                for name in dirnames
                if not (Path(dirpath) / name).is_symlink()
            ]
            for name in filenames:
                full = Path(dirpath) / name
                try:
                    if full.is_symlink() or not full.is_file():
                        continue
                    relative = full.relative_to(root).as_posix()
                    result[relative] = full.stat()
                except OSError:
                    continue
        return result

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _info_from_disk(
        self, user_id: str, files: dict[str, os.stat_result]
    ) -> WorkspaceInfo:
        root = self.user_root(user_id)
        return WorkspaceInfo(
            user_id=str(_as_uuid(user_id)),
            host_path=str(root),
            container_path=self.container_path,
            used_bytes=sum(stat.st_size for stat in files.values()),
            quota_bytes=self.quota_bytes,
            file_count=len(files),
        )

    # ------------------------------------------------------------------ write

    async def write_bytes(
        self,
        *,
        user_id: str,
        path: str,
        data: bytes,
        content_type: str | None = None,
    ) -> WorkspaceFile:
        if len(data) > self.max_file_bytes:
            raise FileTooLarge(f"Файл больше лимита {self.max_file_bytes} байт")
        target, relative = self.resolve(user_id, path, create_parents=True)
        await self._check_quota(user_id, relative, len(data))

        await asyncio.to_thread(self._write_atomic, target, data)
        digest = hashlib.sha256(data).hexdigest()
        now = datetime.now(UTC)
        uid = _as_uuid(user_id)

        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(WorkspaceFileRow).where(
                        WorkspaceFileRow.user_id == uid,
                        WorkspaceFileRow.path == relative,
                    )
                )
            ).scalars().first()
            if row is None:
                row = WorkspaceFileRow(
                    id=uuid.uuid4(),
                    user_id=uid,
                    path=relative,
                    size_bytes=len(data),
                    sha256=digest,
                    content_type=content_type,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.size_bytes = len(data)
                row.sha256 = digest
                row.content_type = content_type
                row.updated_at = now
            await session.commit()
            await session.refresh(row)
        return _row_to_file(row)

    async def write_text(
        self,
        *,
        user_id: str,
        path: str,
        content: str,
        content_type: str = "text/plain; charset=utf-8",
    ) -> WorkspaceFile:
        return await self.write_bytes(
            user_id=user_id,
            path=path,
            data=content.encode("utf-8"),
            content_type=content_type,
        )

    @staticmethod
    def _write_atomic(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            temp.write_bytes(data)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)

    # ------------------------------------------------------------------- read

    async def read_bytes(
        self,
        *,
        user_id: str,
        path: str,
        max_bytes: int | None = None,
    ) -> bytes:
        target, _ = self.resolve(user_id, path)
        if not await asyncio.to_thread(target.is_file):
            raise WorkspaceNotFound(f"Файл не найден: {path}")
        limit = max_bytes if max_bytes is not None else self.max_read_bytes
        size = await asyncio.to_thread(lambda: target.stat().st_size)
        if size > limit:
            raise FileTooLarge(f"Файл {path} больше лимита чтения {limit} байт")
        try:
            return await asyncio.to_thread(target.read_bytes)
        except OSError as exc:
            raise RuntimeFailure(f"Не удалось прочитать {path}: {exc}") from exc

    async def read_text(
        self,
        *,
        user_id: str,
        path: str,
        max_bytes: int | None = None,
        encoding: str = "utf-8",
    ) -> str:
        data = await self.read_bytes(user_id=user_id, path=path, max_bytes=max_bytes)
        return data.decode(encoding, errors="replace")

    async def stat(self, *, user_id: str, path: str) -> WorkspaceFile | None:
        _, relative = self.resolve(user_id, path)
        uid = _as_uuid(user_id)
        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(WorkspaceFileRow).where(
                        WorkspaceFileRow.user_id == uid,
                        WorkspaceFileRow.path == relative,
                    )
                )
            ).scalars().first()
        return _row_to_file(row) if row else None

    async def list_files(
        self,
        *,
        user_id: str,
        prefix: str | None = None,
        limit: int = 500,
    ) -> list[WorkspaceFile]:
        uid = _as_uuid(user_id)
        stmt = select(WorkspaceFileRow).where(WorkspaceFileRow.user_id == uid)
        if prefix:
            normalized = _normalize_relative(prefix)
            stmt = stmt.where(WorkspaceFileRow.path.like(f"{normalized}%"))
        stmt = stmt.order_by(WorkspaceFileRow.path).limit(max(1, min(limit, 2000)))
        async with self.session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_file(row) for row in rows]

    async def usage_bytes(self, user_id: str) -> int:
        return await self.disk_usage(user_id)

    async def info(self, user_id: str) -> WorkspaceInfo:
        root = self.user_root(user_id)
        files = await asyncio.to_thread(self._scan_workspace, root)
        return self._info_from_disk(user_id, files)

    # ----------------------------------------------------------------- delete

    async def delete(self, *, user_id: str, path: str) -> bool:
        target, relative = self.resolve(user_id, path)
        uid = _as_uuid(user_id)
        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(WorkspaceFileRow).where(
                        WorkspaceFileRow.user_id == uid,
                        WorkspaceFileRow.path == relative,
                    )
                )
            ).scalars().first()
            if row is not None:
                await session.delete(row)
                await session.commit()
        existed = await asyncio.to_thread(target.exists)
        if existed:
            if await asyncio.to_thread(target.is_dir):
                raise InvalidPath(f"Ожидался файл, а не каталог: {path}")
            await asyncio.to_thread(target.unlink)
        return row is not None or existed

    async def cleanup(self, user_id: str) -> None:
        uid = _as_uuid(user_id)
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(WorkspaceFileRow).where(WorkspaceFileRow.user_id == uid)
                )
            ).scalars().all()
            for row in rows:
                await session.delete(row)
            await session.commit()
        root = self.user_root(user_id)
        if root.exists():
            await asyncio.to_thread(shutil.rmtree, root, True)

    # ------------------------------------------------------------------ quota

    async def _check_quota(self, user_id: str, relative: str, incoming: int) -> None:
        current = await self.disk_usage(user_id)
        target, _ = self.resolve(user_id, relative)
        old = 0
        if await asyncio.to_thread(target.is_file):
            old = await asyncio.to_thread(lambda: target.stat().st_size)
        projected = current - old + incoming
        if projected > self.quota_bytes:
            raise QuotaExceeded(
                f"Квота workspace превышена: {projected} > {self.quota_bytes} байт"
            )
