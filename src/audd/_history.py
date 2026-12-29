"""Pure helpers for stored plays and airplay reports: request fields, time ranges, parsing."""
from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

import httpx

from audd._callbacks import _parse_play
from audd._http import HTTPResponse
from audd.errors import AudDSerializationError
from audd.models import StreamPlaysPage, StreamReportFile

# The API gives up after 1 minute for plays and after 2 minutes for a report.
PLAYS_TIMEOUT = httpx.Timeout(connect=30.0, read=90.0, write=60.0, pool=30.0)
REPORT_TIMEOUT = httpx.Timeout(connect=30.0, read=150.0, write=60.0, pool=30.0)

# One request can ask for at most 92 days. The parts of a longer range are a bit
# shorter, so a clock that is wrong by some hours doesn't matter.
_PART = 90 * 86400

# A longer range is a mistake, such as a date that means "no end". It would be
# thousands of requests.
_YEARS_100 = 36_525 * 86400

# As seconds, a larger number is a time after the year 5000, so it's in milliseconds.
_MAX_SECONDS = 100_000_000_000


def unix_seconds(name: str, value: datetime | float | None) -> int | None:
    """Whole seconds since 1970 (UTC) for a time the caller passed as ``name``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError(
                f"{name} has no time zone. Add one, for example "
                "datetime(2026, 12, 20, tzinfo=timezone.utc)",
            )
        return math.floor(value.timestamp())
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(
            f"{name} must be a datetime with a time zone, or seconds since 1970 (UTC), "
            f"not {type(value).__name__}",
        )
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a time, not {value!r}")
    if value > _MAX_SECONDS:
        raise ValueError(f"{name} is in milliseconds. Pass seconds since 1970 (UTC), or a datetime")
    return math.floor(value)


def radio_ids(value: int | str | Iterable[int] | None) -> str | None:
    """The ``radio_id`` field: one ID, or several separated by commas."""
    if value is None or isinstance(value, (int, str)):
        return None if value is None else str(value)
    joined = ",".join(str(radio_id) for radio_id in value)
    if not joined:
        raise ValueError("radio_id is empty. Leave it out to ask for all of your streams")
    return joined


def fields(extra: Mapping[str, str] | None, **typed: Any) -> dict[str, str]:
    """The form fields: the extra ones, and the typed ones that have a value, which win."""
    given = {name: str(value) for name, value in typed.items() if value is not None}
    return {**(extra or {}), **given}


def group_by_field(value: str | Iterable[str] | None) -> str | None:
    return value if value is None or isinstance(value, str) else ",".join(value)


def parts_of(
    from_time: int | None, to_time: int | None, order: str,
) -> list[tuple[int | None, int | None]]:
    """The ranges to ask for one after another, in the order of the plays."""
    if from_time is None:
        return [(None, to_time)]
    end = int(time.time()) if to_time is None else to_time
    if end - from_time > _YEARS_100:
        raise ValueError(
            "from_time and to_time are more than 100 years apart. "
            "Leave to_time out to get the plays until now",
        )
    parts: list[tuple[int | None, int | None]] = []
    # A rest of up to a day goes into the last part. "The last 5 seconds" would fail as a request
    # of its own if the clock here is a bit fast: it would begin in the server's future.
    while end - from_time > _PART + 86400:
        parts.append((from_time, from_time + _PART))
        from_time += _PART
    parts.append((from_time, to_time))
    return parts[::-1] if order == "desc" else parts


def plays_requests(
    radio_id: int | str | Iterable[int] | None,
    from_time: datetime | float | None,
    to_time: datetime | float | None,
    order: str,
    page_size: int,
    extra: Mapping[str, str] | None,
) -> list[dict[str, str]]:
    """The form fields of the first request for each part of the time range."""
    ids = radio_ids(radio_id)
    parts = parts_of(unix_seconds("from_time", from_time), unix_seconds("to_time", to_time), order)
    return [
        fields(extra, radio_id=ids, from_time=since, to_time=until, order=order, limit=page_size)
        for since, until in parts
    ]


def next_page_request(data: Mapping[str, str], cursor: str) -> dict[str, str]:
    """The cursor stands for the streams, the times and the order: the API refuses other values."""
    in_cursor = ("radio_id", "from_time", "to_time", "order")
    return {**{k: v for k, v in data.items() if k not in in_cursor}, "cursor": cursor}


def parse_plays_page(result: Any) -> StreamPlaysPage:
    found = result if isinstance(result, dict) else {}
    raw = found.get("plays")
    entries = raw if isinstance(raw, list) else []
    plays = [_parse_play(play) for play in entries if isinstance(play, dict)]
    extra = {k: v for k, v in found.items() if k not in ("plays", "next_cursor")}
    return StreamPlaysPage(plays=plays, next_cursor=found.get("next_cursor") or None, **extra)


def parse_report_file(resp: HTTPResponse, kind: str) -> StreamReportFile:
    """The report file of a response that isn't an error of the API."""
    if resp.content_type in ("", "application/json", "text/html"):
        raise AudDSerializationError(
            f"Expected a {kind} file, got {resp.content_type or 'no content type'}",
            raw_text=resp.raw_text,
        )
    found = re.search(r'filename="?([^";]+)', resp.content_disposition)
    # only the name: a folder in it would be a surprise for somebody who saves the file
    name = re.split(r"[/\\]", found[1])[-1].strip(". ") if found else ""
    return StreamReportFile(content=resp.content, filename=name or f"audd-airplay.{kind}")


def report_fields(
    from_time: datetime | float,
    to_time: datetime | float,
    radio_id: int | str | Iterable[int] | None,
    group_by: str | Iterable[str] | None,
    timezone: str | None,
    extra: Mapping[str, str] | None,
) -> dict[str, str]:
    """The form fields that both kinds of report have."""
    return fields(
        extra,
        from_time=unix_seconds("from_time", from_time),
        to_time=unix_seconds("to_time", to_time),
        radio_id=radio_ids(radio_id),
        group_by=group_by_field(group_by),
        timezone=timezone,
    )
