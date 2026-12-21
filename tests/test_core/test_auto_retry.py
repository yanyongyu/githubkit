import anyio
import pytest

from githubkit import GitHub
from githubkit._httpx import httpx


def make_handler(headers: dict[str, str]):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers=headers, json={"message": "limit"})
        return httpx.Response(200, json={"ok": True})

    return handler


# retry-after: 0 and an x-ratelimit-reset that is already in the past both
# produce a zero delay, which must not fall back to the 60 second default
ZERO_DELAY_HEADERS = [
    {"retry-after": "0"},
    {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"},
]


@pytest.mark.parametrize("headers", ZERO_DELAY_HEADERS)
def test_sync_retry_after_zero(monkeypatch: pytest.MonkeyPatch, headers):
    slept: list[float] = []
    monkeypatch.setattr("githubkit.core.time.sleep", slept.append)

    g = GitHub(transport=httpx.MockTransport(make_handler(headers)))
    assert g.request("GET", "/x").json() == {"ok": True}
    assert slept == [0]


def test_sync_retry_after_positive(monkeypatch: pytest.MonkeyPatch):
    slept: list[float] = []
    monkeypatch.setattr("githubkit.core.time.sleep", slept.append)

    g = GitHub(transport=httpx.MockTransport(make_handler({"retry-after": "2"})))
    assert g.request("GET", "/x").json() == {"ok": True}
    assert slept == [2]


@pytest.mark.anyio
@pytest.mark.parametrize("headers", ZERO_DELAY_HEADERS)
async def test_async_retry_after_zero(monkeypatch: pytest.MonkeyPatch, headers):
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(anyio, "sleep", fake_sleep)

    g = GitHub(async_transport=httpx.MockTransport(make_handler(headers)))
    resp = await g.arequest("GET", "/x")
    assert resp.json() == {"ok": True}
    assert slept == [0]
