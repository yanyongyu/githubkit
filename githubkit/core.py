from collections.abc import AsyncGenerator, Generator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import time
from types import TracebackType
from typing import TYPE_CHECKING, Any, Generic, TypeVar, overload
from typing_extensions import TypeForm

import anyio

from githubkit._httpx import httpx

from .auth import BaseAuthStrategy, TokenAuthStrategy, UnauthAuthStrategy
from .cache import BaseCacheStrategy
from .compat import to_jsonable_python
from .config import Config, get_config
from .exception import (
    GitHubException,
    PrimaryRateLimitExceeded,
    RequestError,
    RequestFailed,
    RequestTimeout,
    SecondaryRateLimitExceeded,
)
from .hishel import (
    AsyncCacheClient,
    AsyncForceRefreshStorage,
    ForceRefreshStorage,
    SyncCacheClient,
)
from .response import Response
from .throttling import BaseThrottler
from .typing import (
    ContentTypes,
    CookieTypes,
    EventHookTypes,
    HeaderTypes,
    ProxyTypes,
    QueryParamTypes,
    RequestFiles,
    RetryDecisionFunc,
    UnsetType,
    URLTypes,
)
from .utils import UNSET

if TYPE_CHECKING:
    import ssl

T = TypeVar("T")
A = TypeVar("A", bound="BaseAuthStrategy")
AS = TypeVar("AS", bound="BaseAuthStrategy")


class GitHubCore(Generic[A]):
    # none auth with config
    @overload
    def __init__(
        self: "GitHubCore[UnauthAuthStrategy]",
        auth: None = None,
        *,
        config: Config,
    ): ...

    # token auth with config
    @overload
    def __init__(
        self: "GitHubCore[TokenAuthStrategy]",
        auth: str,
        *,
        config: Config,
    ): ...

    # other auth strategies with config
    @overload
    def __init__(
        self: "GitHubCore[AS]",
        auth: AS,
        *,
        config: Config,
    ): ...

    # none auth without config
    @overload
    def __init__(
        self: "GitHubCore[UnauthAuthStrategy]",
        auth: None = None,
        *,
        base_url: str | httpx.URL | None = None,
        accept_format: str | None = None,
        previews: Sequence[str] | None = None,
        user_agent: str | None = None,
        follow_redirects: bool = True,
        timeout: float | httpx.Timeout | None = None,
        ssl_verify: "bool | ssl.SSLContext" = ...,
        trust_env: bool = True,
        proxy: ProxyTypes | None = None,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
        event_hooks: EventHookTypes | None = None,
        async_event_hooks: EventHookTypes | None = None,
        cache_strategy: BaseCacheStrategy | None = None,
        http_cache: bool = True,
        throttler: BaseThrottler | None = None,
        auto_retry: bool | RetryDecisionFunc = True,
        rest_api_validate_body: bool = True,
    ): ...

    # token auth without config
    @overload
    def __init__(
        self: "GitHubCore[TokenAuthStrategy]",
        auth: str,
        *,
        base_url: str | httpx.URL | None = None,
        accept_format: str | None = None,
        previews: Sequence[str] | None = None,
        user_agent: str | None = None,
        follow_redirects: bool = True,
        timeout: float | httpx.Timeout | None = None,
        ssl_verify: "bool | ssl.SSLContext" = ...,
        trust_env: bool = True,
        proxy: ProxyTypes | None = None,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
        event_hooks: EventHookTypes | None = None,
        async_event_hooks: EventHookTypes | None = None,
        cache_strategy: BaseCacheStrategy | None = None,
        http_cache: bool = True,
        throttler: BaseThrottler | None = None,
        auto_retry: bool | RetryDecisionFunc = True,
        rest_api_validate_body: bool = True,
    ): ...

    # other auth strategies without config
    @overload
    def __init__(
        self: "GitHubCore[AS]",
        auth: AS,
        *,
        base_url: str | httpx.URL | None = None,
        accept_format: str | None = None,
        previews: Sequence[str] | None = None,
        user_agent: str | None = None,
        follow_redirects: bool = True,
        timeout: float | httpx.Timeout | None = None,
        ssl_verify: "bool | ssl.SSLContext" = ...,
        trust_env: bool = True,
        proxy: ProxyTypes | None = None,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
        event_hooks: EventHookTypes | None = None,
        async_event_hooks: EventHookTypes | None = None,
        cache_strategy: BaseCacheStrategy | None = None,
        http_cache: bool = True,
        throttler: BaseThrottler | None = None,
        auto_retry: bool | RetryDecisionFunc = True,
        rest_api_validate_body: bool = True,
    ): ...

    def __init__(
        self,
        auth: A | str | None = None,
        *,
        config: Config | None = None,
        base_url: str | httpx.URL | None = None,
        accept_format: str | None = None,
        previews: Sequence[str] | None = None,
        user_agent: str | None = None,
        follow_redirects: bool = True,
        timeout: float | httpx.Timeout | None = None,
        ssl_verify: "bool | ssl.SSLContext" = True,
        trust_env: bool = True,
        proxy: ProxyTypes | None = None,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
        event_hooks: EventHookTypes | None = None,
        async_event_hooks: EventHookTypes | None = None,
        cache_strategy: BaseCacheStrategy | None = None,
        http_cache: bool = True,
        throttler: BaseThrottler | None = None,
        auto_retry: bool | RetryDecisionFunc = True,
        rest_api_validate_body: bool = True,
    ):
        auth = auth or UnauthAuthStrategy()  # type: ignore
        self.auth: A = (  # type: ignore
            TokenAuthStrategy(auth) if isinstance(auth, str) else auth
        )

        self.config = config or get_config(
            base_url=base_url,
            accept_format=accept_format,
            previews=previews,
            user_agent=user_agent,
            follow_redirects=follow_redirects,
            timeout=timeout,
            ssl_verify=ssl_verify,
            trust_env=trust_env,
            proxy=proxy,
            transport=transport,
            async_transport=async_transport,
            event_hooks=event_hooks,
            async_event_hooks=async_event_hooks,
            cache_strategy=cache_strategy,
            http_cache=http_cache,
            throttler=throttler,
            auto_retry=auto_retry,
            rest_api_validate_body=rest_api_validate_body,
        )

        self.__sync_client: ContextVar[httpx.Client | None] = ContextVar(
            "sync_client", default=None
        )
        self.__async_client: ContextVar[httpx.AsyncClient | None] = ContextVar(
            "async_client", default=None
        )

    # sync context
    def __enter__(self):
        if self.__sync_client.get() is not None:
            raise RuntimeError("Cannot enter sync context twice")
        self.__sync_client.set(self._create_sync_client())
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        if client := self.__sync_client.get():
            try:
                client.close()
            finally:
                self.__sync_client.set(None)

    # async context
    async def __aenter__(self):
        if self.__async_client.get() is not None:
            raise RuntimeError("Cannot enter async context twice")
        self.__async_client.set(await self._create_async_client())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        if client := self.__async_client.get():
            try:
                await client.aclose()
            finally:
                self.__async_client.set(None)

    def _get_client_defaults(self) -> dict[str, Any]:
        """Get default arguments for creating a httpx client."""

        return {
            "auth": self.auth.get_auth_flow(self),
            "base_url": self.config.base_url,
            "headers": {
                "User-Agent": self.config.user_agent,
                "Accept": self.config.accept,
                # tell hishel to always revalidate the request
                "Cache-Control": "no-cache",
            },
            "timeout": self.config.timeout,
            "follow_redirects": self.config.follow_redirects,
            "verify": self.config.ssl_verify,
            "trust_env": self.config.trust_env,
            "proxy": self.config.proxy,
        }

    def _create_sync_client(self) -> httpx.Client:
        if self.config.http_cache:
            return SyncCacheClient(
                **self._get_client_defaults(),
                transport=self.config.transport,
                event_hooks=self.config.event_hooks,
                storage=self.config.cache_strategy.get_hishel_storage(),
                rfc=self.config.cache_strategy.get_hishel_options(),
            )

        return httpx.Client(
            **self._get_client_defaults(),
            transport=self.config.transport,
            event_hooks=self.config.event_hooks,
        )

    # get or create sync client
    @contextmanager
    def get_sync_client(self) -> Generator[httpx.Client, None, None]:
        if client := self.__sync_client.get():
            yield client
        else:
            client = self._create_sync_client()
            try:
                yield client
            finally:
                client.close()

    async def _create_async_client(self) -> httpx.AsyncClient:
        if self.config.http_cache:
            return AsyncCacheClient(
                **self._get_client_defaults(),
                transport=self.config.async_transport,
                event_hooks=self.config.async_event_hooks,
                storage=await self.config.cache_strategy.get_async_hishel_storage(),
                rfc=self.config.cache_strategy.get_hishel_options(),
            )

        return httpx.AsyncClient(
            **self._get_client_defaults(),
            transport=self.config.async_transport,
            event_hooks=self.config.async_event_hooks,
        )

    # get or create async client
    @asynccontextmanager
    async def get_async_client(self) -> AsyncGenerator[httpx.AsyncClient, None]:
        if client := self.__async_client.get():
            yield client
        else:
            client = await self._create_async_client()
            try:
                yield client
            finally:
                await client.aclose()

    # sync request
    def _request(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
    ) -> httpx.Response:
        with self.get_sync_client() as client:
            # config hishel caching extension if force_refresh is enabled
            extensions = (
                {"caching": {"storage": ForceRefreshStorage(client.storage)}}
                if (
                    force_refresh
                    and isinstance(client, SyncCacheClient)
                    and client.storage is not None
                )
                else None
            )
            request = client.build_request(
                method,
                url,
                params=params,
                content=content,
                data=data,
                files=files,
                json=to_jsonable_python(json),
                headers=headers,
                cookies=cookies,
                extensions=extensions,
            )
            with self.config.throttler.acquire(request):
                try:
                    return client.send(request, stream=stream)
                except httpx.TimeoutException as e:
                    raise RequestTimeout(e) from e
                except Exception as e:
                    raise RequestError(e) from e

    # async request
    async def _arequest(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
    ) -> httpx.Response:
        async with self.get_async_client() as client:
            # config hishel caching extension if force_refresh is enabled
            extensions = (
                {"caching": {"storage": AsyncForceRefreshStorage(client.storage)}}
                if (
                    force_refresh
                    and isinstance(client, AsyncCacheClient)
                    and client.storage is not None
                )
                else None
            )
            request = client.build_request(
                method,
                url,
                params=params,
                content=content,
                data=data,
                files=files,
                json=to_jsonable_python(json),
                headers=headers,
                cookies=cookies,
                extensions=extensions,
            )
            async with self.config.throttler.async_acquire(request):
                try:
                    return await client.send(request, stream=stream)
                except httpx.TimeoutException as e:
                    raise RequestTimeout(e) from e
                except Exception as e:
                    raise RequestError(e) from e

    # check and parse response
    def _check_is_error(self, response: httpx.Response) -> bool:
        """Check if the response is an error."""
        return response.is_error

    @overload
    def _check(
        self,
        response: httpx.Response,
        response_model: TypeForm[T],
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T]: ...

    @overload
    def _check(
        self,
        response: httpx.Response,
        response_model: UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[Any]: ...

    def _check(
        self,
        response: httpx.Response,
        response_model: TypeForm[T] | UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T] | Response[Any]:
        if self._check_is_error(response):
            error_models = error_models or {}
            status_code = str(response.status_code)

            error_model = error_models.get(
                status_code,
                error_models.get(
                    f"{status_code[:-2]}XX", error_models.get("default", UNSET)
                ),
            )
            resp = Response(response, Any if error_model is UNSET else error_model)
        else:
            resp = Response(
                response, Any if response_model is UNSET else response_model
            )

        # only check rate limit when response is 403 or 429
        if response.status_code in (403, 429):
            self._check_rate_limit(resp)

        if self._check_is_error(response):
            raise RequestFailed(resp)
        return resp

    # check rate limit
    def _check_rate_limit(self, response: Response) -> None:
        # check rate limit exceeded
        # https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit
        # https://docs.github.com/en/graphql/overview/rate-limits-and-node-limits-for-the-graphql-api#exceeding-the-rate-limit
        # https://github.com/octokit/plugin-throttling.js/blob/135a0f556752a6c4c0ed3b2798bb58e228cd179a/src/index.ts#L134-L179

        # Secondary rate limits
        # the `retry-after` response header is present
        if "retry-after" in response.headers:
            raise SecondaryRateLimitExceeded(
                response, self._extract_retry_after(response)
            )

        if (
            "x-ratelimit-remaining" in response.headers
            and response.headers["x-ratelimit-remaining"] == "0"
        ):
            retry_after = self._extract_retry_after(response)

            try:
                error = response.json()
            except Exception:
                error = None

            # Secondary rate limits
            # error message indicates that you exceeded a secondary rate limit
            if (
                isinstance(error, dict)
                and "message" in error
                and "secondary rate" in error["message"]
            ):
                raise SecondaryRateLimitExceeded(response, retry_after)

            # Primary rate limits
            raise PrimaryRateLimitExceeded(response, retry_after)

    def _extract_retry_after(self, response: Response) -> timedelta:
        if "retry-after" in response.headers:
            return timedelta(seconds=int(response.headers["retry-after"]))
        elif "x-ratelimit-reset" in response.headers:
            retry_after = datetime.fromtimestamp(
                int(response.headers["x-ratelimit-reset"]), tz=timezone.utc
            ) - datetime.now(tz=timezone.utc)
            return max(retry_after, timedelta())
        else:
            # wait for at least one minute before retrying
            return timedelta(seconds=60)

    # sync request and check
    @overload
    def request(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: TypeForm[T],
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T]: ...

    @overload
    def request(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[Any]: ...

    def request(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: TypeForm[T] | UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T] | Response[Any]:
        """Send a request.

        Response will be checked and the request will be retried if necessary.
        """

        retry_count: int = 0
        while True:
            try:
                raw_resp = self._request(
                    method,
                    url,
                    params=params,
                    content=content,
                    data=data,
                    files=files,
                    json=json,
                    headers=headers,
                    cookies=cookies,
                    stream=stream,
                    force_refresh=force_refresh,
                )
                if self._check_is_error(raw_resp) and stream:
                    # if the response is an error and stream is True,
                    # we need to read the response first
                    raw_resp.read()
                return self._check(raw_resp, response_model, error_models)
            except GitHubException as e:
                if self.config.auto_retry is None:
                    raise
                else:
                    do_retry, retry_after = self.config.auto_retry(e, retry_count)

                if not do_retry:
                    raise

                time.sleep(
                    retry_after.total_seconds() if retry_after is not None else 60
                )
                retry_count += 1

    # async request and check
    @overload
    async def arequest(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: TypeForm[T],
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T]: ...

    @overload
    async def arequest(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[Any]: ...

    async def arequest(
        self,
        method: str,
        url: URLTypes,
        *,
        params: QueryParamTypes | None = None,
        content: ContentTypes | None = None,
        data: dict | None = None,
        files: RequestFiles | None = None,
        json: Any | None = None,
        headers: HeaderTypes | None = None,
        cookies: CookieTypes | None = None,
        stream: bool = False,
        force_refresh: bool = False,
        response_model: TypeForm[T] | UnsetType = UNSET,
        error_models: Mapping[str, Any] | None = None,
    ) -> Response[T] | Response[Any]:
        """Asynchronously send a request.

        Response will be checked and the request will be retried if necessary.
        """

        retry_count: int = 0
        while True:
            try:
                raw_resp = await self._arequest(
                    method,
                    url,
                    params=params,
                    content=content,
                    data=data,
                    files=files,
                    json=json,
                    headers=headers,
                    cookies=cookies,
                    stream=stream,
                    force_refresh=force_refresh,
                )
                if self._check_is_error(raw_resp) and stream:
                    # if the response is an error and stream is True,
                    # we need to read the response first
                    await raw_resp.aread()
                return self._check(raw_resp, response_model, error_models)
            except GitHubException as e:
                if self.config.auto_retry is None:
                    raise
                else:
                    do_retry, retry_after = self.config.auto_retry(e, retry_count)

                if not do_retry:
                    raise

                await anyio.sleep(
                    retry_after.total_seconds() if retry_after is not None else 60
                )
                retry_count += 1
