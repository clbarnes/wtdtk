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
from typing import Any, ParamSpec, Protocol, Self, TextIO, TypeAlias, TypeVar, cast

from obstore.store import LocalStore, ObjectStore, S3Store
from rich.progress import BarColumn, DownloadColumn, Progress, TaskID, TimeElapsedColumn

logger = logging.getLogger(__name__)

GERBI_S3_BUCKET = "gerbi"
GERBI_S3_BASE_PREFIX = "multimodal_techdev/"
GERBI_S3_ENDPOINT = "https://nbg1.your-objectstorage.com/"
GERBI_S3_ACCESS_KEY_ID_VAR = "GERBI_S3_ACCESS_KEY_ID"
GERBI_S3_SECRET_ACCESS_KEY_VAR = "GERBI_S3_SECRET_ACCESS_KEY"

ELASTIX_COMMENT = "//"


def get_credential(envvar: str) -> str:
    val = os.environ.get(envvar)
    if not val:
        raise ValueError(f"No credentials given in environment variable {envvar}")
    return val


def gerbi_s3(subprefix: str = "") -> S3Store:
    """Access the GerBI S3 cloud storage under the `multimodal-techdev/` prefix.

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


ElastixValue: TypeAlias = float | str | list[float]


def _parse_elastix_value(s: str) -> ElastixValue | None:
    s = s.strip()
    if s.startswith('"') and s.endswith('"'):
        return s[1:-1]
    values = [float(part) for part in s.split()]
    match len(values):
        case 0:
            return None
        case 1:
            return values.pop()
        case _:
            return values


def _read_elastix_param(line: str) -> tuple[str, ElastixValue] | None:
    line = line.strip()
    if not line or line.startswith(ELASTIX_COMMENT):
        return None

    key_start = line.find("(") + 1
    if key_start == 0:
        logger.warning("Cound not parse elastix parameter line: %s", line)
        return None

    key_end = line.find(" ", key_start)
    if key_end < 0:
        logger.warning("Could not parse elastix parameter line: %s", line)
        return None

    key = line[key_start:key_end]
    value_end = line.rfind(")")
    if value_end < 0:
        logger.warning("Could not parse elastix parameter line: %s")
        return None

    value_part = line[key_end + 1 : value_end]
    value = _parse_elastix_value(value_part)
    if value is None:
        logger.warning("Could not parse elastix parameter line: %s")
        return None
    return (key, value)


def read_elastix_params(sio: TextIO) -> dict[str, ElastixValue]:
    """Read elastix parameters from a text stream, skipping blank lines and comments.

    Parameters
    ----------
    sio
        Open stream with one parameter per line.

    Returns
    -------
    dict[str, ElastixValue]
        Parsed values by parameter name. The last occurrence wins.

    Examples
    --------
    From a file:

    >>> with open("TransformParameters.0.txt") as f:  # doctest: +SKIP
    ...     params = read_elastix_params(f)

    From a string:

    >>> from io import StringIO
    >>> read_elastix_params(StringIO('(Transform "AffineTransform")\\n(Spacing 1 2)'))
    {'Transform': 'AffineTransform', 'Spacing': [1.0, 2.0]}
    """
    out = {}
    for line in sio:
        kv = _read_elastix_param(line)
        if kv is None:
            continue
        out[kv[0]] = kv[1]
    return out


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
    sent_files: int
    sent_bytes: int
    deleted_files: int
    deleted_bytes: int


_P = ParamSpec("_P")
_R = TypeVar("_R")


class _Syncified(Protocol[_P, _R]):
    sync: Callable[_P, _R]

    async def __call__(self, /, *args: _P.args, **kwargs: _P.kwargs) -> _R: ...


def _syncify(fn: Callable[_P, Coroutine[Any, Any, _R]]) -> _Syncified[_P, _R]:
    """Add a blocking `.sync` call with the same arguments as the async function.

    If an event loop is running, `.sync` blocks it and runs the coroutine in a
    worker thread. Use `await` instead if the coroutine needs the original loop.

    Parameters
    ----------
    fn
        Async function to decorate.

    Returns
    -------
    _Syncified[_P, _R]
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
    def syncified(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        def run() -> _R:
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

    wrapped = cast(_Syncified[_P, _R], fn)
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
