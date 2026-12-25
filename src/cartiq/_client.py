"""The sync and async CartIQ clients."""

from __future__ import annotations

import asyncio
import inspect
import os
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from types import EllipsisType, TracebackType
from typing import Any
from urllib.parse import quote

import httpx

from ._errors import CartIQError, error_from_response
from ._options import QueryValue, RequestOptions
from ._tools import AsyncTools, SyncTools
from ._version import __version__

DEFAULT_BASE_URL = "https://serve.cartiq.net"
DEFAULT_MARKET = "sg"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_RETRY_DELAY = 60.0

_BACKOFF_BASE = 0.5
_BACKOFF_CAP = 8.0
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Indirections so tests can replace the clock and waits.
_clock: Callable[[], float] = time.perf_counter
_sleep: Callable[[float], None] = time.sleep
_async_sleep: Callable[[float], Any] = asyncio.sleep


@dataclass(frozen=True)
class RateLimit:
    """The answering replica's rate window, from ``x-ratelimit-*`` headers."""

    limit: int
    remaining: int


@dataclass(frozen=True)
class ResponseInfo:
    """Metadata about one HTTP exchange, passed to ``on_response``."""

    tool: str
    market: str
    url: str
    status: int
    request_id: str | None
    """``x-request-id``; quote it when reporting a problem."""
    rate_limit: RateLimit | None
    attempt: int
    """0 for the first try, 1 for the first retry, ..."""
    elapsed: float = 0.0
    """Duration of this HTTP attempt in seconds."""


@dataclass(frozen=True)
class _Config:
    api_key: str | None
    market: str
    base_url: str
    timeout: float | None
    max_retries: int
    max_retry_delay: float
    headers: Mapping[str, str]
    on_response: Callable[[ResponseInfo], Awaitable[None] | None] | None


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value or None


def _check_max_retry_delay(value: float) -> None:
    if value < 0:
        raise ValueError("max_retry_delay must be >= 0")


def _reject_async_on_response(on_response: object) -> None:
    if inspect.iscoroutinefunction(on_response):
        raise TypeError("CartIQ on_response must be synchronous; use AsyncCartIQ for async hooks")


def _config(
    *,
    api_key: str | None,
    market: str | None,
    base_url: str | None,
    timeout: float | None,
    max_retries: int,
    max_retry_delay: float,
    headers: Mapping[str, str] | None,
    on_response: Callable[[ResponseInfo], Awaitable[None] | None] | None,
) -> _Config:
    _check_max_retry_delay(max_retry_delay)
    return _Config(
        api_key=api_key if api_key is not None else _env("CARTIQ_API_KEY"),
        market=market or _env("CARTIQ_MARKET") or DEFAULT_MARKET,
        base_url=(base_url or _env("CARTIQ_API_URL") or DEFAULT_BASE_URL).rstrip("/"),
        timeout=timeout,
        max_retries=max(0, max_retries),
        max_retry_delay=max_retry_delay,
        headers=dict(headers or {}),
        on_response=on_response,
    )


def _merge_headers(
    current: Mapping[str, str], updates: Mapping[str, str | None] | EllipsisType
) -> Mapping[str, str]:
    if isinstance(updates, EllipsisType):
        return current
    merged = httpx.Headers(current)
    for name, value in updates.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value
    return dict(merged)


def _scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def encode_params(params: Mapping[str, QueryValue | None] | None) -> list[tuple[str, str]]:
    """Serialize query parameters. Sequences become repeated keys; ``None`` is dropped."""
    out: list[tuple[str, str]] = []
    for key, value in (params or {}).items():
        if value is None:
            continue
        if isinstance(value, Sequence) and not isinstance(value, str | bytes):
            out.extend((key, _scalar(item)) for item in value)
        else:
            out.append((key, _scalar(value)))
    return out


class _Base:
    _config: _Config

    @property
    def jurisdiction(self) -> str:
        """The market (jurisdiction) this client calls."""
        return self._config.market

    @property
    def base_url(self) -> str:
        """The API origin this client calls."""
        return self._config.base_url

    def _url(self, tool: str) -> str:
        market = quote(self._config.market, safe="")
        return f"{self._config.base_url}/markets/{market}/v1/{quote(tool, safe='')}"

    def _headers(self, options: RequestOptions) -> dict[str, str]:
        headers = {"accept": "application/json", "user-agent": f"cartiq-sdk-python/{__version__}"}
        headers.update(self._config.headers)
        if self._config.api_key:
            headers["authorization"] = f"Bearer {self._config.api_key}"
        if "request_id" in options:
            request_id = options["request_id"]
            if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id):
                raise ValueError("request_id must be 1-64 characters from A-Z a-z 0-9 - _ .")
            headers["x-request-id"] = request_id
        return headers

    def _timeout(self, options: RequestOptions) -> float | None:
        return options.get("timeout", self._config.timeout)

    def _max_retries(self, options: RequestOptions) -> int:
        return max(0, options.get("max_retries", self._config.max_retries))

    def _report(
        self, tool: str, response: httpx.Response, attempt: int, elapsed: float = 0.0
    ) -> Awaitable[None] | None:
        hook = self._config.on_response
        if hook is None:
            return None
        # Already-buffered responses from custom transports may have no HTTPX timing.
        with suppress(RuntimeError):
            elapsed = response.elapsed.total_seconds()
        limit = _int_header(response.headers, "x-ratelimit-limit")
        remaining = _int_header(response.headers, "x-ratelimit-remaining")
        return hook(
            ResponseInfo(
                tool=tool,
                market=self._config.market,
                url=str(response.request.url),
                status=response.status_code,
                request_id=response.headers.get("x-request-id"),
                rate_limit=(
                    RateLimit(limit, remaining)
                    if limit is not None and remaining is not None
                    else None
                ),
                attempt=attempt,
                elapsed=elapsed,
            )
        )

    def _retry_delay(self, error: CartIQError, attempt: int) -> float | None:
        """Seconds to wait before the next try, or ``None`` to give up now."""
        cap = self._config.max_retry_delay
        if error.retry == "after_header" and error.retry_after is not None:
            return None if error.retry_after > cap else error.retry_after
        base = min(_BACKOFF_CAP, _BACKOFF_BASE * 2.0**attempt)
        return min(cap, base / 2 + random.random() * (base / 2))

    @staticmethod
    def _parse(response: httpx.Response) -> Any:
        if not response.is_success:
            raise error_from_response(response.status_code, response.headers, response.text)
        try:
            return response.json()
        except ValueError:
            raise CartIQError(
                "unexpected_response",
                f"HTTP {response.status_code} with a body that is not JSON",
                status=response.status_code,
                retry="never",
                request_id=response.headers.get("x-request-id"),
                body=response.text,
            ) from None


def _int_header(headers: httpx.Headers, name: str) -> int | None:
    value = headers.get(name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _transport_error(exc: httpx.TransportError, timeout: float | None) -> CartIQError:
    if isinstance(exc, httpx.TimeoutException):
        return CartIQError(
            "client_timeout",
            f"No response within {timeout} s",
            status=0,
            retry="backoff",
        )
    return CartIQError(
        "connection_error",
        f"Request failed: {exc}",
        status=0,
        retry="backoff",
    )


class CartIQ(_Base, SyncTools):
    """Client for the CartIQ market API.

    One method per tool; each call is ``GET /markets/{market}/v1/<tool>``::

        from cartiq import CartIQ

        with CartIQ() as cartiq:  # reads CARTIQ_API_KEY
            result = cartiq.search("usb-c charger", limit=5)

    Args:
        api_key: Defaults to the ``CARTIQ_API_KEY`` environment variable.
        market: Market (jurisdiction) id such as ``sg`` or ``us``. Defaults to
            ``CARTIQ_MARKET``, then ``sg``.
        base_url: API origin. Defaults to ``CARTIQ_API_URL``, then ``https://serve.cartiq.net``.
        timeout: Seconds per attempt. ``None`` disables it.
        max_retries: Automatic retries for ``backoff`` and ``after_header`` refusals.
        max_retry_delay: Longest wait, in seconds, before a retry. A ``retry-after`` longer than
            this is not waited for: the error is raised with ``retry_after`` set.
        headers: Extra headers sent with every request.
        http_client: An ``httpx.Client`` to send requests with. The caller keeps ownership: it is
            not closed by :meth:`close`.
        on_response: Called with a :class:`ResponseInfo` after every HTTP response.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        market: str | None = None,
        base_url: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_delay: float = DEFAULT_MAX_RETRY_DELAY,
        headers: Mapping[str, str] | None = None,
        http_client: httpx.Client | None = None,
        on_response: Callable[[ResponseInfo], None] | None = None,
    ) -> None:
        _reject_async_on_response(on_response)
        self._config = _config(
            api_key=api_key,
            market=market,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_delay=max_retry_delay,
            headers=headers,
            on_response=on_response,
        )
        self._owns_client = http_client is None
        self._client = http_client if http_client is not None else httpx.Client()

    @classmethod
    def _from(cls, config: _Config, client: httpx.Client) -> CartIQ:
        new = cls.__new__(cls)
        new._config = config
        new._client = client
        new._owns_client = False
        return new

    def market(self, jurisdiction: str) -> CartIQ:
        """A client with the same settings and connection pool, scoped to another market."""
        return self._from(replace(self._config, market=jurisdiction), self._client)

    def with_options(
        self,
        *,
        timeout: float | EllipsisType | None = ...,
        max_retries: int | None = None,
        max_retry_delay: float | None = None,
        headers: Mapping[str, str | None] | EllipsisType = ...,
        on_response: Callable[[ResponseInfo], None] | EllipsisType | None = ...,
    ) -> CartIQ:
        """A client sharing this one's connection pool with some settings changed.

        Arguments left out keep their current value; ``timeout=None`` disables the timeout.
        Headers merge over existing values; ``None`` removes a header. ``on_response=None``
        disables the hook for this copy.
        """
        c = self._config
        if max_retry_delay is not None:
            _check_max_retry_delay(max_retry_delay)
        if not isinstance(on_response, EllipsisType):
            _reject_async_on_response(on_response)
        return self._from(
            replace(
                c,
                timeout=c.timeout if isinstance(timeout, EllipsisType) else timeout,
                headers=_merge_headers(c.headers, headers),
                on_response=c.on_response if isinstance(on_response, EllipsisType) else on_response,
                max_retries=c.max_retries if max_retries is None else max(0, max_retries),
                max_retry_delay=c.max_retry_delay if max_retry_delay is None else max_retry_delay,
            ),
            self._client,
        )

    def request(
        self,
        tool: str,
        params: Mapping[str, QueryValue | None] | None = None,
        request_options: RequestOptions | None = None,
    ) -> Any:
        """Call any tool by name; for a tool newer than this SDK."""
        return self._request(tool, params, request_options)

    def _request(
        self,
        tool: str,
        params: Mapping[str, QueryValue | None] | None,
        request_options: RequestOptions | None,
    ) -> Any:
        options: RequestOptions = request_options or {}
        url = self._url(tool)
        query = encode_params(params)
        headers = self._headers(options)
        timeout = self._timeout(options)
        max_retries = self._max_retries(options)
        attempt = 0
        while True:
            try:
                try:
                    started = _clock()
                    response = self._client.get(
                        url, params=tuple(query), headers=headers, timeout=timeout
                    )
                except httpx.TransportError as exc:
                    raise _transport_error(exc, timeout) from exc
                self._report(tool, response, attempt, _clock() - started)
                return self._parse(response)
            except CartIQError as error:
                if attempt >= max_retries or not error.retryable:
                    raise
                delay = self._retry_delay(error, attempt)
                if delay is None:
                    raise
            _sleep(delay)
            attempt += 1

    def close(self) -> None:
        """Close the connection pool, if this client created it."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> CartIQ:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class AsyncCartIQ(_Base, AsyncTools):
    """Asyncio client for the CartIQ market API, with the same surface as :class:`CartIQ`::

        from cartiq import AsyncCartIQ

        async with AsyncCartIQ() as cartiq:
            result = await cartiq.search("usb-c charger", limit=5)

    Takes the same arguments as :class:`CartIQ`, with an ``httpx.AsyncClient`` as
    ``http_client``.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        market: str | None = None,
        base_url: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_delay: float = DEFAULT_MAX_RETRY_DELAY,
        headers: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
        on_response: Callable[[ResponseInfo], Awaitable[None] | None] | None = None,
    ) -> None:
        self._config = _config(
            api_key=api_key,
            market=market,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_delay=max_retry_delay,
            headers=headers,
            on_response=on_response,
        )
        self._owns_client = http_client is None
        self._client = http_client if http_client is not None else httpx.AsyncClient()

    @classmethod
    def _from(cls, config: _Config, client: httpx.AsyncClient) -> AsyncCartIQ:
        new = cls.__new__(cls)
        new._config = config
        new._client = client
        new._owns_client = False
        return new

    def market(self, jurisdiction: str) -> AsyncCartIQ:
        """A client with the same settings and connection pool, scoped to another market."""
        return self._from(replace(self._config, market=jurisdiction), self._client)

    def with_options(
        self,
        *,
        timeout: float | EllipsisType | None = ...,
        max_retries: int | None = None,
        max_retry_delay: float | None = None,
        headers: Mapping[str, str | None] | EllipsisType = ...,
        on_response: Callable[[ResponseInfo], Awaitable[None] | None] | EllipsisType | None = ...,
    ) -> AsyncCartIQ:
        """A client sharing this one's connection pool with some settings changed.

        Arguments left out keep their current value; ``timeout=None`` disables the timeout.
        Headers merge over existing values; ``None`` removes a header. ``on_response=None``
        disables the hook for this copy.
        """
        c = self._config
        if max_retry_delay is not None:
            _check_max_retry_delay(max_retry_delay)
        return self._from(
            replace(
                c,
                timeout=c.timeout if isinstance(timeout, EllipsisType) else timeout,
                headers=_merge_headers(c.headers, headers),
                on_response=c.on_response if isinstance(on_response, EllipsisType) else on_response,
                max_retries=c.max_retries if max_retries is None else max(0, max_retries),
                max_retry_delay=c.max_retry_delay if max_retry_delay is None else max_retry_delay,
            ),
            self._client,
        )

    async def request(
        self,
        tool: str,
        params: Mapping[str, QueryValue | None] | None = None,
        request_options: RequestOptions | None = None,
    ) -> Any:
        """Call any tool by name; for a tool newer than this SDK."""
        return await self._request(tool, params, request_options)

    async def _request(
        self,
        tool: str,
        params: Mapping[str, QueryValue | None] | None,
        request_options: RequestOptions | None,
    ) -> Any:
        options: RequestOptions = request_options or {}
        url = self._url(tool)
        query = encode_params(params)
        headers = self._headers(options)
        timeout = self._timeout(options)
        max_retries = self._max_retries(options)
        attempt = 0
        while True:
            try:
                try:
                    started = _clock()
                    response = await self._client.get(
                        url, params=tuple(query), headers=headers, timeout=timeout
                    )
                except httpx.TransportError as exc:
                    raise _transport_error(exc, timeout) from exc
                reported = self._report(tool, response, attempt, _clock() - started)
                if inspect.isawaitable(reported):
                    await reported
                return self._parse(response)
            except CartIQError as error:
                if attempt >= max_retries or not error.retryable:
                    raise
                delay = self._retry_delay(error, attempt)
                if delay is None:
                    raise
            await _async_sleep(delay)
            attempt += 1

    async def aclose(self) -> None:
        """Close the connection pool, if this client created it."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> AsyncCartIQ:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MARKET",
    "AsyncCartIQ",
    "CartIQ",
    "RateLimit",
    "ResponseInfo",
    "encode_params",
]
