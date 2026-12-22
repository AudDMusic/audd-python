"""Code as readers write it. It's never run: mypy checks it in CI, with the package's own types."""
from __future__ import annotations

import io
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import IO, Any, BinaryIO

from typing_extensions import assert_type

from audd import (
    AsyncAudD,
    AudD,
    EnterpriseMatch,
    RecognitionResult,
    StreamCallbackMatch,
    StreamCallbackNotification,
    StreamCallbackSong,
)


def recognize(audd: AudD, upload: BinaryIO, response: IO[bytes], path: Path) -> None:
    result = audd.recognize("https://audd.tech/example.mp3", return_metadata=["apple_music"])
    assert_type(result, RecognitionResult | None)
    if result:
        assert_type(result.model_extra, dict[str, Any])
        print(result.artist, result.title, result.model_extra.get("genre"))
        if result.apple_music:
            print(result.apple_music.url, result.apple_music.model_extra.get("artwork"))

    # every kind of source that the SDK reads
    for source in (path, b"bytes", bytearray(b"bytes"), io.BytesIO(b"bytes"), upload, response):
        audd.recognize(source)
    with open("song.mp3", "rb") as file, tempfile.SpooledTemporaryFile() as spooled:
        audd.recognize(file)
        audd.recognize(spooled)
    with open("song.mp3") as text:
        audd.recognize(text)  # type: ignore[arg-type]  # not opened in binary mode


def long_file(audd: AudD) -> None:
    for match in audd.recognize_enterprise("show.mp3", limit=25):
        assert_type(match, EnterpriseMatch)
        print(f"{match.start_seconds} s  {match.artist} - {match.title}")


def callbacks(audd: AudD, request: Any) -> None:
    match, notification = audd.streams.handle_callback(request)
    assert_type(match, StreamCallbackMatch | None)
    assert_type(notification, StreamCallbackNotification | None)
    if match:
        assert_type(match.song, StreamCallbackSong)
        print(match.radio_id, match.song.artist, match.song.title, match.song.audio_id)
        for other in match.alternatives:
            print(other.artist)
    elif notification:
        print(notification.notification_code, notification.notification_message)


def longpoll(audd: AudD) -> None:
    with audd.streams.longpoll(radio_id=1) as poll:
        assert_type(poll.matches, Iterator[StreamCallbackMatch])
        for match in poll.matches:
            print(match.song.artist)


async def with_await(audd: AsyncAudD, request: Any) -> None:
    assert_type(await audd.recognize("https://audd.tech/example.mp3"), RecognitionResult | None)
    match, _ = await audd.streams.handle_callback(request)
    if match:
        print(match.song.title)
    async with await audd.streams.longpoll(radio_id=1) as poll:
        assert_type(poll.matches, AsyncIterator[StreamCallbackMatch])
