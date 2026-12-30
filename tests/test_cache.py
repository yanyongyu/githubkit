from datetime import timedelta
import hashlib
import time

import pytest

from githubkit import GitHub
from githubkit._httpx import httpx
from githubkit.cache.mem_cache import MemCache, MemCacheStrategy
from githubkit.cache.redis import AsyncRedisCacheStrategy, RedisCacheStrategy
from githubkit.exception import RequestFailed


def test_mem_cache_passive_expiry():
    cache = MemCache()
    cache.set("key1", "val1", timedelta(milliseconds=1))
    cache.set("key2", "val2", timedelta(hours=1))

    time.sleep(0.01)

    assert cache.get("key1") is None
    assert cache.get("key2") == "val2"
    assert "key2" in cache._cache


def test_force_refresh_replaces_cached_entry_even_within_same_date_second():
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    version = {"n": 1}
    seen_if_none_match: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("if-none-match")
        seen_if_none_match.append(inm)
        if inm == '"v1"':
            # Simulate GitHub 304 omitting updated Link header
            return httpx.Response(
                304,
                headers={
                    "ETag": '"v1"',
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )
        if inm == '"v2"':
            return httpx.Response(
                304,
                headers={
                    "ETag": '"v2"',
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )
        if version["n"] == 1:
            return httpx.Response(
                200,
                headers={
                    "ETag": '"v1"',
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
                json={"v": 1},
            )
        return httpx.Response(
            200,
            headers={
                "ETag": '"v2"',
                "Date": fixed_date,
                "Cache-Control": "private, max-age=60",
                "Link": '<https://api.github.com/items?page=2>; rel="next"',
            },
            json={"v": 2},
        )

    cache = MemCacheStrategy()
    try:
        g = GitHub(transport=httpx.MockTransport(handler), cache_strategy=cache)

        r1 = g.request("GET", "/items")
        assert r1.json() == {"v": 1}
        assert "link" not in r1.headers

        # Server updates, normal request gets 304 and serves stale cached entry
        version["n"] = 2
        r2 = g.request("GET", "/items")
        assert r2.json() == {"v": 1}
        assert r2.raw_response.extensions["caching"]["from_cache"] is True

        # force_refresh skips If-None-Match, gets 200, and replaces cached entry
        r3 = g.request("GET", "/items", force_refresh=True)
        assert r3.json() == {"v": 2}
        assert "link" in r3.headers
        assert r3.raw_response.extensions["caching"]["from_cache"] is False
        assert seen_if_none_match[-1] is None

        # Subsequent normal request uses the refreshed entry (v2 + Link header)
        r4 = g.request("GET", "/items")
        assert r4.json() == {"v": 2}
        assert "link" in r4.headers
        assert seen_if_none_match[-1] == '"v2"'
        assert r4.raw_response.extensions["caching"]["from_cache"] is True
    finally:
        cache.cleanup()


@pytest.mark.anyio
async def test_async_force_refresh_replaces_cached_entry():
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    version = {"n": 1}
    seen_if_none_match: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("if-none-match")
        seen_if_none_match.append(inm)
        if inm == f'"v{version["n"]}"' or (inm == '"v1"' and version["n"] == 2):
            return httpx.Response(
                304,
                headers={
                    "ETag": inm,
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )
        headers = {
            "ETag": f'"v{version["n"]}"',
            "Date": fixed_date,
            "Cache-Control": "private, max-age=60",
        }
        if version["n"] == 2:
            headers["Link"] = '<https://api.github.com/items?page=2>; rel="next"'
        return httpx.Response(200, headers=headers, json={"v": version["n"]})

    cache = MemCacheStrategy()
    try:
        g = GitHub(async_transport=httpx.MockTransport(handler), cache_strategy=cache)

        r1 = await g.arequest("GET", "/items")
        assert r1.json() == {"v": 1}

        version["n"] = 2
        r2 = await g.arequest("GET", "/items", force_refresh=True)
        assert r2.json() == {"v": 2}
        assert "link" in r2.headers
        assert seen_if_none_match[-1] is None

        r3 = await g.arequest("GET", "/items")
        assert r3.json() == {"v": 2}
        assert "link" in r3.headers
        assert seen_if_none_match[-1] == '"v2"'
    finally:
        await cache.acleanup()


def test_force_refresh_preserves_cache_on_error_and_respects_vary():
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    fail_token_a = {"fail": False}
    token_a_v = {"n": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization")
        inm = request.headers.get("if-none-match")
        if auth == "token token-b":
            if inm == '"b1"':
                return httpx.Response(
                    304,
                    headers={
                        "ETag": '"b1"',
                        "Date": fixed_date,
                        "Vary": "Authorization",
                        "Cache-Control": "private, max-age=60",
                    },
                )
            return httpx.Response(
                200,
                headers={
                    "ETag": '"b1"',
                    "Date": fixed_date,
                    "Vary": "Authorization",
                    "Cache-Control": "private, max-age=60",
                },
                json={"user": "b"},
            )

        if fail_token_a["fail"]:
            return httpx.Response(500, json={"message": "boom"})
        if inm == f'"a{token_a_v["n"]}"':
            return httpx.Response(
                304,
                headers={
                    "ETag": inm,
                    "Date": fixed_date,
                    "Vary": "Authorization",
                    "Cache-Control": "private, max-age=60",
                },
            )
        return httpx.Response(
            200,
            headers={
                "ETag": f'"a{token_a_v["n"]}"',
                "Date": fixed_date,
                "Vary": "Authorization",
                "Cache-Control": "private, max-age=60",
            },
            json={"user": "a", "v": token_a_v["n"]},
        )

    cache = MemCacheStrategy()
    try:
        ga = GitHub(
            "token-a",
            transport=httpx.MockTransport(handler),
            cache_strategy=cache,
            auto_retry=False,
        )
        gb = GitHub(
            "token-b",
            transport=httpx.MockTransport(handler),
            cache_strategy=cache,
            auto_retry=False,
        )

        assert ga.request("GET", "/shared").json() == {"user": "a", "v": 1}

        # Failed force_refresh for token A must keep token A's old cache intact
        fail_token_a["fail"] = True
        with pytest.raises(RequestFailed):
            ga.request("GET", "/shared", force_refresh=True)

        fail_token_a["fail"] = False
        cached_a = ga.request("GET", "/shared")
        assert cached_a.json() == {"user": "a", "v": 1}
        assert cached_a.raw_response.extensions["caching"]["from_cache"] is True

        # Populate token B in the same shared storage before force-refreshing token A
        assert gb.request("GET", "/shared").json() == {"user": "b"}

        # Successful force_refresh for token A replaces only token A's entry,
        # preserving token B's cached entry in the shared storage
        token_a_v["n"] = 2
        assert ga.request("GET", "/shared", force_refresh=True).json() == {
            "user": "a",
            "v": 2,
        }
        key = hashlib.sha256(b"RFC https://api.github.com/shared").hexdigest()
        entries = cache.get_hishel_storage().get_entries(key)
        etags_by_auth = {
            entry.request.headers.get("authorization"): entry.response.headers.get(
                "etag"
            )
            for entry in entries
        }
        assert etags_by_auth == {
            "token token-a": '"a2"',
            "token token-b": '"b1"',
        }
    finally:
        cache.cleanup()


def test_redis_cache_strategy_keep_unclosed():
    class DummyRedis:
        def __init__(self) -> None:
            self.closed = 0

        def zrangebyscore(self, *args, **kwargs):
            return []

        def set(self, *args, **kwargs):
            return True

        def close(self) -> None:
            self.closed += 1

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Cache-Control": "no-store"}, json={})

    client = DummyRedis()
    g = GitHub(
        transport=httpx.MockTransport(handler),
        cache_strategy=RedisCacheStrategy(client),  # type: ignore[arg-type]
    )
    g.request("GET", "/x")
    assert client.closed == 0

    g_close = GitHub(
        transport=httpx.MockTransport(handler),
        cache_strategy=RedisCacheStrategy(client, keep_unclosed=False),  # type: ignore[arg-type]
    )
    g_close.request("GET", "/x")
    assert client.closed == 1


@pytest.mark.anyio
async def test_async_redis_cache_strategy_keep_unclosed():
    class DummyAsyncRedis:
        def __init__(self) -> None:
            self.closed = 0

        async def zrangebyscore(self, *args, **kwargs):
            return []

        async def set(self, *args, **kwargs):
            return True

        async def aclose(self) -> None:
            self.closed += 1

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Cache-Control": "no-store"}, json={})

    client = DummyAsyncRedis()
    g = GitHub(
        async_transport=httpx.MockTransport(handler),
        cache_strategy=AsyncRedisCacheStrategy(client),  # type: ignore[arg-type]
    )
    await g.arequest("GET", "/x")
    assert client.closed == 0

    g_close = GitHub(
        async_transport=httpx.MockTransport(handler),
        cache_strategy=AsyncRedisCacheStrategy(client, keep_unclosed=False),  # type: ignore[arg-type]
    )
    await g_close.arequest("GET", "/x")
    assert client.closed == 1
