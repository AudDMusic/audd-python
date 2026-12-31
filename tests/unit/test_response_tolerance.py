"""Lenient response parsing: wrong-typed scalar fields are coerced when
convertible and degrade to None when they aren't — parsing never raises.

Covers recognize, enterprise, streams, and callbacks, plus the error-envelope
guards (string ``error`` blocks, non-numeric ``error_code``).
"""
from __future__ import annotations

import httpx
import pytest
import respx

from audd import AsyncAudD, AudD
from audd._callbacks import parse_callback
from audd.errors import (
    AudDAuthenticationError,
    AudDSerializationError,
    AudDServerError,
    raise_from_error_response,
)
from audd.models import EnterpriseMatch, RecognitionResult, Stream

# ============================================================================
# recognize — wrong-typed fields degrade per-field, the match survives.
# ============================================================================

_WRONG_TYPED_RESULT = {
    "artist": 123,
    "title": "Song",
    "album": ["not", "a", "string"],
    "audio_id": "abc",
    "timecode": {"minute": 1},
    "apple_music": "oops",
    "spotify": {"name": "SpotName", "duration_ms": "xx"},
    "musicbrainz": "not-a-list",
    "song_link": "https://lis.tn/abcd",
}


def _assert_degraded(result: RecognitionResult | None) -> None:
    assert result is not None
    assert result.artist == "123"  # number for a str field: coerced, not dropped
    assert result.title == "Song"  # well-typed fields survive
    assert result.album is None  # was a list
    assert result.audio_id is None  # was "abc"
    assert result.timecode is None  # was an object
    assert result.apple_music is None  # was "oops"
    # Nested wrong-typed field degrades inside the block; the block survives.
    assert result.spotify is not None
    assert result.spotify.name == "SpotName"
    assert result.spotify.duration_ms is None  # was "xx"
    assert result.musicbrainz == []  # was "not-a-list"
    assert result.song_link == "https://lis.tn/abcd"


def test_model_validate_tolerates_wrong_typed_fields() -> None:
    _assert_degraded(RecognitionResult.model_validate(_WRONG_TYPED_RESULT))


@respx.mock
def test_recognize_tolerates_wrong_typed_fields() -> None:
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(
            200, json={"status": "success", "result": _WRONG_TYPED_RESULT},
        ),
    )
    _assert_degraded(AudD(api_token="t").recognize("https://example.mp3"))


@pytest.mark.asyncio
@respx.mock
async def test_async_recognize_tolerates_wrong_typed_fields() -> None:
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(
            200, json={"status": "success", "result": _WRONG_TYPED_RESULT},
        ),
    )
    async with AsyncAudD(api_token="t") as audd:
        _assert_degraded(await audd.recognize("https://example.mp3"))


def test_numeric_string_coercions_still_work() -> None:
    """Lax coercion is kept: numeric strings for int fields still parse."""
    r = RecognitionResult.model_validate({"audio_id": "42", "artist": "A"})
    assert r.audio_id == 42
    assert r.is_custom_match


def test_enterprise_audio_id_coercions() -> None:
    m = EnterpriseMatch.model_validate({"audio_id": "146", "score": 100})
    assert m.audio_id == 146
    assert m.is_custom_match
    bad = EnterpriseMatch.model_validate({"audio_id": "abc", "artist": "A"})
    assert bad.audio_id is None
    assert bad.is_public_match


# ============================================================================
# scalar coercion — wrong-typed scalars are converted when convertible,
# and degrade to None only when they aren't.
# ============================================================================


def test_convertible_scalars_coerce() -> None:
    m = EnterpriseMatch.model_validate({
        "score": "85",            # numeric string → int
        "start_offset": 1500.9,   # float → truncated int
        "end_offset": "1e3",      # scientific-notation string → int
        "artist": 123,            # number → str
        "title": 8.5,             # float → str
        "timecode": 123,          # number → str (timecode is str-typed)
        "start_seconds": " 3.5 ",  # numeric string (trimmed) → float
        "end_seconds": 7,         # int → float
    })
    assert m.score == 85
    assert m.start_offset == 1500
    assert m.end_offset == 1000
    assert m.artist == "123"
    assert m.title == "8.5"
    assert m.timecode == "123"
    assert m.start_seconds == 3.5
    assert m.end_seconds == 7.0


def test_non_convertible_scalars_degrade_to_none() -> None:
    m = EnterpriseMatch.model_validate({
        "score": "abc",           # non-numeric string
        "start_offset": "85abc",  # partial-numeric strings don't parse
        "end_offset": "0x1A",     # hex is not a plain/scientific decimal
        "start_seconds": "NaN",
        "end_seconds": "Infinity",
        "artist": ["unexpected"],
        "label": {"k": "v"},
    })
    assert m.score is None
    assert m.start_offset is None
    assert m.end_offset is None
    assert m.start_seconds is None
    assert m.end_seconds is None
    assert m.artist is None
    assert m.label is None


def test_bool_coercion_for_numeric_fields() -> None:
    m = EnterpriseMatch.model_validate({"score": True, "start_offset": False})
    assert m.score == 1
    assert m.start_offset == 0


def test_bool_for_float_field_degrades_to_none() -> None:
    m = EnterpriseMatch.model_validate({"start_seconds": True})
    assert m.start_seconds is None


@pytest.mark.parametrize("raw", ["true", "1", "yes", "on", " TRUE ", "Yes", "ON"])
def test_bool_string_whitelist_true(raw: str) -> None:
    s = Stream.model_validate({"stream_running": raw})
    assert s.stream_running is True


@pytest.mark.parametrize("raw", ["false", "0", "no", "off", "", " FALSE ", "No", "OFF"])
def test_bool_string_whitelist_false(raw: str) -> None:
    s = Stream.model_validate({"stream_running": raw})
    assert s.stream_running is False


@pytest.mark.parametrize("raw", ["maybe", "enabled", "2ish", "null", "t", "y"])
def test_bool_unrecognized_string_degrades_to_none(raw: str) -> None:
    s = Stream.model_validate({"stream_running": raw})
    assert s.stream_running is None


def test_bool_from_numbers() -> None:
    assert Stream.model_validate({"stream_running": 5}).stream_running is True
    assert Stream.model_validate({"stream_running": -1}).stream_running is True
    assert Stream.model_validate({"stream_running": 0}).stream_running is False
    assert Stream.model_validate({"stream_running": 0.0}).stream_running is False


def test_overflowing_numeric_strings_never_produce_garbage() -> None:
    m = EnterpriseMatch.model_validate({"score": "1e999", "start_seconds": "1e999"})
    assert m.score is None  # not a garbage 0 / huge saturated int
    assert m.start_seconds is None  # not inf


# ============================================================================
# enterprise — a wrong-typed field degrades; the song is NOT dropped.
# ============================================================================


@respx.mock
def test_enterprise_wrong_typed_field_keeps_the_match() -> None:
    respx.post("https://enterprise.audd.io/").mock(
        return_value=httpx.Response(200, json={
            "status": "success",
            "result": [
                {
                    "songs": [
                        {"artist": "A", "title": "T", "score": "high",
                         "start_offset": "bad", "end_offset": 2000},
                    ],
                    "offset": "01:02:03",
                },
                # Whole chunk of the wrong shape: skipped, not fatal.
                "garbage-chunk",
                {"songs": "not-a-list", "offset": "00:10"},
            ],
        }),
    )
    matches = AudD(api_token="t").recognize_enterprise("https://x.mp3", limit=1)
    assert len(matches) == 1
    m = matches[0]
    assert m.artist == "A"
    assert m.title == "T"
    assert m.score is None  # was "high"
    assert m.start_offset is None  # was "bad"
    assert m.end_offset == 2000
    # Absolute file position still computed from the >1h chunk offset.
    assert m.start_seconds == 3723.0
    assert m.end_seconds == 3725.0


# ============================================================================
# streams — getStreams entries with wrong-typed fields degrade per-field.
# ============================================================================


@respx.mock
def test_streams_list_tolerates_wrong_typed_fields() -> None:
    respx.post("https://api.audd.io/getStreams/").mock(
        return_value=httpx.Response(200, json={
            "status": "success",
            "result": [
                {"radio_id": {"nested": True}, "url": 5,
                 "stream_running": "maybe", "longpoll_category": "abc123def"},
            ],
        }),
    )
    streams = AudD(api_token="t").streams.list()
    assert len(streams) == 1
    s = streams[0]
    assert s.radio_id is None  # object where an int belongs: not convertible
    assert s.url == "5"  # number for a str field: coerced
    assert s.stream_running is None  # "maybe" is outside the bool whitelist
    assert s.longpoll_category == "abc123def"


# ============================================================================
# callbacks — wrong-typed song/notification fields degrade, parse succeeds.
# ============================================================================


def test_parse_callback_match_tolerates_wrong_typed_fields() -> None:
    match, notif = AudD(api_token="t").streams.parse_callback({
        "result": {
            "radio_id": "not-an-int",
            "timestamp": "2024-01-01 00:00:00",
            "play_length": "xx",
            "results": [{"artist": {"weird": 1}, "title": "T", "score": 77}],
        },
    })
    assert notif is None
    assert match is not None
    assert match.radio_id is None
    assert match.play_length is None
    assert match.song is not None
    assert match.song.artist is None
    assert match.song.title == "T"
    assert match.song.score == 77


def test_parse_callback_notification_tolerates_wrong_typed_fields() -> None:
    match, notif = AudD(api_token="t").streams.parse_callback({
        "notification": {
            "radio_id": "abc",
            "stream_running": 5,
            "notification_code": {"code": 1},
            "notification_message": "stream stopped",
        },
        "time": 1700000000,
    })
    assert match is None
    assert notif is not None
    assert notif.radio_id is None
    assert notif.stream_running is True  # number for a bool field: != 0
    assert notif.notification_code is None
    assert notif.notification_message == "stream stopped"
    assert notif.time == 1700000000


# ============================================================================
# error envelopes — string `error` blocks and non-numeric codes never crash.
# ============================================================================


@respx.mock
def test_error_as_bare_string_raises_typed_error() -> None:
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(
            200, json={"status": "error", "error": "temporarily unavailable"},
        ),
    )
    with pytest.raises(AudDServerError) as ei:
        AudD(api_token="t").recognize("https://x.mp3")
    assert ei.value.error_code == 0
    assert "temporarily unavailable" in str(ei.value)


@respx.mock
def test_string_error_on_success_body_is_ignored() -> None:
    """A stray string `error` alongside status=success must not crash decoding."""
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(200, json={
            "status": "success",
            "error": "notice: something minor",
            "result": {"artist": "A", "title": "T"},
        }),
    )
    result = AudD(api_token="t").recognize("https://x.mp3")
    assert result is not None
    assert result.artist == "A"


def test_error_code_non_numeric_string_defaults_to_zero() -> None:
    with pytest.raises(AudDServerError) as ei:
        raise_from_error_response(
            {"status": "error", "error": {"error_code": "abc", "error_message": "m"}},
            http_status=200, request_id=None,
        )
    assert ei.value.error_code == 0


def test_error_code_none_defaults_to_zero() -> None:
    with pytest.raises(AudDServerError) as ei:
        raise_from_error_response(
            {"status": "error", "error": {"error_code": None, "error_message": "m"}},
            http_status=200, request_id=None,
        )
    assert ei.value.error_code == 0


def test_error_code_infinity_defaults_to_zero() -> None:
    with pytest.raises(AudDServerError) as ei:
        raise_from_error_response(
            {"status": "error", "error": {"error_code": float("inf"), "error_message": "m"}},
            http_status=200, request_id=None,
        )
    assert ei.value.error_code == 0


def test_error_code_numeric_string_still_maps() -> None:
    with pytest.raises(AudDAuthenticationError) as ei:
        raise_from_error_response(
            {"status": "error", "error": {"error_code": "901", "error_message": "m"}},
            http_status=200, request_id=None,
        )
    assert ei.value.error_code == 901


# ============================================================================
# A `result` of the wrong kind is no match; positions; callback bodies.
# ============================================================================


@respx.mock
@pytest.mark.parametrize("result", [[], ["T"], "x", 7, True])
def test_a_result_of_the_wrong_kind_is_no_match(result: object) -> None:
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(200, json={"status": "success", "result": result}),
    )
    assert AudD(api_token="t").recognize("https://example.mp3") is None


@respx.mock
def test_the_first_of_several_matches_in_a_custom_catalog() -> None:
    """With `all=true`, the result is a list."""
    matches = [{"score": 100, "timecode": "01:03", "audio_id": 51885}, {"score": 90, "audio_id": 7}]
    respx.post("https://api.audd.io/").mock(
        return_value=httpx.Response(200, json={"status": "success", "result": matches}),
    )
    result = AudD(api_token="t").recognize("https://x.mp3", extra_parameters={"all": "true"})
    assert result is not None
    assert (result.audio_id, result.timecode) == (51885, "01:03")


@respx.mock
def test_positions_are_exact_to_the_millisecond() -> None:
    """24 + 9020 / 1000 is 33.019999999999996 in floating point."""
    song = {"title": "T", "start_offset": 9020, "end_offset": 9980}
    respx.post("https://enterprise.audd.io/").mock(
        return_value=httpx.Response(200, json={
            "status": "success", "result": ["x", {"offset": "00:24", "songs": [song]}],
        }),
    )
    [match] = AudD(api_token="t").recognize_enterprise("https://example.mp3", limit=1)
    assert (match.start_seconds, match.end_seconds) == (33.02, 33.98)


@respx.mock
@pytest.mark.parametrize("song", [{}, {"end_offset": 0}, {"end_offset": None}])
def test_without_an_end_offset_the_end_is_unknown(song: dict[str, object]) -> None:
    """A match from a custom catalog can come without one. An end of 0 would be before the start."""
    respx.post("https://enterprise.audd.io/").mock(
        return_value=httpx.Response(200, json={
            "status": "success",
            "result": [{"offset": "00:24", "songs": [{"audio_id": 7, "start_offset": 1, **song}]}],
        }),
    )
    [match] = AudD(api_token="t").recognize_enterprise("https://example.mp3", limit=1)
    assert (match.audio_id, match.start_seconds, match.end_seconds) == (7, 24.001, None)


@respx.mock
@pytest.mark.parametrize("offset", ["nan", "inf", "1e999", "00:1e999", 10**400])
def test_an_offset_that_is_no_time_leaves_the_positions_empty(offset: object) -> None:
    respx.post("https://enterprise.audd.io/").mock(
        return_value=httpx.Response(200, json={
            "status": "success",
            "result": [{"offset": offset, "songs": [{"title": "T", "score": 90}]}],
        }),
    )
    matches = AudD(api_token="t").recognize_enterprise("https://x.mp3", limit=1)
    assert [(m.title, m.start_seconds, m.end_seconds) for m in matches] == [("T", None, None)]


def test_callback_song_from_your_catalog_has_its_audio_id() -> None:
    match, _ = parse_callback({"result": {"radio_id": 7, "results": [{"audio_id": "42"}]}})
    assert match is not None and match.song is not None
    assert match.song.audio_id == 42
    assert "audio_id" not in (match.song.model_extra or {})


def test_callback_fields_of_the_wrong_type() -> None:
    match, _ = parse_callback(
        '{"result":{"radio_id":[7],"timestamp":{"a":1},"play_length":[1],'
        '"results":[1,null,"x",{"title":7,"score":"85"}]}}',
    )
    assert match is not None and match.song is not None
    assert (match.radio_id, match.timestamp, match.play_length) == (None, None, None)
    assert (match.song.title, match.song.score) == ("7", 85)
    assert match.alternatives == []

    _, notification = parse_callback(
        '{"notification":{"radio_id":[3],"stream_running":[1],"notification_code":{"a":1},'
        '"notification_message":"can\'t connect"},"time":{"a":1}}',
    )
    assert notification is not None
    assert (notification.radio_id, notification.stream_running) == (None, None)
    assert (notification.notification_code, notification.time) == (None, None)
    assert notification.notification_message == "can't connect"


def test_callback_time_as_text() -> None:
    _, notification = parse_callback('{"notification":{"radio_id":3},"time":"1766358000"}')
    assert notification is not None
    assert notification.time == 1766358000


@pytest.mark.parametrize("notification", ["null", '"x"', "[]", "[1]"])
def test_a_notification_of_the_wrong_kind_never_hides_a_result(notification: str) -> None:
    match, _ = parse_callback(
        f'{{"notification":{notification},"result":{{"results":[{{"title":"T"}}]}}}}',
    )
    assert match is not None and match.song is not None
    assert match.song.title == "T"


@pytest.mark.parametrize("body", [
    "", "hello", "null", "7", '"x"', "[]", "{}", b"\xff\xfe",
    '{"notification":null}', '{"notification":[]}', '{"notification":"x"}',
    '{"result":null}', '{"result":[]}', '{"result":"x"}',
    '{"result":{"results":"x"}}', '{"result":{"results":[]}}', '{"result":{"results":[1]}}',
    "[" * 100_000, '{"result":{"radio_id":' + "9" * 5_000 + "}}",
])
def test_a_body_that_is_no_callback_is_a_serialization_error(body: str | bytes) -> None:
    with pytest.raises(AudDSerializationError):
        parse_callback(body)
