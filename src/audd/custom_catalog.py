"""Custom-catalog endpoints. NOT for recognition — see method docstrings."""
from __future__ import annotations

from typing import Any

import httpx

from audd._http import AsyncHTTPClient, HTTPClient, HTTPResponse
from audd._retry import RetryPolicy, retry_async, retry_sync
from audd._source import Source, prepare_source
from audd.errors import (
    AudDConnectionError,
    AudDInvalidAudioError,
    AudDSerializationError,
    AudDServerError,
    raise_from_error_response,
)
from audd.models import CatalogSong, _coerce_model_list

UPLOAD_URL = "https://api.audd.io/upload/"
LIST_URL = "https://api.audd.io/list/"
DELETE_URL = "https://api.audd.io/delete/"

# The API can take a minute to answer.
_TIMEOUT = httpx.Timeout(connect=30.0, read=90.0, write=60.0, pool=30.0)

_HTTP_TOO_LARGE = 413
_HTTP_CLIENT_ERROR_FLOOR = 400


def _decode_success(resp: HTTPResponse) -> Any:
    body = resp.json_body
    if not isinstance(body, dict):
        if resp.http_status == _HTTP_TOO_LARGE:
            raise AudDInvalidAudioError(
                error_code=0,
                message="HTTP 413: the file is too large to upload. Pass its URL instead, "
                "and our server downloads it",
                http_status=resp.http_status,
                request_id=resp.request_id,
                raw_response=resp.raw_text,
            )
        if resp.http_status >= _HTTP_CLIENT_ERROR_FLOOR:
            raise AudDServerError(
                error_code=0,
                message=f"HTTP {resp.http_status} with non-JSON response body",
                http_status=resp.http_status,
                request_id=resp.request_id,
                raw_response=resp.raw_text,
            )
        raise AudDSerializationError("Unparseable response", raw_text=resp.raw_text)
    if body.get("status") == "error":
        raise_from_error_response(
            body,
            http_status=resp.http_status,
            request_id=resp.request_id,
            custom_catalog_context=True,
        )
    if body.get("status") != "success":
        raise AudDServerError(
            error_code=0,
            message=f"Unexpected status: {body.get('status')!r}",
            http_status=resp.http_status,
            request_id=resp.request_id,
            raw_response=body,
        )
    return body.get("result")


class CustomCatalog:
    def __init__(
        self,
        http: HTTPClient,
        retry_policy: RetryPolicy,
        read_policy: RetryPolicy,
        mutating_policy: RetryPolicy,
    ) -> None:
        self._http = http
        # client.py passes a no-retry policy: add() is sent once, and the
        # caller decides whether to send it again after an error.
        self._retry_policy = retry_policy
        self._read = read_policy
        self._mutating = mutating_policy

    def add(self, audio_id: int, source: Source) -> None:
        """**This is NOT how you submit audio for music recognition.** For
        recognition, use ``recognize()`` (or ``recognize_enterprise()`` to scan
        beyond the first 12 seconds of a file). This method adds a song to your **private
        fingerprint catalog** so AudD's recognition can later identify *your own*
        tracks for *your account only*. Requires special access — contact
        api@audd.io if you need it enabled. With this access, ``recognize()``
        searches your catalog instead of our music database.

        Calling this again with the same ``audio_id`` replaces the song. Track
        ``audio_id`` ↔ song mappings on your side: :meth:`list` returns the IDs
        that are in the catalog, and :meth:`delete` removes a song.

        The upload is sent once and never retried automatically: check the
        error before sending it again (an upload to an ``audio_id`` that
        already holds a song replaces it).

        https://docs.audd.io/upload_audio_endpoint has the formats and the limits.
        """
        reopen = prepare_source(source)

        def _do() -> Any:
            data, files, cleanup = reopen()
            data["audio_id"] = str(audio_id)
            try:
                return self._http.post_form(UPLOAD_URL, data=data, files=files, timeout=_TIMEOUT)
            finally:
                if cleanup is not None:
                    cleanup()

        try:
            resp = retry_sync(_do, self._retry_policy)
        except httpx.RequestError as exc:
            raise AudDConnectionError(str(exc), original=exc) from exc
        _decode_success(resp)

    def _post(self, url: str, data: dict[str, Any], policy: RetryPolicy) -> Any:
        try:
            resp = retry_sync(
                lambda: self._http.post_form(url, data=dict(data), timeout=_TIMEOUT), policy,
            )
        except httpx.RequestError as exc:
            raise AudDConnectionError(str(exc), original=exc) from exc
        return _decode_success(resp)

    def delete(self, audio_id: int) -> None:
        """Remove a song from your catalog. It isn't recognized anymore after that.

        If there's no song with this ``audio_id``, that isn't an error.
        """
        self._post(DELETE_URL, {"audio_id": str(audio_id)}, self._mutating)

    def list(self) -> list[CatalogSong]:
        """All the songs in your catalog, sorted by their ``audio_id``.

        A song that's still being added isn't in the list yet.
        """
        return _coerce_model_list(self._post(LIST_URL, {}, self._read), CatalogSong)


class AsyncCustomCatalog:
    def __init__(
        self,
        http: AsyncHTTPClient,
        retry_policy: RetryPolicy,
        read_policy: RetryPolicy,
        mutating_policy: RetryPolicy,
    ) -> None:
        self._http = http
        # client.py passes a no-retry policy: add() is sent once, and the
        # caller decides whether to send it again after an error.
        self._retry_policy = retry_policy
        self._read = read_policy
        self._mutating = mutating_policy

    async def add(self, audio_id: int, source: Source) -> None:
        """See :meth:`CustomCatalog.add`. **NOT for music recognition** —
        use recognize() / recognize_enterprise()."""
        reopen = prepare_source(source)

        async def _do() -> Any:
            data, files, cleanup = reopen()
            data["audio_id"] = str(audio_id)
            try:
                return await self._http.post_form(
                    UPLOAD_URL, data=data, files=files, timeout=_TIMEOUT,
                )
            finally:
                if cleanup is not None:
                    cleanup()

        try:
            resp = await retry_async(_do, self._retry_policy)
        except httpx.RequestError as exc:
            raise AudDConnectionError(str(exc), original=exc) from exc
        _decode_success(resp)

    async def _post(self, url: str, data: dict[str, Any], policy: RetryPolicy) -> Any:
        try:
            resp = await retry_async(
                lambda: self._http.post_form(url, data=dict(data), timeout=_TIMEOUT), policy,
            )
        except httpx.RequestError as exc:
            raise AudDConnectionError(str(exc), original=exc) from exc
        return _decode_success(resp)

    async def delete(self, audio_id: int) -> None:
        """See :meth:`CustomCatalog.delete`."""
        await self._post(DELETE_URL, {"audio_id": str(audio_id)}, self._mutating)

    async def list(self) -> list[CatalogSong]:
        """See :meth:`CustomCatalog.list`."""
        return _coerce_model_list(await self._post(LIST_URL, {}, self._read), CatalogSong)
