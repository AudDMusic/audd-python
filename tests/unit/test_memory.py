"""After a call, nothing holds on to the file any more.

Otherwise it would stay in memory until Python looks for reference cycles, and a program
that sends one file after the other would need more and more memory.
"""
from __future__ import annotations

import gc
import weakref
from collections.abc import Iterator

import httpx
import pytest

from audd import AsyncAudD, AudD, AudDError

SONG = {"status": "success", "result": {"artist": "A", "title": "B"}}
CHUNKS = {"status": "success", "result": [{"songs": [{"artist": "A", "title": "B"}], "offset": "00:00"}]}
WRONG_TOKEN = {"status": "error", "error": {"error_code": 900, "error_message": "wrong token"}}


class Server:
    """Answers with ``answers``, one after the other, and only remembers the requests weakly."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[weakref.ref[httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(weakref.ref(request))
        if isinstance(self.answers[0], Exception):
            raise self.answers.pop(0)  # without a variable, which would hold the request, too
        return self.answers.pop(0)

    @property
    def held(self) -> int:
        return sum(r() is not None for r in self.requests)


@pytest.fixture(autouse=True)
def no_garbage_collection() -> Iterator[None]:
    gc.collect()
    gc.disable()
    yield
    gc.enable()


ANSWERS = {
    "a song": lambda: [httpx.Response(200, json=SONG)],
    "several songs": lambda: [httpx.Response(200, json=CHUNKS)],
    "not JSON": lambda: [httpx.Response(200, text="?")],
    "an error of the API": lambda: [httpx.Response(200, json=WRONG_TOKEN)],
    "an error of the server first": lambda: [httpx.Response(502, text="?"), httpx.Response(200, json=SONG)],
    "no connection first": lambda: [httpx.ConnectError("no route"), httpx.Response(200, json=SONG)],
    "no connection": lambda: [httpx.ConnectError("no route"), httpx.ConnectError("no route")],
    "no answer": lambda: [httpx.ReadTimeout("too late")],
}


@pytest.mark.parametrize("name", ANSWERS)
@pytest.mark.parametrize("method", ["recognize", "recognize_enterprise"])
def test_a_finished_call_holds_nothing(name: str, method: str) -> None:
    server = Server(*ANSWERS[name]())
    client = httpx.Client(transport=httpx.MockTransport(server))
    audd = AudD("test-token", max_retries=2, backoff_factor=0, httpx_client=client)
    try:
        getattr(audd, method)(b"audio")
    except AudDError:
        pass
    assert server.requests and not server.answers
    assert server.held == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ANSWERS)
@pytest.mark.parametrize("method", ["recognize", "recognize_enterprise"])
async def test_a_finished_async_call_holds_nothing(name: str, method: str) -> None:
    server = Server(*ANSWERS[name]())
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    audd = AsyncAudD("test-token", max_retries=2, backoff_factor=0, httpx_client=client)
    try:
        await getattr(audd, method)(b"audio")
    except AudDError:
        pass
    assert server.requests and not server.answers
    assert server.held == 0


def test_a_response_that_somebody_keeps_is_complete() -> None:
    """For example in one of httpx's event hooks."""
    kept: list[httpx.Response] = []
    client = httpx.Client(
        transport=httpx.MockTransport(Server(httpx.Response(200, json=SONG))),
        event_hooks={"response": [kept.append]},
    )
    assert AudD("test-token", httpx_client=client).recognize(b"audio")
    assert kept[0].json() == SONG
    assert kept[0].request.headers["content-type"].startswith("multipart/form-data")
    kept[0].close()
