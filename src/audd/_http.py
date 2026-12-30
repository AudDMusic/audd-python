"""HTTP transport. Sync (HTTPClient) and async (AsyncHTTPClient) wrappers around httpx."""
from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx

from audd._user_agent import user_agent

DEFAULT_TIMEOUTS = httpx.Timeout(connect=30.0, read=60.0, write=60.0, pool=30.0)
ENTERPRISE_TIMEOUTS = httpx.Timeout(connect=30.0, read=3600.0, write=3600.0, pool=30.0)


@dataclass(frozen=True)
class HTTPResponse:
    json_body: Any  # parsed JSON body, or None on parse failure
    http_status: int
    request_id: str | None  # x-request-id header, if present
    raw_text: str  # original response body text (for AudDSerializationError diagnostics)
    content: bytes = b""  # the body of a file, see post_for_file
    content_type: str = ""  # without parameters, in lower case
    content_disposition: str = ""


class HiddenToken(str):
    """The API token, with a repr that doesn't show it. Tools that print the variables of a
    failed call (Loguru, Sentry, ``traceback`` with ``capture_locals=True``) use the repr.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "'<hidden>'"


def _request_id(headers: Mapping[str, str]) -> str | None:
    return headers.get("x-request-id") or headers.get("X-Request-ID")


def _done(r: httpx.Response) -> httpx.Response:
    """A response that has been read, without its stream.

    httpx's stream refers back to the response, and the response to the request with the
    file. So the file would stay in memory until Python looks for reference cycles.
    """
    r.stream = httpx.ByteStream(b"")
    return r


class HTTPClient:
    def __init__(
        self,
        api_token: str,
        *,
        timeouts: httpx.Timeout | None = None,
        httpx_client: httpx.Client | None = None,
    ) -> None:
        self._token_lock = threading.Lock()
        self._api_token = api_token
        self._owned = httpx_client is None
        self._client = httpx_client or httpx.Client(
            timeout=timeouts if timeouts is not None else DEFAULT_TIMEOUTS,
            headers={"User-Agent": user_agent()},
        )
        # Endpoint-specific timeouts (e.g. the enterprise 1-hour read timeout)
        # must also apply when the caller injects their own httpx client —
        # send them per-request in that case, since the injected client's own
        # defaults don't know about them.
        self._per_request_timeout = timeouts if not self._owned else None
        if not self._owned and "User-Agent" not in self._client.headers:
            self._client.headers["User-Agent"] = user_agent()

    def set_api_token(self, new_token: str) -> None:
        """Atomically swap the token used for subsequent requests."""
        with self._token_lock:
            self._api_token = new_token

    def _current_token(self) -> HiddenToken:
        with self._token_lock:
            return HiddenToken(self._api_token)

    def post_form(
        self,
        url: str,
        data: dict[str, Any],
        *,
        timeout: httpx.Timeout | None = None,
        files: Mapping[str, Any] | None = None,
    ) -> HTTPResponse:
        """POST multipart/form-data with api_token always included."""
        full_data = dict(data)
        full_data["api_token"] = self._current_token()
        kwargs: dict[str, Any] = {}
        effective_timeout = timeout if timeout is not None else self._per_request_timeout
        if effective_timeout is not None:
            kwargs["timeout"] = effective_timeout
        if files is not None:
            kwargs["files"] = files
        r = _done(self._client.post(url, data=full_data, **kwargs))
        return self._wrap(r)

    def post_for_file(
        self, url: str, data: dict[str, Any], *, timeout: httpx.Timeout,
    ) -> HTTPResponse:
        """POST a form whose response is a file, or JSON if there was an error."""
        full_data = {**data, "api_token": self._current_token()}
        return _wrap_file(_done(self._client.post(url, data=full_data, timeout=timeout)))

    def get(
        self,
        url: str,
        params: dict[str, Any],
        *,
        timeout: httpx.Timeout | None = None,
        send_token: bool = True,
    ) -> HTTPResponse:
        """GET with the api_token in the query string.

        Pass ``send_token=False`` for endpoints that don't accept a token
        (the longpoll endpoint authorizes by category alone).
        """
        full = dict(params)
        if send_token:
            full.setdefault("api_token", self._current_token())
        kwargs: dict[str, Any] = {}
        effective_timeout = timeout if timeout is not None else self._per_request_timeout
        if effective_timeout is not None:
            kwargs["timeout"] = effective_timeout
        r = _done(self._client.get(url, params=full, **kwargs))
        return self._wrap(r)

    def _wrap(self, r: httpx.Response) -> HTTPResponse:
        try:
            body: Any = r.json()
        except Exception:
            body = None
        return HTTPResponse(
            json_body=body,
            http_status=r.status_code,
            request_id=_request_id(r.headers),
            raw_text=r.text,
        )

    def close(self) -> None:
        if self._owned:
            self._client.close()


class AsyncHTTPClient:
    def __init__(
        self,
        api_token: str,
        *,
        timeouts: httpx.Timeout | None = None,
        httpx_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token_lock = threading.Lock()
        self._api_token = api_token
        self._owned = httpx_client is None
        self._client = httpx_client or httpx.AsyncClient(
            timeout=timeouts if timeouts is not None else DEFAULT_TIMEOUTS,
            headers={"User-Agent": user_agent()},
        )
        # See HTTPClient: endpoint-specific timeouts ride along per-request
        # when the httpx client is injected rather than owned.
        self._per_request_timeout = timeouts if not self._owned else None
        if not self._owned and "User-Agent" not in self._client.headers:
            self._client.headers["User-Agent"] = user_agent()

    def set_api_token(self, new_token: str) -> None:
        """Atomically swap the token used for subsequent requests."""
        with self._token_lock:
            self._api_token = new_token

    def _current_token(self) -> HiddenToken:
        with self._token_lock:
            return HiddenToken(self._api_token)

    async def post_form(
        self,
        url: str,
        data: dict[str, Any],
        *,
        timeout: httpx.Timeout | None = None,
        files: Mapping[str, Any] | None = None,
    ) -> HTTPResponse:
        full_data = dict(data)
        full_data["api_token"] = self._current_token()
        kwargs: dict[str, Any] = {}
        effective_timeout = timeout if timeout is not None else self._per_request_timeout
        if effective_timeout is not None:
            kwargs["timeout"] = effective_timeout
        if files is not None:
            kwargs["files"] = files
        r = _done(await self._client.post(url, data=full_data, **kwargs))
        return _wrap_async(r)

    async def post_for_file(
        self, url: str, data: dict[str, Any], *, timeout: httpx.Timeout,
    ) -> HTTPResponse:
        """POST a form whose response is a file, or JSON if there was an error."""
        full_data = {**data, "api_token": self._current_token()}
        return _wrap_file(_done(await self._client.post(url, data=full_data, timeout=timeout)))

    async def get(
        self,
        url: str,
        params: dict[str, Any],
        *,
        timeout: httpx.Timeout | None = None,
        send_token: bool = True,
    ) -> HTTPResponse:
        """GET with the api_token in the query string.

        Pass ``send_token=False`` for endpoints that don't accept a token
        (the longpoll endpoint authorizes by category alone).
        """
        full = dict(params)
        if send_token:
            full.setdefault("api_token", self._current_token())
        kwargs: dict[str, Any] = {}
        effective_timeout = timeout if timeout is not None else self._per_request_timeout
        if effective_timeout is not None:
            kwargs["timeout"] = effective_timeout
        r = _done(await self._client.get(url, params=full, **kwargs))
        return _wrap_async(r)

    async def aclose(self) -> None:
        if self._owned:
            await self._client.aclose()


def _wrap_async(r: httpx.Response) -> HTTPResponse:
    try:
        body: Any = r.json()
    except Exception:
        body = None
    return HTTPResponse(
        json_body=body,
        http_status=r.status_code,
        request_id=_request_id(r.headers),
        raw_text=r.text,
    )


def _wrap_file(r: httpx.Response) -> HTTPResponse:
    kind = r.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind in ("", "application/json", "text/html"):
        return replace(_wrap_async(r), content_type=kind)
    return HTTPResponse(
        json_body=None,
        http_status=r.status_code,
        request_id=_request_id(r.headers),
        raw_text="",
        content=r.content,
        content_type=kind,
        content_disposition=r.headers.get("content-disposition", ""),
    )
