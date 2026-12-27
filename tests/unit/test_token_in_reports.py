"""Tools such as Loguru and Sentry print the variables of a failed call. The API token must not be among them."""
from __future__ import annotations

import traceback
from collections.abc import Callable, Mapping
from contextlib import suppress

import httpx
import pytest

from audd import AsyncAudD, AudD, AudDConnectionError

TOKEN = "0123456789abcdef-made-up-token"
Answer = Callable[[httpx.Request], httpx.Response]


def _no_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no connection", request=request)


def _too_late(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("too late", request=request)


def _report(error: BaseException | None) -> str:
    """What a tool that prints variables shows, also for the errors behind this one."""
    shown = []
    while error is not None:
        shown.append(repr(error))
        for frame, _ in traceback.walk_tb(error.__traceback__):
            for name, value in frame.f_locals.items():
                with suppress(Exception):  # an object that wasn't finished might not have a repr
                    shown.append(f"{name} = {value!r}")
        error = error.__cause__ or error.__context__
    return "\n".join(shown)


def _tokens(error: BaseException | None) -> list[str]:
    """How a tool that goes through the dictionaries itself shows their "api_token"."""
    shown = []
    while error is not None:
        for frame, _ in traceback.walk_tb(error.__traceback__):
            for value in frame.f_locals.values():
                if isinstance(value, Mapping) and "api_token" in value:
                    shown.append(repr(value["api_token"]))
        error = error.__cause__
    return shown


@pytest.mark.parametrize("answer", [_no_connection, _too_late])
@pytest.mark.parametrize("call", ["recognize", "recognize_enterprise"])
def test_a_report_of_a_failed_call_does_not_show_the_token(answer: Answer, call: str) -> None:
    client = AudD(TOKEN, max_retries=1, httpx_client=httpx.Client(transport=httpx.MockTransport(answer)))
    with pytest.raises(AudDConnectionError) as caught:
        getattr(client, call)(b"RIFF")
    assert TOKEN not in _report(caught.value)
    assert _tokens(caught.value), "the request's fields aren't in the report any more, so this test shows nothing"
    assert not [t for t in _tokens(caught.value) if TOKEN in t]


@pytest.mark.parametrize("answer", [_no_connection, _too_late])
@pytest.mark.parametrize("call", ["recognize", "recognize_enterprise"])
async def test_the_same_with_the_async_client(answer: Answer, call: str) -> None:
    client = AsyncAudD(
        TOKEN, max_retries=1, httpx_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    with pytest.raises(AudDConnectionError) as caught:
        await getattr(client, call)(b"RIFF")
    assert TOKEN not in _report(caught.value)
    assert _tokens(caught.value), "the request's fields aren't in the report any more, so this test shows nothing"
    assert not [t for t in _tokens(caught.value) if TOKEN in t]


@pytest.mark.parametrize("source", [b"RIFF", "https://example.com/song.mp3"])
def test_the_token_itself_is_sent_as_it_is(source: bytes | str) -> None:
    bodies = []

    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(request.read().decode())
        return httpx.Response(200, json={"status": "success", "result": None})

    AudD(TOKEN, httpx_client=httpx.Client(transport=httpx.MockTransport(answer))).recognize(source)
    field = f'name="api_token"\r\n\r\n{TOKEN}\r\n' if isinstance(source, bytes) else f"api_token={TOKEN}"
    assert len(bodies) == 1 and field in bodies[0]


@pytest.mark.parametrize("client", [AudD, AsyncAudD])
def test_a_report_of_a_failed_start_does_not_show_the_token(
    client: type[AudD] | type[AsyncAudD], monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "nothing://127.0.0.1:9")
    with pytest.raises(ValueError, match="proxy") as caught:
        client(TOKEN)
    assert TOKEN not in _report(caught.value)


@pytest.mark.parametrize("client", [AudD, AsyncAudD])
def test_the_client_still_gives_the_token_to_its_owner(client: type[AudD] | type[AsyncAudD]) -> None:
    c = client(TOKEN)
    assert type(c.api_token) is str and repr(c.api_token) == repr(TOKEN)
    c.set_api_token("another-token")
    assert type(c.api_token) is str and repr(c.api_token) == repr("another-token")


def test_after_a_change_of_the_token_a_report_does_not_show_the_new_one() -> None:
    client = AudD("old-token", max_retries=1, httpx_client=httpx.Client(transport=httpx.MockTransport(_no_connection)))
    client.set_api_token(TOKEN)
    with pytest.raises(AudDConnectionError) as caught:
        client.recognize(b"RIFF")
    assert TOKEN not in _report(caught.value) and _tokens(caught.value)
