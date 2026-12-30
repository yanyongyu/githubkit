from typing import Any

import pytest

from githubkit import GitHub
from githubkit._httpx import httpx
from githubkit.cache.mem_cache import MemCacheStrategy


def _make_github_paginated_handler(
    items: list[dict[str, Any]],
    *,
    cursor_mode: bool = False,
):
    """Simulate GitHub REST pagination with per-page ETags and Link-less 304s."""
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    requests_log: list[tuple[str, str | None, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        per_page = int(request.url.params.get("per_page", "30"))
        if cursor_mode:
            after = request.url.params.get("after")
            start = int(after.removeprefix("cursor_")) if after else 0
        else:
            page = int(request.url.params.get("page", "1"))
            start = (page - 1) * per_page

        page_items = items[start : start + per_page]
        has_next = start + per_page < len(items)
        # GitHub's ETag depends only on the items on this page, not later pages
        etag = f'"etag-{[item["id"] for item in page_items]}"'

        inm = request.headers.get("if-none-match")
        if inm == etag:
            # Authenticated GitHub 304 responses omit the Link header
            requests_log.append((str(request.url), inm, 304))
            return httpx.Response(
                304,
                headers={
                    "ETag": etag,
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )

        headers = {
            "ETag": etag,
            "Date": fixed_date,
            "Cache-Control": "private, max-age=60",
        }
        if has_next:
            if cursor_mode:
                next_url = request.url.copy_set_param(
                    "after", f"cursor_{start + per_page}"
                )
            else:
                page = int(request.url.params.get("page", "1"))
                next_url = request.url.copy_set_param("page", str(page + 1))
            headers["Link"] = f'<{next_url}>; rel="next"'

        requests_log.append((str(request.url), inm, 200))
        return httpx.Response(200, headers=headers, json=page_items)

    return handler, requests_log


def test_paginate_sees_new_page_after_cached_full_last_page():
    items = [{"id": i} for i in range(1, 6)]  # 5 items = exactly 1 full page
    handler, log = _make_github_paginated_handler(items)
    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        def list_items(*, per_page: int = 5):
            return g.request("GET", "/items", params={"per_page": per_page})

        # 1st paginate: caches full page 1 without Link header
        first = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in first] == [1, 2, 3, 4, 5]
        assert len(log) == 1

        # 6th item begins page 2; page 1 ETag is unchanged
        items.append({"id": 6})

        # 2nd paginate: detects cached full page 1 without next link, refreshes it,
        # receives updated Link header, updates cache, and fetches page 2
        second = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in second] == [1, 2, 3, 4, 5, 6]

        # 3rd paginate: page 1 has Link in cache (304), page 2 is not full (304)
        # -> zero extra 200 requests!
        log.clear()
        third = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in third] == [1, 2, 3, 4, 5, 6]
        assert [status for _, _, status in log] == [304, 304]

        # Fill page 2 (items 7..10) then add item 11 on page 3
        items.extend({"id": i} for i in range(7, 11))
        fourth = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in fourth] == list(range(1, 11))

        items.append({"id": 11})
        fifth = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in fifth] == list(range(1, 12))
    finally:
        cache.cleanup()


@pytest.mark.anyio
async def test_async_paginate_sees_new_page_after_cached_full_last_page():
    items = [{"id": i} for i in range(1, 6)]
    handler, log = _make_github_paginated_handler(items)
    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", async_transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        async def alist_items(*, per_page: int = 5):
            return await g.arequest("GET", "/items", params={"per_page": per_page})

        first = [x async for x in g.rest.paginate(alist_items, per_page=5)]
        assert [x["id"] for x in first] == [1, 2, 3, 4, 5]

        items.append({"id": 6})
        second = [x async for x in g.rest.paginate(alist_items, per_page=5)]
        assert [x["id"] for x in second] == [1, 2, 3, 4, 5, 6]

        log.clear()
        third = [x async for x in g.rest.paginate(alist_items, per_page=5)]
        assert [x["id"] for x in third] == [1, 2, 3, 4, 5, 6]
        assert [status for _, _, status in log] == [304, 304]
    finally:
        await cache.acleanup()


def test_paginate_cursor_based_sees_new_page_after_cached_full_last_page():
    items = [{"id": i} for i in range(1, 6)]
    handler, log = _make_github_paginated_handler(items, cursor_mode=True)
    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        def list_items(*, per_page: int = 5):
            return g.request("GET", "/cursor-items", params={"per_page": per_page})

        first = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in first] == [1, 2, 3, 4, 5]

        items.append({"id": 6})
        second = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in second] == [1, 2, 3, 4, 5, 6]

        log.clear()
        third = list(g.rest.paginate(list_items, per_page=5))
        assert [x["id"] for x in third] == [1, 2, 3, 4, 5, 6]
        assert [status for _, _, status in log] == [304, 304]
    finally:
        cache.cleanup()


def test_paginate_non_full_and_empty_cached_pages_do_not_force_refresh():
    items = [{"id": i} for i in range(1, 5)]  # 4 items < per_page=5
    handler, log = _make_github_paginated_handler(items)
    empty_handler, empty_log = _make_github_paginated_handler([])
    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        def list_items(*, per_page: int = 5):
            return g.request("GET", "/items", params={"per_page": per_page})

        assert len(list(g.rest.paginate(list_items, per_page=5))) == 4
        log.clear()
        assert len(list(g.rest.paginate(list_items, per_page=5))) == 4
        # Non-full page stays pure 304 with no extra refresh
        assert [status for _, _, status in log] == [304]

        g_empty = GitHub(
            "token", transport=httpx.MockTransport(empty_handler), cache_strategy=cache
        )

        def list_empty(*, per_page: int = 5):
            return g_empty.request("GET", "/empty-items", params={"per_page": per_page})

        assert list(g_empty.rest.paginate(list_empty, per_page=5)) == []
        empty_log.clear()
        assert list(g_empty.rest.paginate(list_empty, per_page=5)) == []
        assert [status for _, _, status in empty_log] == [304]
    finally:
        cache.cleanup()


def test_paginate_with_map_func_wrapped_response():
    # Wrapped object response (e.g. Search API {"total_count": ..., "items": [...]})
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    items = [{"id": i} for i in range(1, 6)]
    log: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        per_page = int(request.url.params.get("per_page", "5"))
        page = int(request.url.params.get("page", "1"))
        start = (page - 1) * per_page
        page_items = items[start : start + per_page]
        has_next = start + per_page < len(items)
        etag = f'"etag-{[item["id"] for item in page_items]}"'

        if request.headers.get("if-none-match") == etag:
            log.append(304)
            return httpx.Response(
                304,
                headers={
                    "ETag": etag,
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )

        headers = {
            "ETag": etag,
            "Date": fixed_date,
            "Cache-Control": "private, max-age=60",
        }
        if has_next:
            next_url = request.url.copy_set_param("page", str(page + 1))
            headers["Link"] = f'<{next_url}>; rel="next"'
        log.append(200)
        return httpx.Response(
            200,
            headers=headers,
            json={"total_count": len(items), "items": page_items},
        )

    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        def search_items(*, per_page: int = 5):
            return g.request("GET", "/search", params={"per_page": per_page})

        first = list(
            g.rest.paginate(search_items, lambda r: r.json()["items"], per_page=5)
        )
        assert [x["id"] for x in first] == [1, 2, 3, 4, 5]

        items.append({"id": 6})
        second = list(
            g.rest.paginate(search_items, lambda r: r.json()["items"], per_page=5)
        )
        assert [x["id"] for x in second] == [1, 2, 3, 4, 5, 6]

        # Page 1 has Link in cache (304), page 2 has 1 < 5 items (304, no refresh)
        log.clear()
        third = list(
            g.rest.paginate(search_items, lambda r: r.json()["items"], per_page=5)
        )
        assert [x["id"] for x in third] == [1, 2, 3, 4, 5, 6]
        assert log == [304, 304]
    finally:
        cache.cleanup()


def test_paginate_without_per_page_param_refreshes_conservatively():
    # Simulate an endpoint whose server-side default page size is 2 (< 30)
    # and where the caller did not pass per_page in query params.
    fixed_date = "Wed, 30 Dec 2026 03:00:00 GMT"
    items = [{"id": 1}, {"id": 2}]
    log: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        start = (page - 1) * 2
        page_items = items[start : start + 2]
        has_next = start + 2 < len(items)
        etag = f'"etag-{[item["id"] for item in page_items]}"'

        if request.headers.get("if-none-match") == etag:
            log.append(304)
            return httpx.Response(
                304,
                headers={
                    "ETag": etag,
                    "Date": fixed_date,
                    "Cache-Control": "private, max-age=60",
                },
            )

        headers = {
            "ETag": etag,
            "Date": fixed_date,
            "Cache-Control": "private, max-age=60",
        }
        if has_next:
            next_url = request.url.copy_set_param("page", str(page + 1))
            headers["Link"] = f'<{next_url}>; rel="next"'
        log.append(200)
        return httpx.Response(200, headers=headers, json=page_items)

    cache = MemCacheStrategy()
    try:
        g = GitHub(
            "token", transport=httpx.MockTransport(handler), cache_strategy=cache
        )

        def list_items():
            return g.request("GET", "/small-default-items")

        first = list(g.rest.paginate(list_items))
        assert [x["id"] for x in first] == [1, 2]

        items.append({"id": 3})
        log.clear()
        second = list(g.rest.paginate(list_items))
        assert [x["id"] for x in second] == [1, 2, 3]
        # Page 1 hit 304 -> per_page is None -> refreshed (200) -> fetched page 2 (200)
        assert log == [304, 200, 200]
    finally:
        cache.cleanup()
