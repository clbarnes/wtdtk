"""GerBI S3 storage and directory uploads."""

import asyncio
import logging
import os
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import copy_context
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, Protocol, Self, cast

from obstore.store import LocalStore, ObjectStore, S3Store
from rich.progress import BarColumn, DownloadColumn, Progress, TaskID, TimeElapsedColumn

logger = logging.getLogger(__name__)

GERBI_S3_BUCKET = "gerbi"
GERBI_S3_BASE_PREFIX = "multimodal_techdev/"
GERBI_S3_ENDPOINT = "https://nbg1.your-objectstorage.com/"
GERBI_S3_ACCESS_KEY_ID_VAR = "GERBI_S3_ACCESS_KEY_ID"
GERBI_S3_SECRET_ACCESS_KEY_VAR = "GERBI_S3_SECRET_ACCESS_KEY"


def get_credential(envvar: str) -> str:
    """Read a required credential from the environment."""
    val = os.environ.get(envvar)
    if not val:
        raise ValueError(f"No credentials given in environment variable {envvar}")
    return val


def gerbi_s3(subprefix: str = "") -> S3Store:
    """Access the GerBI S3 cloud storage under the `multimodal_techdev/` prefix.

    A subprefix may be given, which should not start with `/` and should end with `/`.

    Environment variables `GERBI_S3_ACCESS_KEY_ID` and `GERBI_S3_SECRET_ACCESS_KEY` must be set with your credentials.
    These values must NOT be committed to version control.
    """
    access_key_id = get_credential(GERBI_S3_ACCESS_KEY_ID_VAR)
    secret_access_key = get_credential(GERBI_S3_SECRET_ACCESS_KEY_VAR)

    prefix = GERBI_S3_BASE_PREFIX
    if subprefix.startswith("/"):
        logger.warning("subprefix should not start with `/`; fixing")
        subprefix = subprefix.lstrip("/")

    if subprefix:
        prefix += subprefix
        if not prefix.endswith("/"):
            logger.warning("subprefix should end with `/`; fixing")
            prefix += "/"

    return S3Store(
        bucket=GERBI_S3_BUCKET,
        prefix=prefix,
        endpoint=GERBI_S3_ENDPOINT,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


@dataclass
class UploadProgress:
    """Rich tasks for bytes discovered and uploaded."""

    display: Progress
    discovery: TaskID
    upload: TaskID

    @classmethod
    def default(cls) -> Self:
        """Create discovery and upload bars showing bytes and elapsed time."""
        display = Progress(
            "{task.description}", BarColumn(), DownloadColumn(), TimeElapsedColumn()
        )
        return cls(
            display,
            discovery=display.add_task("Discovering files", total=None),
            upload=display.add_task(
                "Uploading files", total=None, start=False, visible=False
            ),
        )


async def _copy(
    src_store: ObjectStore,
    src_key: str,
    tgt_store: ObjectStore,
    size: int,
    tgt_key: str | None = None,
    todo: dict[str, int] | None = None,
    progress: UploadProgress | None = None,
) -> str:
    if tgt_key is None:
        tgt_key = src_key
    gres = await src_store.get_async(src_key)
    await tgt_store.put_async(tgt_key, gres.stream())
    if progress is not None:
        progress.display.advance(progress.upload, size)
    if todo is not None:
        todo.pop(src_key, None)
    return tgt_key


@dataclass
class SyncResult:
    """File and byte counts for uploads and deletions."""

    sent_files: int
    sent_bytes: int
    deleted_files: int
    deleted_bytes: int


class _Syncified[**P, R](Protocol):
    sync: Callable[P, R]

    async def __call__(self, /, *args: P.args, **kwargs: P.kwargs) -> R: ...


def _syncify[**P, R](fn: Callable[P, Coroutine[Any, Any, R]]) -> _Syncified[P, R]:
    """Add a blocking `.sync` call with the same arguments as the async function.

    If an event loop is running, `.sync` blocks it and runs the coroutine in a
    worker thread. Use `await` instead if the coroutine needs the original loop.

    Parameters
    ----------
    fn
        Async function to decorate.

    Returns
    -------
    _Syncified[P, R]
        The original function with `.sync` attached.

    Examples
    --------
    >>> import asyncio
    >>> @_syncify
    ... async def add(a: int, b: int) -> int:
    ...     return a + b
    >>> asyncio.run(add(2, 3))
    5
    >>> add.sync(2, 3)
    5
    """

    @wraps(fn)
    def syncified(*args: P.args, **kwargs: P.kwargs) -> R:
        def run() -> R:
            return asyncio.run(fn(*args, **kwargs))

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            logger.debug("Event loop running; executing %r in a worker thread", fn)
            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(copy_context().run, run).result()

        return run()

    wrapped = cast(_Syncified[P, R], fn)
    wrapped.sync = syncified
    return wrapped


@_syncify
async def upload_directory(
    source_path: Path,
    target_prefix: str,
    delete_target: bool = False,
    parallel: int = 20,
    progress: bool = False,
) -> SyncResult:
    """Upload a directory with at most `parallel` copies in flight.

    Set `progress=True` to show bytes discovered and uploaded.

    Use `upload_directory.sync(source_path, target_prefix, ...)` to run synchronously.
    """
    if parallel < 1:
        raise ValueError("parallel must be positive")

    src_store = LocalStore(source_path)
    tgt_store = gerbi_s3(target_prefix)
    bars = UploadProgress.default() if progress else None
    with bars.display if bars else nullcontext():
        return await _upload_directory(
            src_store, tgt_store, delete_target, parallel, bars
        )


async def _upload_directory(
    src_store: LocalStore,
    tgt_store: S3Store,
    delete_target: bool,
    parallel: int,
    progress: UploadProgress | None,
) -> SyncResult:
    to_rm = None
    if delete_target:
        to_rm = {}
        async for existing_metas in tgt_store.list():
            for existing_meta in existing_metas:
                to_rm[existing_meta["path"]] = existing_meta["size"]

    files: list[tuple[str, int]] = []
    src_bytes = 0
    async for src_metas in src_store.list():
        for meta in src_metas:
            files.append((meta["path"], meta["size"]))
            if progress is not None:
                progress.display.advance(progress.discovery, meta["size"])
            src_bytes += meta["size"]

    src_files = len(files)
    if not src_files and to_rm:
        raise ValueError(
            "Refusing to delete target files for an empty source directory"
        )
    if progress is not None:
        progress.display.update(progress.discovery, total=src_bytes)
        progress.display.update(progress.upload, total=src_bytes, visible=True)
        progress.display.start_task(progress.upload)

    pending: set[asyncio.Task[str]] = set()
    async with asyncio.TaskGroup() as group:
        for path, size in files:
            if len(pending) >= parallel:
                _, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
            coro = _copy(
                src_store, path, tgt_store, size, todo=to_rm, progress=progress
            )
            pending.add(group.create_task(coro))

    if to_rm:
        to_rm_size = sum(to_rm.values())
        await tgt_store.delete_async(list(to_rm))

        return SyncResult(src_files, src_bytes, len(to_rm), to_rm_size)
    else:
        return SyncResult(src_files, src_bytes, 0, 0)
