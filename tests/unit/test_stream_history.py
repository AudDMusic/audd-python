"""Stored plays and airplay reports: ``streams.plays``, ``plays_page``, ``report``, ``report_file``."""
from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from audd import AsyncAudD, AudD
from audd.errors import (
    AudDInvalidRequestError,
    AudDRateLimitError,
    AudDSerializationError,
    AudDSubscriptionError,
    error_for_code,
)

DAY = 86400
START = 1797724800  # 2026-12-20 00:00 UTC
PLAYS_URL = "https://api.audd.io/getStreamPlays/"
REPORT_URL = "https://api.audd.io/getStreamReport/"
LIVE_FAST = {
    "artist": "Alan Walker, A$AP Rocky", "title": "Live Fast (PUBGM)", "album": "Live Fast (PUBGM)",
    "release_date": "2019-07-25", "label": "MER Recordings",
}
PLAYS: list[dict[str, Any]] = [
    {
        "play_id": "pl_47960ecf3bd0259a", "start_time": 1797762703, "radio_id": 7,
        "timestamp": "2026-12-20 10:31:43", "play_length": 111,
        "results": [
            {"score": 100, **LIVE_FAST, "timecode": "00:42", "song_link": "https://lis.tn/LiveFastPUBGM"},
            {"score": 80, "artist": "Somebody Else", "title": "Live Fast (Cover)", "timecode": "00:42"},
        ],
    },
    {
        "play_id": "pl_1c05a7e2f4b8d913", "start_time": 1797762962, "radio_id": 8,
        "timestamp": "2026-12-20 10:36:02", "play_length": None,
        "results": [{"score": 87, **LIVE_FAST, "timecode": "00:09", "isrc": "NOG841903010", "upc": "886447859193"}],
    },
    {
        "play_id": "pl_5e21bb07c96f3a48", "start_time": 1797763215, "radio_id": 7,
        "timestamp": "2026-12-20 10:40:15", "play_length": 187,
        "results": [{"score": 100, "timecode": "00:31", "audio_id": 146}],
    },
]
ROWS: list[dict[str, Any]] = [
    {"radio_id": 7, "date": "2026-12-20", **{k: LIVE_FAST[k] for k in ("artist", "title", "album", "label")},
     "isrc": "", "upc": "", "plays": 14, "play_length": 1554},
    {"radio_id": 7, "date": "2026-12-20", "artist": "", "title": "", "album": "", "label": "", "isrc": "", "upc": "",
     "audio_id": 146, "plays": 2, "play_length": 374},
]


def success(result: Any) -> httpx.Response:
    return httpx.Response(200, json={"status": "success", "result": result})


def error(code: int, message: str) -> httpx.Response:
    return httpx.Response(200, json={"status": "error", "error": {"error_code": code, "error_message": message}})


class Server:
    """Answers with the given responses one after another and keeps what was asked."""

    def __init__(self, url: str, *answers: httpx.Response) -> None:
        self.asked: list[dict[str, str]] = []
        self.requests: list[httpx.Request] = []
        self._answers = list(answers)
        respx.post(url).mock(side_effect=self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode(), keep_blank_values=True)
        self.asked.append({k: v[0] for k, v in form.items() if k != "api_token"})
        assert form["api_token"] == ["t"]
        self.requests.append(request)
        return self._answers.pop(0)


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("audd._retry._backoff_delay", lambda *_: 0.0)
    yield


# ---------------------------------------------------------------- one page of plays


@respx.mock
def test_plays_page_returns_typed_plays() -> None:
    server = Server(PLAYS_URL, success({"plays": PLAYS, "next_cursor": "abc"}))
    page = AudD("t").streams.plays_page([7, 8], from_time=START, to_time=START + DAY, order="desc", limit=3)
    assert server.asked == [{
        "radio_id": "7,8", "from_time": "1797724800", "to_time": "1797811200", "order": "desc", "limit": "3",
    }]
    assert page.next_cursor == "abc"
    first, second, third = page.plays
    assert (first.play_id, first.start_time, first.radio_id) == ("pl_47960ecf3bd0259a", 1797762703, 7)
    assert (first.timestamp, first.play_length) == ("2026-12-20 10:31:43", 111)
    assert (first.song.artist, first.song.title) == ("Alan Walker, A$AP Rocky", "Live Fast (PUBGM)")
    assert first.song.song_link == "https://lis.tn/LiveFastPUBGM"
    assert [s.title for s in first.alternatives] == ["Live Fast (Cover)"]
    assert first.raw_response == PLAYS[0]
    assert second.play_length is None
    assert (second.song.isrc, second.song.upc) == ("NOG841903010", "886447859193")
    assert (third.song.audio_id, third.song.artist, third.song.title) == (146, None, None)


@respx.mock
def test_plays_page_sends_nothing_that_was_not_given() -> None:
    server = Server(PLAYS_URL, success({"plays": [], "next_cursor": None}), success({"plays": [], "next_cursor": None}))
    streams = AudD("t").streams
    page = streams.plays_page()
    streams.plays_page(cursor="abc")
    assert server.asked == [{}, {"cursor": "abc"}]
    assert (page.plays, page.next_cursor) == ([], None)


@respx.mock
def test_plays_page_tolerates_wrong_types() -> None:
    odd = {"play_id": 5, "start_time": "1797762703", "radio_id": "7", "timestamp": 1, "play_length": "long",
           "results": ["no song", {"score": "87", "artist": 50, "title": ["x"]}], "new_field": {"a": 1}}
    Server(PLAYS_URL, success({"plays": ["no play", odd, {"play_id": "pl_1"}], "next_cursor": ""}), success({"plays": "none"}), success(None))
    streams = AudD("t").streams
    page = streams.plays_page()
    assert page.next_cursor is None  # nothing to go on with
    first, second = page.plays
    assert (first.play_id, first.start_time, first.radio_id, first.play_length) == ("5", 1797762703, 7, None)
    assert (first.song.score, first.song.artist, first.song.title) == (87, "50", None)
    assert first.model_extra == {"new_field": {"a": 1}}
    assert (second.play_id, second.song.artist, second.alternatives) == ("pl_1", None, [])
    assert streams.plays_page().plays == []
    assert streams.plays_page().plays == []


@respx.mock
def test_errors_of_the_api() -> None:
    Server(
        PLAYS_URL,
        error(612, "Getting stream plays failed: from `from_time` to `to_time` can be at most 92 days."),
        error(904, "Getting stream plays failed: getStreamPlays is not available with your api_token."),
    )
    streams = AudD("t").streams
    with pytest.raises(AudDInvalidRequestError, match="at most 92 days"):
        streams.plays_page(from_time=1, to_time=START)
    with pytest.raises(AudDSubscriptionError):
        streams.plays_page()
    assert error_for_code(613) is AudDRateLimitError


# ---------------------------------------------------------------- times and IDs


@respx.mock
def test_times_as_datetimes_and_as_seconds() -> None:
    server = Server(PLAYS_URL, *[success({"plays": [], "next_cursor": None}) for _ in range(4)])
    streams = AudD("t").streams
    berlin = timezone(timedelta(hours=1))
    streams.plays_page(7, from_time=datetime(2026, 12, 20, 1, tzinfo=berlin), to_time=datetime(2026, 12, 21, 0, 0, 0, 999999, tzinfo=timezone.utc))
    streams.plays_page("7,8", from_time=1797724800.9, to_time=START + DAY)
    streams.plays_page(from_time=0, to_time=5)
    streams.plays_page(to_time=100_000_000_000)
    assert server.asked == [
        {"radio_id": "7", "from_time": "1797724800", "to_time": "1797811200"},
        {"radio_id": "7,8", "from_time": "1797724800", "to_time": "1797811200"},
        {"from_time": "0", "to_time": "5"},
        {"to_time": "100000000000"},
    ]


@pytest.mark.parametrize("method", ["plays", "plays_page", "report", "report_file"])
def test_a_time_without_a_time_zone_is_refused(method: str) -> None:
    more: dict[str, Any] = {"format": "csv"} if method == "report_file" else {}
    call = getattr(AudD("t").streams, method)  # plays() says so at once, not when the first play is read
    with pytest.raises(ValueError, match="from_time has no time zone"):
        call(from_time=datetime(2026, 12, 20), to_time=START, **more)
    with pytest.raises(ValueError, match="to_time has no time zone"):
        call(from_time=START, to_time=datetime(2026, 12, 20), **more)
    with pytest.raises(TypeError, match="from_time"):
        call(from_time="2026-12-20", to_time=START, **more)
    with pytest.raises(TypeError, match="to_time"):
        call(from_time=START, to_time=True, **more)
    with pytest.raises(ValueError, match="from_time"):
        call(from_time=float("nan"), to_time=START, **more)
    with pytest.raises(ValueError, match="from_time is in milliseconds"):  # plays() would ask for thousands of ranges
        call(from_time=START * 1000, to_time=START, **more)
    with pytest.raises(ValueError, match="to_time is in milliseconds"):
        call(from_time=START, to_time=100_000_000_001, **more)
    with pytest.raises(ValueError, match="radio_id"):  # it would mean all the streams
        call(radio_id=[], from_time=START, to_time=START + DAY, **more)


# ---------------------------------------------------------------- extra parameters

EXTRA = {"new": "1", "radio_id": "9", "order": "up", "limit": "5", "timezone": "Asia/Tokyo"}
RANGE = {"from_time": "1797724800", "to_time": "1797811200"}
WITH_EXTRA = [
    {"new": "1", "timezone": "Asia/Tokyo", "radio_id": "7", "order": "asc", "limit": "100"},  # typed parameters win
    # The cursor stands for the streams, the times and the order: the API refuses other values.
    {"new": "1", "timezone": "Asia/Tokyo", "limit": "100", "cursor": "one"},
    {"new": "1", "timezone": "Asia/Tokyo", "limit": "100", "cursor": "two"},
    {**EXTRA, "cursor": "abc"},
]
REPORTS_WITH_EXTRA = [
    {**EXTRA, **RANGE, "timezone": "Europe/Berlin"},
    {**EXTRA, **RANGE, "timezone": "Europe/Berlin", "format": "csv"},
]


def servers_for_extra() -> tuple[Server, Server]:
    pages = [("one", PLAYS), ("two", []), (None, []), (None, [])]
    return (
        Server(PLAYS_URL, *[success({"plays": plays, "next_cursor": cursor}) for cursor, plays in pages]),
        Server(REPORT_URL, success({"rows": []}), httpx.Response(200, content=b"x", headers={"Content-Type": "text/csv"})),
    )


@respx.mock
def test_extra_parameters_go_with_every_request() -> None:
    plays, report = servers_for_extra()
    streams, extra = AudD("t").streams, dict(EXTRA)
    found = streams.plays(7, extra_parameters=extra)
    extra["new"] = "2"  # the request was made with the ones from before
    assert len(list(found)) == 3
    streams.plays_page(cursor="abc", extra_parameters=EXTRA)
    streams.report(START, START + DAY, timezone="Europe/Berlin", extra_parameters=EXTRA)
    streams.report_file(START, START + DAY, format="csv", timezone="Europe/Berlin", extra_parameters=EXTRA)
    assert plays.asked == WITH_EXTRA
    assert report.asked == REPORTS_WITH_EXTRA


@pytest.mark.asyncio
@respx.mock
async def test_extra_parameters_of_the_async_client() -> None:
    plays, report = servers_for_extra()
    async with AsyncAudD("t") as audd:
        assert len([p async for p in audd.streams.plays(7, extra_parameters=EXTRA)]) == 3
        await audd.streams.plays_page(cursor="abc", extra_parameters=EXTRA)
        await audd.streams.report(START, START + DAY, timezone="Europe/Berlin", extra_parameters=EXTRA)
        await audd.streams.report_file(START, START + DAY, format="csv", timezone="Europe/Berlin", extra_parameters=EXTRA)
    assert plays.asked == WITH_EXTRA
    assert report.asked == REPORTS_WITH_EXTRA


@respx.mock
def test_extra_parameters_stand_in_for_typed_ones_that_were_not_given() -> None:
    server = Server(PLAYS_URL, *[success({"plays": [], "next_cursor": cursor}) for cursor in ("one", None)])
    assert list(AudD("t").streams.plays(extra_parameters={"radio_id": "9"})) == []
    assert server.asked == [{"radio_id": "9", "order": "asc", "limit": "100"}, {"cursor": "one", "limit": "100"}]


@respx.mock
def test_extra_parameters_go_with_each_part_of_a_long_range() -> None:
    server = Server(PLAYS_URL, *[success({"plays": [], "next_cursor": cursor}) for cursor in ("one", None, None)])
    border, end = str(START + 90 * DAY), str(START + 100 * DAY)
    extra = {"new": "1", "from_time": "5", "to_time": "6"}
    assert list(AudD("t").streams.plays(from_time=START, to_time=int(end), extra_parameters=extra)) == []
    assert server.asked == [
        {"new": "1", "from_time": str(START), "to_time": border, "order": "asc", "limit": "100"},
        {"new": "1", "cursor": "one", "limit": "100"},
        {"new": "1", "from_time": border, "to_time": end, "order": "asc", "limit": "100"},
    ]


# ---------------------------------------------------------------- all the plays


@respx.mock
def test_plays_goes_through_all_the_pages() -> None:
    server = Server(
        PLAYS_URL,
        success({"plays": PLAYS[:2], "next_cursor": "one"}),
        success({"plays": [], "next_cursor": "two"}),
        success({"plays": PLAYS[2:], "next_cursor": None}),
    )
    plays = AudD("t").streams.plays(7, from_time=START, to_time=START + DAY, page_size=2)
    assert server.asked == []  # the first request is sent when the first play is read
    assert next(plays).play_id == "pl_47960ecf3bd0259a"
    assert len(server.asked) == 1
    assert [p.play_id for p in plays] == ["pl_1c05a7e2f4b8d913", "pl_5e21bb07c96f3a48"]
    assert server.asked == [
        {"radio_id": "7", "from_time": "1797724800", "to_time": "1797811200", "order": "asc", "limit": "2"},
        {"cursor": "one", "limit": "2"},
        {"cursor": "two", "limit": "2"},
    ]


@respx.mock
def test_plays_without_a_time_leaves_it_to_the_api() -> None:
    server = Server(PLAYS_URL, success({"plays": PLAYS, "next_cursor": None}))
    assert len(list(AudD("t").streams.plays())) == 3
    assert server.asked == [{"order": "asc", "limit": "100"}]


@respx.mock
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_plays_splits_a_long_range(order: str) -> None:
    server = Server(PLAYS_URL, *[success({"plays": [PLAYS[0]], "next_cursor": None}) for _ in range(5)])
    end = START + 400 * DAY + 5
    assert len(list(AudD("t").streams.plays(from_time=START, to_time=end, order=order))) == 5
    ranges = [(int(a["from_time"]), int(a["to_time"])) for a in server.asked]
    if order == "desc":
        ranges.reverse()
    assert (ranges[0][0], ranges[-1][1]) == (START, end)
    assert all(a[1] == b[0] for a, b in pairwise(ranges))  # no gap, and nothing twice
    assert all(0 < b - a <= 92 * DAY for a, b in ranges)
    assert {a["order"] for a in server.asked} == {order}


def test_plays_refuses_a_range_of_more_than_100_years() -> None:
    streams = AudD("t").streams
    years_100 = 36_525 * DAY
    # Each part of the range is a request, so a time that means "no end" would be a thousand of them.
    for to_time in (START + years_100 + 1, 9_999_999_999, datetime(9999, 12, 31, tzinfo=timezone.utc)):
        with pytest.raises(ValueError, match="more than 100 years apart"):
            streams.plays(from_time=START, to_time=to_time)
    streams.plays(from_time=START, to_time=START + years_100)
    streams.plays(from_time=0)  # everything until now


@respx.mock
def test_plays_from_long_ago_until_now() -> None:
    server = Server(PLAYS_URL, *[success({"plays": [], "next_cursor": None}) for _ in range(2)])
    since = int(time.time()) - 100 * DAY
    assert list(AudD("t").streams.plays(from_time=since)) == []
    assert server.asked[0]["from_time"] == str(since)
    assert server.asked[1]["from_time"] == server.asked[0]["to_time"]
    assert "to_time" not in server.asked[1]  # the API's own clock says when it's now


@respx.mock
@pytest.mark.parametrize(("length", "starts"), [
    (90 * DAY + 5, [0]), (91 * DAY, [0]), (91 * DAY + 1, [0, 90]), (180 * DAY + 5, [0, 90]), (181 * DAY + 1, [0, 90, 180]),
])
def test_plays_never_ends_with_a_part_of_a_few_seconds(length: int, starts: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    # Without an end, such a part would begin in the server's future if the clock here is a bit fast.
    monkeypatch.setattr(time, "time", lambda: START + length + 0.5)
    server = Server(PLAYS_URL, *[success({"plays": [], "next_cursor": None}) for _ in starts])
    assert list(AudD("t").streams.plays(from_time=START)) == []
    assert [int(a["from_time"]) for a in server.asked] == [START + s * DAY for s in starts]
    assert [a.get("to_time") for a in server.asked] == [str(START + s * DAY) for s in starts[1:]] + [None]


# ---------------------------------------------------------------- the report


@respx.mock
def test_report_returns_typed_rows() -> None:
    server = Server(REPORT_URL, success({"rows": ROWS}), success({"rows": [{"artist": "A", "plays": "3", "play_length": None}, "no row", {}]}), success({}))
    streams = AudD("t").streams
    rows = streams.report(START, START + DAY, radio_id=7, group_by=["stream", "song", "day"], timezone="Europe/Berlin")
    assert server.asked == [{
        "from_time": "1797724800", "to_time": "1797811200", "radio_id": "7", "group_by": "stream,song,day", "timezone": "Europe/Berlin",
    }]
    assert (rows[0].radio_id, rows[0].date, rows[0].title, rows[0].plays, rows[0].play_length) == (7, "2026-12-20", "Live Fast (PUBGM)", 14, 1554)
    assert (rows[0].isrc, rows[0].audio_id) == ("", None)
    assert (rows[1].audio_id, rows[1].artist, rows[1].plays) == (146, "", 2)
    row, empty = streams.report(START, START + DAY, group_by="song")
    assert server.asked[1] == {"from_time": "1797724800", "to_time": "1797811200", "group_by": "song"}
    assert (row.radio_id, row.date, row.artist, row.title, row.plays, row.play_length) == (None, None, "A", "", 3, 0)
    assert (empty.artist, empty.album, empty.label, empty.isrc, empty.upc, empty.plays) == ("", "", "", "", "", 0)
    assert streams.report(START, START + DAY) == []


@respx.mock
def test_report_file_returns_the_file() -> None:
    csv = 'radio_id,artist\r\n7,"Björk"\r\n'.encode()
    named = {"Content-Type": "text/csv; charset=utf-8", "Content-Disposition": 'attachment; filename="audd-airplay-20261220-20261220.csv"'}
    server = Server(
        REPORT_URL,
        httpx.Response(200, content=csv, headers=named),
        httpx.Response(200, content=b"PK\x03\x04\xff\x00", headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}),
        httpx.Response(200, content=b"x", headers={**named, "Content-Disposition": 'attachment; filename="../../etc/name.csv"'}),
    )
    streams = AudD("t").streams
    file = streams.report_file(START, START + DAY, format="csv", timezone="UTC")
    assert (file.content, file.filename) == (csv, "audd-airplay-20261220-20261220.csv")
    assert "Bj" not in repr(file)  # a report can be very long
    assert server.asked == [{"from_time": "1797724800", "to_time": "1797811200", "timezone": "UTC", "format": "csv"}]
    file = streams.report_file(START, START + DAY, format="xlsx", group_by="song", radio_id=[7])
    assert (file.content, file.filename) == (b"PK\x03\x04\xff\x00", "audd-airplay.xlsx")
    assert streams.report_file(START, START + DAY, format="csv").filename == "name.csv"


@respx.mock
def test_report_file_raises_the_errors_of_the_api() -> None:
    page = httpx.Response(200, content=b"<html>Sign in to this network</html>", headers={"Content-Type": "text/html"})
    server = Server(REPORT_URL, error(612, "Getting the airplay report failed: from `from_time` to `to_time` can be at most 92 days."), page, success({"rows": ROWS}))
    streams = AudD("t").streams
    with pytest.raises(AudDInvalidRequestError, match="at most 92 days"):
        streams.report_file(1, START, format="xlsx")
    for _ in range(2):  # neither a web page nor JSON is a report file
        with pytest.raises(AudDSerializationError):
            streams.report_file(START, START + DAY, format="csv")
    assert len(server.asked) == 3


# ---------------------------------------------------------------- repeating, time limits, the async client


@respx.mock
def test_reads_are_repeated_after_a_5xx() -> None:
    plays = Server(PLAYS_URL, httpx.Response(502), success({"plays": PLAYS, "next_cursor": None}))
    report = Server(REPORT_URL, httpx.Response(503), httpx.Response(200, content=b"x", headers={"Content-Type": "text/csv"}))
    streams = AudD("t").streams
    assert len(streams.plays_page().plays) == 3
    assert streams.report_file(START, START + DAY, format="csv").content == b"x"
    assert (len(plays.asked), len(report.asked)) == (2, 2)


@respx.mock
def test_the_time_limits_are_above_the_server_s_own() -> None:
    plays = Server(PLAYS_URL, success({"plays": [], "next_cursor": "a"}), success({"plays": [], "next_cursor": None}), success({"plays": []}))
    report = Server(REPORT_URL, success({"rows": []}), httpx.Response(200, content=b"x", headers={"Content-Type": "text/csv"}))
    streams = AudD("t").streams
    list(streams.plays())
    streams.plays_page()
    streams.report(START, START + DAY)
    streams.report_file(START, START + DAY, format="csv")
    assert all(r.extensions["timeout"]["read"] > 60 for r in plays.requests)
    assert all(r.extensions["timeout"]["read"] > 120 for r in report.requests)


@pytest.mark.asyncio
@respx.mock
async def test_async_client() -> None:
    plays = Server(
        PLAYS_URL,
        success({"plays": PLAYS[:2], "next_cursor": "one"}), success({"plays": PLAYS[2:], "next_cursor": None}),
        success({"plays": PLAYS, "next_cursor": "two"}),
        *[success({"plays": [], "next_cursor": None}) for _ in range(2)],
    )
    report = Server(REPORT_URL, success({"rows": ROWS}), httpx.Response(200, content=b"x", headers={"Content-Type": "text/csv"}), error(612, "at most 92 days"))
    async with AsyncAudD("t") as audd:
        assert [p.play_id async for p in audd.streams.plays(7, from_time=START, page_size=2, to_time=START + DAY)] == [p["play_id"] for p in PLAYS]
        assert plays.asked[1] == {"cursor": "one", "limit": "2"}
        assert (await audd.streams.plays_page([7, 8], limit=5)).next_cursor == "two"
        assert plays.asked[2] == {"radio_id": "7,8", "limit": "5"}
        assert [p async for p in audd.streams.plays(from_time=START, to_time=START + 100 * DAY, order="desc")] == []
        assert plays.asked[3]["to_time"] == str(START + 100 * DAY)
        with pytest.raises(ValueError, match="no time zone"):
            audd.streams.plays(from_time=datetime(2026, 12, 20))
        assert [r.plays for r in await audd.streams.report(START, START + DAY, group_by=["song"])] == [14, 2]
        assert (await audd.streams.report_file(START, START + DAY, format="csv")).content == b"x"
        with pytest.raises(AudDInvalidRequestError):
            await audd.streams.report_file(1, START, format="xlsx", radio_id=7, group_by="song", timezone="UTC")
    assert report.asked == [
        {"from_time": "1797724800", "to_time": "1797811200", "group_by": "song"},
        {"from_time": "1797724800", "to_time": "1797811200", "format": "csv"},
        {"from_time": "1", "to_time": "1797724800", "radio_id": "7", "group_by": "song", "timezone": "UTC", "format": "xlsx"},
    ]
    assert all(r.extensions["timeout"]["read"] > 60 for r in plays.requests)
    assert all(r.extensions["timeout"]["read"] > 120 for r in report.requests)
