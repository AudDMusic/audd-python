"""Pure helpers used by streams.* and callbacks. No HTTP, no SDK state."""
from __future__ import annotations

import hashlib
import json as _json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from audd.errors import AudDInvalidRequestError, AudDSerializationError
from audd.models import (
    StreamCallbackMatch,
    StreamCallbackNotification,
    StreamCallbackSong,
    StreamPlay,
    _coerce_int,
    _coerce_model_list,
)

# A callback has a few nested levels. Python's own limit for JSON can be too high for a
# thread with a small stack, and then thousands of brackets would end the whole process.
_MAX_LEVELS = 100
_TEXT_OR_BRACKET = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[\]{}]', re.DOTALL)


class DuplicateReturnParameterError(AudDInvalidRequestError):
    """Raised when streams.set_callback_url is given both a URL containing
    ?return=... AND a return_metadata argument — conflicting intent."""

    def __init__(self) -> None:
        super().__init__(
            error_code=0,
            message=(
                "URL already contains a `return` query parameter; pass return_metadata=None "
                "or remove the parameter from the URL — refusing to silently overwrite."
            ),
            http_status=0,
            request_id=None,
        )


def derive_longpoll_category(api_token: str, radio_id: int) -> str:
    """Compute the 9-char longpoll category locally from token + radio_id.

    Formula (per docs.audd.io/streams.md): hex-MD5 of (hex-MD5 of api_token,
    concatenated with the radio_id rendered as a decimal string), truncated
    to the first 9 hex chars.
    """
    inner = hashlib.md5(api_token.encode("utf-8")).hexdigest()
    full = hashlib.md5((inner + str(radio_id)).encode("utf-8")).hexdigest()
    return full[:9]


def parse_callback(
    body: dict[str, Any] | bytes | str,
) -> tuple[StreamCallbackMatch | None, StreamCallbackNotification | None]:
    """Parse a callback POST body into a typed match or notification.

    Recognition callbacks have an outer ``result`` block; notification
    callbacks have a ``notification`` block; the discrimination is by-key.
    On success exactly one of ``(match, notification)`` is non-None.

    ``body`` may be the parsed JSON dict, raw bytes, or a JSON string. Use
    :py:func:`audd.streams.Streams.handle_callback` (or ``handle_callback``
    on :class:`AsyncStreams`) when you have a framework request object.

    Raises:
        AudDSerializationError: body isn't valid JSON, or has neither
            ``result`` nor ``notification``, or a ``result`` block is empty.
    """
    payload = _coerce_to_dict(body)

    notification = payload.get("notification")
    if isinstance(notification, dict):
        try:
            notif = StreamCallbackNotification.model_validate(notification)
        except Exception as exc:  # pydantic.ValidationError, etc.
            raise AudDSerializationError(
                f"callback notification: {exc}",
                raw_text=_repr_body(body),
            ) from exc
        notif.time = _coerce_int(payload.get("time"))
        notif.raw_response = payload
        return None, notif

    if "result" in payload:
        match = _parse_match(payload, body)
        return match, None

    raise AudDSerializationError(
        "callback body has neither result nor notification",
        raw_text=_repr_body(body),
    )


def _coerce_to_dict(body: dict[str, Any] | bytes | str) -> dict[str, Any]:
    if isinstance(body, dict):
        return body
    raw_text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    try:
        _check_levels(raw_text)
        parsed = _json.loads(raw_text)
    except (ValueError, RecursionError) as exc:  # also a number that is too long, or nesting
        raise AudDSerializationError(
            f"callback body is not valid JSON: {exc}",
            raw_text=raw_text,
        ) from exc
    if not isinstance(parsed, dict):
        raise AudDSerializationError(
            "callback body is not a JSON object",
            raw_text=raw_text,
        )
    return parsed


def _check_levels(text: str) -> None:
    if text.count("[") + text.count("{") <= _MAX_LEVELS:
        return
    level = 0
    for found in _TEXT_OR_BRACKET.finditer(text):
        first = found.group()[0]
        if first in "[{":
            level += 1
            if level > _MAX_LEVELS:
                raise ValueError(f"more than {_MAX_LEVELS} nested levels")
        elif first in "]}":
            level -= 1


def _parse_match(
    payload: dict[str, Any],
    original_body: dict[str, Any] | bytes | str,
) -> StreamCallbackMatch:
    inner = payload.get("result") or {}
    if not isinstance(inner, dict):
        raise AudDSerializationError(
            "callback result block is not an object",
            raw_text=_repr_body(original_body),
        )
    results_raw = inner.get("results")
    if not isinstance(results_raw, list):
        results_raw = []
    candidates = [s for s in results_raw if isinstance(s, dict)]
    if not candidates:
        raise AudDSerializationError(
            "callback result.results is empty",
            raw_text=_repr_body(original_body),
        )
    try:
        songs = [StreamCallbackSong.model_validate(s) for s in candidates]
    except Exception as exc:
        raise AudDSerializationError(
            f"callback result.results entry: {exc}",
            raw_text=_repr_body(original_body),
        ) from exc
    # Build the flat StreamCallbackMatch — model_validate on a copy of the
    # inner dict carries top-level extras (radio_id, timestamp, play_length
    # known; everything else lands in model_extra).
    match_data = {k: v for k, v in inner.items() if k != "results"}
    match_data["song"] = songs[0]
    match_data["alternatives"] = songs[1:]
    try:
        match = StreamCallbackMatch.model_validate(match_data)
    except Exception as exc:
        raise AudDSerializationError(
            f"callback result: {exc}",
            raw_text=_repr_body(original_body),
        ) from exc
    match.raw_response = payload
    return match


def _parse_play(raw: dict[str, Any]) -> StreamPlay:
    """One entry of getStreamPlays: the same content as a result callback, plus its ID and start."""
    songs = _coerce_model_list(raw.get("results"), StreamCallbackSong) or [StreamCallbackSong()]
    known = {k: v for k, v in raw.items() if k != "results"}
    play = StreamPlay.model_validate({**known, "song": songs[0], "alternatives": songs[1:]})
    play.raw_response = raw
    return play


def _repr_body(body: dict[str, Any] | bytes | str) -> str:
    """Best-effort string representation of the original body for error diagnostics."""
    if isinstance(body, str):
        return body
    if isinstance(body, bytes):
        return body.decode("utf-8", errors="replace")
    try:
        return _json.dumps(body)
    except Exception:
        return repr(body)


def add_return_to_url(
    url: str,
    return_metadata: str | list[str] | None,
) -> str:
    """Append `?return=<metadata>` (or merge as `&return=`) to the callback URL.

    If `return_metadata` is None, return the URL unchanged.
    If the URL already has a `return` query parameter, raise to avoid silent overwrite.
    """
    if return_metadata is None:
        return url

    metadata = (
        ",".join(return_metadata)
        if isinstance(return_metadata, list)
        else return_metadata
    )

    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    if "return" in qs:
        raise DuplicateReturnParameterError()
    qs["return"] = [metadata]
    new_query = urlencode([(k, v) for k, vs in qs.items() for v in vs])
    return urlunparse(parsed._replace(query=new_query))
