"""Кеш расчётных справочников по общей ревизии из базы данных."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar, cast

from sqlalchemy.engine import Connection, Engine

T = TypeVar("T")

_database_epoch: tuple[Engine | Connection, int] | None = None
_database_store: dict[tuple[str, ...], Any] = {}
_scope: ContextVar[dict[tuple[str, ...], Any] | None] = ContextVar(
    "nsi_cache", default=None
)


@contextmanager
def nsi_cache_scope(bind: Engine | Connection, revision: int) -> Iterator[None]:
    global _database_epoch, _database_store
    epoch = (bind, revision)
    if _database_epoch != epoch:
        _database_epoch = epoch
        _database_store = {}
    token = _scope.set(_database_store)
    try:
        yield
    finally:
        _scope.reset(token)


async def nsi_cached_async(
    key: tuple[str, ...], loader: Callable[[], Awaitable[T]]
) -> T:
    """Кеш-обёртка асинхронной загрузки по ключу текущей версии.

    Параллельные расчёты могут одновременно загрузить одно и то же —
    дублирование чтений безвредно (идемпотентно); хранятся только чистые
    данные (не ORM-строки). Ключ включает имя справочника.
    """
    store = _scope.get()
    if store is None:
        return await loader()
    if key in store:
        return cast(T, store[key])
    value = await loader()
    store[key] = value
    return value
