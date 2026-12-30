from collections.abc import Awaitable, Callable
import re
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    TypedDict,
    TypeVar,
    cast,
    overload,
)
from typing_extensions import ParamSpec, Self

from githubkit._httpx import httpx
from githubkit.response import Response
from githubkit.typing import HeaderTypes
from githubkit.utils import is_async

if TYPE_CHECKING:
    from githubkit_schemas.core import RestVersionSwitcher

CP = ParamSpec("CP")
CT = TypeVar("CT")
RT = TypeVar("RT")
RTS = TypeVar("RTS")

R = Callable[CP, Response[RT]] | Callable[CP, Awaitable[Response[RT]]]

# https://github.com/octokit/plugin-paginate-rest.js/blob/1f44b5469b31ddec9621000e6e1aee63c71ea8bf/src/iterator.ts#L40
NEXT_LINK_PATTERN = r'<([^<>]+)>;\s*rel="next"'


class PaginatorState(TypedDict):
    response: Response[Any]
    next_link: httpx.URL | None
    request_method: str
    response_model: Any


# https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api
# https://github.com/octokit/plugin-paginate-rest.js/blob/1f44b5469b31ddec9621000e6e1aee63c71ea8bf/src/iterator.ts
class Paginator(Generic[RT]):
    """Paginate through the responses of the rest api request."""

    @overload
    def __init__(
        self: "Paginator[RTS]",
        rest: "RestVersionSwitcher",
        request: R[CP, list[RTS]],
        map_func: None = None,
        *args: CP.args,
        **kwargs: CP.kwargs,
    ): ...

    @overload
    def __init__(
        self: "Paginator[RTS]",
        rest: "RestVersionSwitcher",
        request: R[CP, CT],
        map_func: Callable[[Response[CT]], list[RTS]],
        *args: CP.args,
        **kwargs: CP.kwargs,
    ): ...

    def __init__(
        self,
        rest: "RestVersionSwitcher",
        request: R[CP, CT],
        map_func: Callable[[Response[CT]], list[RT]] | None = None,
        *args: CP.args,
        **kwargs: CP.kwargs,
    ):
        self.rest = rest

        self.request = request
        self.args = args
        self.kwargs = kwargs

        self.map_func = map_func

        self._state: PaginatorState | None = None

        self._index: int = 0
        self._cached_data: list[RT] = []

    @property
    def latest_response(self) -> Response[Any] | None:
        """The latest API response of the paginator."""
        return self._state["response"] if self._state is not None else None

    @property
    def finalized(self) -> bool:
        """Whether the paginator is finalized or not."""
        return (self._state["next_link"] is None) if self._state is not None else False

    @property
    def _headers(self) -> HeaderTypes | None:
        return self.kwargs.get("headers")  # type: ignore

    def reset(self) -> None:
        """Reset the paginator to the initial state."""

        self._state = None
        self._index = 0
        self._cached_data = []

    def __next__(self) -> RT:
        while self._index >= len(self._cached_data):
            if self.finalized:
                raise StopIteration

            self._get_next_page()

        current = self._cached_data[self._index]
        self._index += 1
        return current

    def __iter__(self: Self) -> Self:
        if is_async(self.request):
            raise TypeError(f"Request method {self.request} is not an sync function")
        return self

    async def __anext__(self) -> RT:
        while self._index >= len(self._cached_data):
            if self.finalized:
                raise StopAsyncIteration

            await self._aget_next_page()

        current = self._cached_data[self._index]
        self._index += 1
        return current

    def __aiter__(self: Self) -> Self:
        if not is_async(self.request):
            raise TypeError(f"Request method {self.request} is not an async function")
        return self

    def _find_next_link(self, response: Response[Any]) -> httpx.URL | None:
        """Find the next link in the response headers."""
        if links := response.headers.get("link"):
            if match := re.search(NEXT_LINK_PATTERN, links):
                return httpx.URL(match.group(1))
        return None

    def _is_from_cache(self, response: Response[Any]) -> bool:
        caching = response.raw_response.extensions.get("caching")
        return isinstance(caching, dict) and bool(caching.get("from_cache"))

    def _try_get_per_page(self, response: Response[Any]) -> int | None:
        per_page_param = response.raw_request.url.params.get("per_page")
        if per_page_param is None:
            return None
        try:
            per_page = int(per_page_param)
        except ValueError:
            return None
        return per_page if per_page > 0 else None

    def _should_refresh_before_parse(
        self, response: Response[Any], next_link: httpx.URL | None
    ) -> bool:
        """Refresh a cached last page immediately when per_page is unknown."""
        return (
            next_link is None
            and self._is_from_cache(response)
            and self._try_get_per_page(response) is None
        )

    def _should_refresh_after_parse(
        self, response: Response[Any], next_link: httpx.URL | None, data: list[RT]
    ) -> bool:
        """Refresh a cached last page when it is full and may have a new next link.

        GitHub computes page ETags only over the items on that page and omits
        the Link header on authenticated 304 responses.
        """
        if next_link is not None or not self._is_from_cache(response):
            return False
        per_page = self._try_get_per_page(response)
        return per_page is None or len(data) >= per_page

    def _refresh_response(self, response: Response[Any]) -> Response[Any]:
        return cast(
            Response[Any],
            self.rest._github.request(
                response.raw_request.method,
                response.raw_request.url,
                headers=self._headers,  # type: ignore
                response_model=response._data_model,  # type: ignore
                force_refresh=True,
            ),
        )

    async def _arefresh_response(self, response: Response[Any]) -> Response[Any]:
        return cast(
            Response[Any],
            await self.rest._github.arequest(
                response.raw_request.method,
                response.raw_request.url,
                headers=self._headers,  # type: ignore
                response_model=response._data_model,  # type: ignore
                force_refresh=True,
            ),
        )

    def _apply_map_func(self, response: Response[Any]) -> list[RT]:
        if self.map_func is not None:
            result = self.map_func(response)
            if not isinstance(result, list):
                raise TypeError(f"Map function must return a list, got {type(result)}")
        else:
            result = cast(Response[list[RT]], response).parsed_data
            if not isinstance(result, list):
                raise TypeError(f"Response is not a list, got {type(result)}")
        return result

    def _fill_cache_data(self, data: list[RT]) -> None:
        """Fill the cache with the data."""
        self._cached_data = data
        self._index = 0

    def _get_next_page(self) -> None:
        if self._state is None:
            # First request
            response = cast(Response[Any], self.request(*self.args, **self.kwargs))
        else:
            # we request the next page with the same method and response model
            if self._state["next_link"] is None:
                raise RuntimeError("No next page to request")

            response = cast(
                Response[Any],
                self.rest._github.request(
                    self._state["request_method"],
                    self._state["next_link"],
                    headers=self._headers,  # type: ignore
                    response_model=self._state["response_model"],  # type: ignore
                ),
            )

        next_link = self._find_next_link(response)
        if refreshed := self._should_refresh_before_parse(response, next_link):
            response = self._refresh_response(response)
            next_link = self._find_next_link(response)

        data = self._apply_map_func(response)

        if not refreshed and self._should_refresh_after_parse(
            response, next_link, data
        ):
            response = self._refresh_response(response)
            next_link = self._find_next_link(response)
            data = self._apply_map_func(response)

        self._state = PaginatorState(
            response=response,
            next_link=next_link,
            request_method=response.raw_request.method,
            response_model=response._data_model,
        )
        self._fill_cache_data(data)

    async def _aget_next_page(self) -> None:
        if self._state is None:
            # First request
            response = cast(
                Response[Any],
                await self.request(*self.args, **self.kwargs),  # type: ignore
            )
        else:
            # we request the next page with the same method and response model
            if self._state["next_link"] is None:
                raise RuntimeError("No next page to request")

            response = cast(
                Response[Any],
                await self.rest._github.arequest(
                    self._state["request_method"],
                    self._state["next_link"],
                    headers=self._headers,  # type: ignore
                    response_model=self._state["response_model"],  # type: ignore
                ),
            )

        next_link = self._find_next_link(response)
        if refreshed := self._should_refresh_before_parse(response, next_link):
            response = await self._arefresh_response(response)
            next_link = self._find_next_link(response)

        data = self._apply_map_func(response)

        if not refreshed and self._should_refresh_after_parse(
            response, next_link, data
        ):
            response = await self._arefresh_response(response)
            next_link = self._find_next_link(response)
            data = self._apply_map_func(response)

        self._state = PaginatorState(
            response=response,
            next_link=next_link,
            request_method=response.raw_request.method,
            response_model=response._data_model,
        )
        self._fill_cache_data(data)
