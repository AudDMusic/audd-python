"""Unit tests for custom_catalog namespace."""
from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
import respx

from audd import AsyncAudD, AudD, CatalogSong
from audd.errors import (
    AudDConnectionError,
    AudDCustomCatalogAccessError,
    AudDInvalidAudioError,
    AudDServerError,
)


@respx.mock
def test_custom_catalog_add_success() -> None:
    respx.post("https://api.audd.io/upload/").mock(
        return_value=httpx.Response(200, json={"status": "success", "result": None}),
    )
    AudD(api_token="t").custom_catalog.add(audio_id=146, source="https://my.song.mp3")


@respx.mock
def test_custom_catalog_add_904_raises_specific_class() -> None:
    respx.post("https://api.audd.io/upload/").mock(
        return_value=httpx.Response(200, json={
            "status": "error",
            "error": {"error_code": 904, "error_message": "denied"},
        }),
    )
    with pytest.raises(AudDCustomCatalogAccessError) as ei:
        AudD(api_token="t").custom_catalog.add(audio_id=1, source="https://my.song.mp3")
    msg = str(ei.value)
    assert "is for adding songs" in msg
    assert "use recognize" in msg
    assert "api@audd.io" in msg
    assert "Server message: denied" in msg


def test_custom_catalog_add_docstring_warns_first() -> None:
    """The docstring must open with the NOT-FOR-RECOGNITION warning."""
    from audd.custom_catalog import CustomCatalog

    doc = CustomCatalog.add.__doc__ or ""
    assert "NOT how you submit audio for music recognition" in doc
    assert "recognize(" in doc
    assert "api@audd.io" in doc


@respx.mock
def test_custom_catalog_add_does_not_retry_on_transient_5xx() -> None:
    """custom_catalog.add is sent once: a transient 5xx must NOT trigger an
    automatic retry; the caller checks the error before sending it again.

    We seed three 5xx responses: a default-MUTATING policy with max_attempts=3
    would still only do one attempt (5xx isn't retried), so to make the
    no-retry behavior unambiguous we also assert call_count == 1.
    """
    route = respx.post("https://api.audd.io/upload/").mock(
        return_value=httpx.Response(500, json={"status": "error", "error": {
            "error_code": 300, "error_message": "internal",
        }}),
    )
    # _decode_success raises on the error body — exception type is incidental.
    from audd.errors import AudDError
    with pytest.raises(AudDError):
        AudD(api_token="t").custom_catalog.add(audio_id=1, source="https://my.song.mp3")
    assert route.call_count == 1


@respx.mock
def test_custom_catalog_add_does_not_retry_on_pre_upload_connect_error() -> None:
    """Even pre-upload connection errors (which MUTATING normally retries) are
    NOT retried for custom_catalog.add: the caller gets the error and decides."""
    from audd.errors import AudDConnectionError

    call_count = {"n": 0}

    def _raise(_request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        raise httpx.ConnectError("dns failed")

    respx.post("https://api.audd.io/upload/").mock(side_effect=_raise)
    with pytest.raises(AudDConnectionError):
        AudD(api_token="t").custom_catalog.add(audio_id=1, source="https://my.song.mp3")
    assert call_count["n"] == 1


LIST_URL = "https://api.audd.io/list/"
DELETE_URL = "https://api.audd.io/delete/"
NO_ACCESS = {"status": "error", "error": {"error_code": 905, "error_message": "the method isn't available for your account."}}


def _form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode())


@respx.mock
def test_list_returns_the_songs() -> None:
    route = respx.post(LIST_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": [
        {"audio_id": 7, "duration_ms": 238034, "added": "2026-12-30"},
        {"audio_id": 5_000_000_000, "duration_ms": 215102},
    ]}))
    songs = AudD(api_token="t").custom_catalog.list()
    assert [(s.audio_id, s.duration_ms) for s in songs] == [(7, 238034), (5_000_000_000, 215102)]
    assert all(isinstance(s, CatalogSong) for s in songs)
    assert songs[0].model_extra == {"added": "2026-12-30"}
    assert _form(route.calls.last.request) == {"api_token": ["t"]}


@pytest.mark.parametrize(("result", "expected"), [
    ([], []),
    (None, []),
    ("nothing", []),
    ([{"audio_id": "7", "duration_ms": "238034"}, "?", None, {"audio_id": 8, "duration_ms": None}], [(7, 238034), (8, None)]),
])
@respx.mock
def test_list_never_fails_over_an_odd_result(result: object, expected: list[tuple[int, int | None]]) -> None:
    respx.post(LIST_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": result}))
    assert [(s.audio_id, s.duration_ms) for s in AudD(api_token="t").custom_catalog.list()] == expected


@respx.mock
def test_list_is_repeated_like_every_read() -> None:
    answers = [httpx.ReadTimeout("slow"), httpx.Response(502, text="<html>"), httpx.Response(200, json={"status": "success", "result": []})]
    route = respx.post(LIST_URL).mock(side_effect=answers)
    assert AudD(api_token="t", backoff_factor=0).custom_catalog.list() == []
    assert route.call_count == 3


@respx.mock
def test_delete_sends_the_id_and_returns_nothing() -> None:
    route = respx.post(DELETE_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": None}))
    assert AudD(api_token="t").custom_catalog.delete(5_000_000_000) is None
    assert _form(route.calls.last.request) == {"api_token": ["t"], "audio_id": ["5000000000"]}


@pytest.mark.parametrize(("failure", "error", "calls"), [
    (httpx.Response(502, text="<html>"), AudDServerError, 1),
    (httpx.ReadTimeout("slow"), AudDConnectionError, 1),
    (httpx.ConnectError("no network"), AudDConnectionError, 3),
])
@respx.mock
def test_delete_is_only_repeated_if_nothing_was_sent(
    failure: httpx.Response | Exception, error: type[Exception], calls: int,
) -> None:
    route = respx.post(DELETE_URL).mock(side_effect=[failure] * 3)
    with pytest.raises(error):
        AudD(api_token="t", backoff_factor=0).custom_catalog.delete(7)
    assert route.call_count == calls


@respx.mock
def test_without_access_every_method_says_so() -> None:
    for name in ("upload", "list", "delete"):
        respx.post(f"https://api.audd.io/{name}/").mock(return_value=httpx.Response(200, json=NO_ACCESS))
    catalog = AudD(api_token="t").custom_catalog
    for call in (lambda: catalog.add(1, "https://my.song.mp3"), catalog.list, lambda: catalog.delete(1)):
        with pytest.raises(AudDCustomCatalogAccessError, match=r"api@audd\.io") as info:
            call()
        assert info.value.error_code == 905


@respx.mock
def test_the_api_has_a_minute_to_answer_an_upload() -> None:
    upload = respx.post("https://api.audd.io/upload/").mock(return_value=httpx.Response(200, json={"status": "success", "result": None}))
    listing = respx.post(LIST_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": []}))
    for client in (AudD(api_token="t"), AudD(api_token="t", httpx_client=httpx.Client())):
        client.custom_catalog.add(1, b"RIFF")
        client.custom_catalog.list()
        assert upload.calls.last.request.extensions["timeout"]["read"] >= 90
        assert listing.calls.last.request.extensions["timeout"]["read"] >= 90


@respx.mock
def test_a_file_that_is_too_large_for_an_upload() -> None:
    respx.post("https://api.audd.io/upload/").mock(return_value=httpx.Response(413, text="<html>413 Request Entity Too Large</html>"))
    with pytest.raises(AudDInvalidAudioError, match=r"too large.*URL") as info:
        AudD(api_token="t").custom_catalog.add(1, b"RIFF")
    assert info.value.http_status == 413


@pytest.mark.asyncio
@respx.mock
async def test_the_async_methods() -> None:
    respx.post(LIST_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": [{"audio_id": 7, "duration_ms": 238034}]}))
    route = respx.post(DELETE_URL).mock(return_value=httpx.Response(200, json={"status": "success", "result": None}))
    upload = respx.post("https://api.audd.io/upload/").mock(side_effect=[
        httpx.Response(200, json={"status": "success", "result": None}), httpx.Response(413, text="<html>")])
    async with AsyncAudD(api_token="t") as audd:
        assert [(s.audio_id, s.duration_ms) for s in await audd.custom_catalog.list()] == [(7, 238034)]
        assert await audd.custom_catalog.delete(7) is None
        assert _form(route.calls.last.request) == {"api_token": ["t"], "audio_id": ["7"]}
        await audd.custom_catalog.add(7, "https://my.song.mp3")
        assert upload.calls.last.request.extensions["timeout"]["read"] >= 90
        with pytest.raises(AudDInvalidAudioError):
            await audd.custom_catalog.add(7, b"RIFF")
