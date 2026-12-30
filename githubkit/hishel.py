from collections.abc import AsyncIterator, Iterator
import sqlite3
from typing import Any
from typing_extensions import override
import uuid

import anysqlite
from hishel import (
    AsyncBaseStorage,
    AsyncSqliteStorage,
    BaseStorage,
    CacheOptions,
    Entry,
    Headers,
    Request,
    Response,
    SqliteStorage,
)

from ._httpx import AsyncCacheTransport, CacheTransport, httpx


def _vary_matches(request: Request, entry: Entry) -> bool:
    vary = entry.response.headers.get("vary")
    if not vary:
        return True
    for raw_field in vary.split(","):
        field = raw_field.strip().lower()
        if not field:
            continue
        if field == "*":
            return False
        if request.headers.get_list(field) != entry.request.headers.get_list(field):
            return False
    return True


def _same_variant(request: Request, entry: Entry) -> bool:
    return (
        entry.request.url == request.url
        and entry.request.method == request.method
        and _vary_matches(request, entry)
    )


class ForceRefreshStorage(BaseStorage):
    """Bypass cached reads for one request and replace old entries on write."""

    def __init__(self, storage: BaseStorage) -> None:
        super().__init__(
            default_ttl=storage.default_ttl,
            default_tti=storage.default_tti,
            max_stream_size=storage.max_stream_size,
        )
        self._storage = storage

    @override
    def get_entries(self, key: str) -> list[Entry]:
        # force a cache miss
        return []

    @override
    def create_entry(
        self,
        request: Request,
        response: Response,
        key: str,
        *,
        ttl: float | None = None,
        tti: float | None = None,
    ) -> Entry:
        # capture matching old variants first
        old_ids = [
            entry.id
            for entry in self._storage.get_entries(key)
            if _same_variant(request, entry)
        ]
        new_entry = self._storage.create_entry(request, response, key, ttl=ttl, tti=tti)
        if not old_ids:
            return new_entry

        if new_entry.response.stream is None:
            for old_id in old_ids:
                self._storage.remove_entry(old_id)
            return new_entry

        inner_stream = new_entry.response.stream
        assert isinstance(inner_stream, Iterator)

        # hishel publishes the new entry only after inner_stream reaches EOF
        # defer removing old entries
        def _stream_and_cleanup() -> Iterator[bytes]:
            completed = False
            try:
                yield from inner_stream
                completed = True
            finally:
                if hasattr(inner_stream, "close"):
                    inner_stream.close()  # type: ignore[attr-defined]
                if completed:
                    for old_id in old_ids:
                        self._storage.remove_entry(old_id)

        new_entry.response.stream = _stream_and_cleanup()
        return new_entry

    @override
    def update_headers(self, id: uuid.UUID, headers: Headers) -> None:
        self._storage.update_headers(id, headers)

    @override
    def remove_entry(self, id: uuid.UUID) -> None:
        self._storage.remove_entry(id)

    @override
    def close(self) -> None:
        pass


class AsyncForceRefreshStorage(AsyncBaseStorage):
    """Async proxy that bypasses cached reads and replaces old entries on write."""

    def __init__(self, storage: AsyncBaseStorage) -> None:
        super().__init__(
            default_ttl=storage.default_ttl,
            default_tti=storage.default_tti,
            max_stream_size=storage.max_stream_size,
        )
        self._storage = storage

    @override
    async def get_entries(self, key: str) -> list[Entry]:
        # force a cache miss
        return []

    @override
    async def create_entry(
        self,
        request: Request,
        response: Response,
        key: str,
        *,
        ttl: float | None = None,
        tti: float | None = None,
    ) -> Entry:
        # capture matching old variants first
        old_ids = [
            entry.id
            for entry in await self._storage.get_entries(key)
            if _same_variant(request, entry)
        ]
        new_entry = await self._storage.create_entry(
            request, response, key, ttl=ttl, tti=tti
        )
        if not old_ids:
            return new_entry

        if new_entry.response.stream is None:
            for old_id in old_ids:
                await self._storage.remove_entry(old_id)
            return new_entry

        inner_stream = new_entry.response.stream
        assert isinstance(inner_stream, AsyncIterator)

        # hishel publishes the new entry only after inner_stream reaches EOF
        # defer removing old entries
        async def _stream_and_cleanup() -> AsyncIterator[bytes]:
            completed = False
            try:
                async for chunk in inner_stream:
                    yield chunk
                completed = True
            finally:
                if hasattr(inner_stream, "aclose"):
                    await inner_stream.aclose()  # type: ignore[attr-defined]
                if completed:
                    for old_id in old_ids:
                        await self._storage.remove_entry(old_id)

        new_entry.response.stream = _stream_and_cleanup()
        return new_entry

    @override
    async def update_headers(self, id: uuid.UUID, headers: Headers) -> None:
        await self._storage.update_headers(id, headers)

    @override
    async def remove_entry(self, id: uuid.UUID) -> None:
        await self._storage.remove_entry(id)

    @override
    async def close(self) -> None:
        pass


class SyncCacheClient(httpx.Client):
    def __init__(self, *args: Any, **kwargs: Any):
        self.storage: BaseStorage | None = kwargs.pop("storage", None)
        self.rfc: CacheOptions | bool = kwargs.pop("rfc", True)
        super().__init__(*args, **kwargs)

    def _init_transport(self, *args, **kwargs) -> httpx.BaseTransport:
        _transport = super()._init_transport(*args, **kwargs)
        return CacheTransport(
            next_transport=_transport, storage=self.storage, rfc=self.rfc
        )

    def _init_proxy_transport(self, *args, **kwargs) -> httpx.BaseTransport:
        _transport = super()._init_proxy_transport(*args, **kwargs)
        return CacheTransport(
            next_transport=_transport, storage=self.storage, rfc=self.rfc
        )


class AsyncCacheClient(httpx.AsyncClient):
    def __init__(self, *args: Any, **kwargs: Any):
        self.storage: AsyncBaseStorage | None = kwargs.pop("storage", None)
        self.rfc: CacheOptions | bool = kwargs.pop("rfc", True)
        super().__init__(*args, **kwargs)

    def _init_transport(self, *args, **kwargs) -> httpx.AsyncBaseTransport:
        _transport = super()._init_transport(*args, **kwargs)
        return AsyncCacheTransport(
            next_transport=_transport, storage=self.storage, rfc=self.rfc
        )

    def _init_proxy_transport(self, *args, **kwargs) -> httpx.AsyncBaseTransport:
        _transport = super()._init_proxy_transport(*args, **kwargs)
        return AsyncCacheTransport(
            next_transport=_transport, storage=self.storage, rfc=self.rfc
        )


class SyncMemoryStorage(SqliteStorage):
    def __init__(
        self,
        *,
        default_ttl: float | None = None,
        keep_unclosed: bool = False,
    ) -> None:
        super().__init__(default_ttl=default_ttl)
        # NOTE: hishel close the storage when the client transport is closed.
        # but for in-memory sqlite,
        # we may want to keep it unclosed to preserve the data for the next client.
        self.keep_unclosed = keep_unclosed

    @override
    def _ensure_connection(self) -> sqlite3.Connection:
        if self.connection is None:
            self.connection = sqlite3.connect(":memory:", check_same_thread=False)

        return super()._ensure_connection()

    @override
    def close(self) -> None:
        if self.keep_unclosed:
            return
        return super().close()

    def force_close(self) -> None:
        """Force close the connection, even if keep_unclosed is True."""
        return super().close()


class AsyncMemoryStorage(AsyncSqliteStorage):
    def __init__(
        self,
        *,
        default_ttl: float | None = None,
        keep_unclosed: bool = False,
    ) -> None:
        super().__init__(default_ttl=default_ttl)
        # NOTE: hishel close the storage when the client transport is closed.
        # but for in-memory sqlite,
        # we may want to keep it unclosed to preserve the data for the next client.
        self.keep_unclosed = keep_unclosed

    @override
    async def _ensure_connection(self) -> anysqlite.Connection:
        if self.connection is not None and self._initialized:
            return self.connection

        async with self._init_lock:
            if self.connection is None:
                self.connection = await anysqlite.connect(":memory:")

        return await super()._ensure_connection()

    @override
    async def close(self) -> None:
        if self.keep_unclosed:
            # Do not close the connection, but drain all pending writes
            async with self._init_lock:
                return
        return await super().close()

    async def force_close(self) -> None:
        """Force close the connection, even if keep_unclosed is True."""
        return await super().close()
