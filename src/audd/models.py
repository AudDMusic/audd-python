"""Typed models. Forward-compat: extra='allow' on every model so unknown fields
round-trip through `model_extra` and attribute access."""
from __future__ import annotations

import math
import sys
import types
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, TextIO, Union, get_args, get_origin
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

StreamingProvider = Literal["spotify", "apple_music", "deezer", "napster", "youtube"]

# What to add to a lis.tn link to be redirected to the provider. Napster has
# shut down: "napster" is still accepted, and has no URL.
_LIS_TN_KEYS: dict[str, str] = {
    "spotify": "spotify", "apple_music": "apple", "deezer": "deezer", "youtube": "youtube",
}


def _check_provider(provider: str) -> None:
    if provider not in get_args(StreamingProvider):
        raise ValueError(
            f"Unknown streaming provider: {provider!r}. Valid: {', '.join(_LIS_TN_KEYS)}",
        )


def _lis_tn_url(song_link: str | None, key: str | None) -> str | None:
    """Return ``f"{song_link}?{key}"`` only when ``song_link`` is a lis.tn URL.

    Returns None for non-lis.tn (e.g., YouTube song_links) and when no
    song_link or no key is present.
    """
    if key is None:
        return None
    if not song_link:
        return None
    parsed = urlparse(song_link)
    if parsed.hostname != "lis.tn":
        return None
    sep = "&" if parsed.query else "?"
    return f"{song_link}{sep}{key}"


# Strings a wrong-typed bool field accepts, both ways (case-insensitive,
# trimmed). Anything outside the whitelist degrades to None — never a guess.
_BOOL_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_BOOL_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


def _parse_numeric_string(text: str) -> float | None:
    """Strict full-string numeric parse after trimming.

    Accepts plain and scientific decimals ("85", " 8.5 ", "1e5"). Rejects
    partial matches ("85abc"), hex ("0x1A"), underscores, and anything
    non-finite ("NaN", "Infinity", overflowing exponents) — returns None.
    """
    s = text.strip()
    if not s or "_" in s:
        return None
    try:
        value = float(s)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _coerce_str(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (bool, int, float)):
        return str(value)
    return None


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        num = _parse_numeric_string(value)
        return int(num) if num is not None else None
    return None


def _coerce_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = float(value)
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _parse_numeric_string(value)
    return None


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in _BOOL_TRUE_STRINGS:
            return True
        if s in _BOOL_FALSE_STRINGS:
            return False
    return None


_SCALAR_COERCERS: dict[type, Any] = {
    str: _coerce_str,
    int: _coerce_int,
    float: _coerce_float,
    bool: _coerce_bool,
}


def _coerce_to_annotation(value: Any, annotation: Any) -> Any:
    """Coerce a wrong-typed value toward a field's scalar annotation, or None.

    Unions (``int | None``, ``int | str | None``) try each scalar member in
    declaration order; the first successful coercion wins. Non-scalar targets
    (models, lists, dicts) are never coerced — a wrong-shaped container
    degrades to None.
    """
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        candidates = get_args(annotation)
    else:
        candidates = (annotation,)
    for target in candidates:
        coercer = _SCALAR_COERCERS.get(target)
        if coercer is None:
            continue
        coerced = coercer(value)
        if coerced is not None:
            return coerced
    return None


class _Forward(BaseModel):
    """Base for every model — accepts unknown fields and exposes them in model_extra."""

    # strict + no inf/nan: well-typed responses validate directly; every
    # wrong-typed scalar funnels into the wrap validator below, where the
    # family coercion policy (not pydantic's lax rules) decides the outcome.
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="allow",
        populate_by_name=True,
        str_strip_whitespace=False,
        strict=True,
        allow_inf_nan=False,
    )

    if TYPE_CHECKING:
        # pydantic declares it as possibly None, for models that don't accept unknown fields.
        @property
        def model_extra(self) -> dict[str, Any]: ...

    @model_validator(mode="wrap")
    @classmethod
    def _tolerate_wrong_typed_fields(
        cls, data: Any, handler: ValidatorFunctionWrapHandler,
    ) -> Any:
        """Parse API responses leniently: a wrong-typed scalar field is
        coerced when convertible and degrades to its default (``None``)
        when it isn't. The whole model never fails over one field.

        The server occasionally ships fields whose type differs from the
        documented shape (or changes shape across releases). Response parsing
        must never raise for that — only ``status=error`` bodies, undecodable
        JSON, transport failures, and caller-input errors may raise. Each
        field that fails validation is coerced toward its declared scalar
        type (``"85"`` → 85, ``123`` → ``"123"``, ``8.9`` → 8, numbers → bool
        via ``!= 0``, whitelisted bool strings both ways); values that can't
        be converted — and wrong-shaped containers — are dropped, falling
        back to the field default. The original value of a dropped field is
        still discoverable via ``raw_response`` where the SDK provides it.
        """
        if not isinstance(data, dict):
            # Not an object at all (e.g. a bare string where a metadata block
            # belongs). Let the container decide — unions fall back to None,
            # list coercers skip the element.
            return handler(data)
        cleaned = dict(data)
        coerced_keys: set[str] = set()
        # Each pass either coerces a field (at most once per key) or drops
        # it, so passes are bounded by twice the number of declared fields.
        for _ in range(2 * len(cls.model_fields) + 1):
            try:
                return handler(cleaned)
            except ValidationError as exc:
                bad_keys = {
                    err["loc"][0]
                    for err in exc.errors()
                    if err["loc"] and err["loc"][0] in cleaned
                }
                if not bad_keys:
                    raise
                for key in bad_keys:
                    coerced = None
                    if isinstance(key, str) and key not in coerced_keys:
                        coerced_keys.add(key)
                        field = cls.model_fields.get(key)
                        if field is not None:
                            coerced = _coerce_to_annotation(cleaned[key], field.annotation)
                    if coerced is None:
                        del cleaned[key]
                    else:
                        cleaned[key] = coerced
        return handler(cleaned)


def _offset_to_seconds(offset: str | None) -> float | None:
    """Parse a chunk offset (``"SS"``, ``"MM:SS"``, or ``"HH:MM:SS"``, or a
    bare number) into seconds. Returns ``None`` for missing/unparseable input —
    response parsing never raises on a malformed field."""
    if offset is None:
        return None
    text = str(offset).strip()
    if not text:
        return None
    try:
        total = 0.0
        for part in text.split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return None
    return total if math.isfinite(total) else None


def _coerce_model_list(value: Any, model: type[BaseModel]) -> list[Any]:
    """Best-effort list-of-model coercion that never raises.

    A successful API response must parse even when a list field is missing,
    is not a list, or carries a malformed element. Missing/None/non-list →
    empty list; each element that fails validation is skipped rather than
    aborting the whole parse.
    """
    if not isinstance(value, list):
        return []
    out: list[Any] = []
    for item in value:
        if isinstance(item, model):
            out.append(item)
            continue
        try:
            out.append(model.model_validate(item))
        except Exception:  # degrade, never raise on response parse
            continue
    return out


class AppleMusicMetadata(_Forward):
    artistName: str | None = None
    url: str | None = None
    durationInMillis: int | None = None
    name: str | None = None
    isrc: str | None = None
    albumName: str | None = None
    trackNumber: int | None = None
    composerName: str | None = None
    discNumber: int | None = None
    releaseDate: str | None = None


class SpotifyMetadata(_Forward):
    id: str | None = None
    name: str | None = None
    duration_ms: int | None = None
    explicit: bool | None = None
    popularity: int | None = None
    track_number: int | None = None
    type: str | None = None
    uri: str | None = None


class DeezerMetadata(_Forward):
    id: int | None = None
    title: str | None = None
    duration: int | None = None
    link: str | None = None


class NapsterMetadata(_Forward):
    """Deprecated: Napster has shut down, and the API no longer returns its data."""

    id: str | None = None
    name: str | None = None
    isrc: str | None = None
    artistName: str | None = None
    albumName: str | None = None


class MusicBrainzEntry(_Forward):
    id: str | None = None
    score: int | str | None = None
    title: str | None = None
    length: int | None = None


class RecognitionResult(_Forward):
    timecode: str | None = None
    audio_id: int | None = None
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    release_date: str | None = None
    label: str | None = None
    song_link: str | None = None
    isrc: str | None = None
    upc: str | None = None
    apple_music: AppleMusicMetadata | None = None
    spotify: SpotifyMetadata | None = None
    deezer: DeezerMetadata | None = None
    napster: NapsterMetadata | None = None
    """Deprecated: Napster has shut down, and the API no longer returns its data."""
    musicbrainz: list[MusicBrainzEntry] | None = None

    @field_validator("musicbrainz", mode="before")
    @classmethod
    def _coerce_musicbrainz(cls, v: Any) -> Any:
        if v is None:
            return None
        return _coerce_model_list(v, MusicBrainzEntry)

    def __repr__(self) -> str:
        parts: list[str] = []
        if self.artist:
            parts.append(f"artist={self.artist!r}")
        if self.title:
            parts.append(f"title={self.title!r}")
        parts.append(f"timecode={self.timecode!r}")
        if self.song_link:
            parts.append(f"song_link={self.song_link!r}")
        return f"<RecognitionResult {' '.join(parts)}>"

    def pretty_print(self, *, stream: TextIO | None = None) -> None:
        """Print the full model state — typed fields plus any extras — as indented JSON.

        Useful during development to see exactly what the API returned. The
        default :py:meth:`__repr__` is intentionally terse for logs; reach for
        this when you want everything.
        """
        out = stream if stream is not None else sys.stdout
        out.write(self.model_dump_json(indent=2))
        out.write("\n")

    @property
    def is_custom_match(self) -> bool:
        return self.audio_id is not None

    @property
    def is_public_match(self) -> bool:
        return self.audio_id is None and (self.artist is not None or self.title is not None)

    @property
    def thumbnail_url(self) -> str | None:
        """Cover-art URL for lis.tn-hosted song_links, else None.

        Appends `?thumb` (or `&thumb` if the link already has a query) — only for
        hosts where AudD's image endpoint exists. YouTube and other hosts return None.
        """
        return _lis_tn_url(self.song_link, "thumb")

    def streaming_url(self, provider: StreamingProvider) -> str | None:
        """Direct or redirect URL for a streaming provider, with smart fallback.

        Resolution order:

        1. **Direct URL from the metadata block** when the user requested that
           provider via ``return=`` (e.g. ``apple_music.url``,
           ``spotify.external_urls["spotify"]``, ``deezer.link``).
           Direct = no redirect, faster for clients.
        2. **lis.tn redirect**, such as ``f"{song_link}?spotify"``, when
           ``song_link`` is a lis.tn URL. Works regardless of whether
           ``return=`` was set.
        3. ``None`` when neither path resolves (e.g., YouTube ``song_link`` and
           the user didn't request the provider's metadata).

        Valid providers: ``"spotify"``, ``"apple_music"``, ``"deezer"``,
        ``"youtube"``. (``"youtube"`` has no metadata-block fallback — only the
        lis.tn redirect path. ``"napster"`` has no URL any more.)
        """
        _check_provider(provider)
        direct = self._direct_streaming_url(provider)
        if direct is not None:
            return direct
        return _lis_tn_url(self.song_link, _LIS_TN_KEYS.get(provider))

    def _direct_streaming_url(self, provider: str) -> str | None:
        """Pull a direct URL out of the corresponding metadata block, if present."""
        if provider == "apple_music" and self.apple_music is not None:
            url = getattr(self.apple_music, "url", None)
            if isinstance(url, str) and url:
                return url
        elif provider == "spotify" and self.spotify is not None:
            extra = getattr(self.spotify, "model_extra", None) or {}
            ext_urls = extra.get("external_urls")
            if isinstance(ext_urls, dict):
                url = ext_urls.get("spotify")
                if isinstance(url, str) and url:
                    return url
            uri = getattr(self.spotify, "uri", None)
            if isinstance(uri, str) and uri:
                return uri
        elif provider == "deezer" and self.deezer is not None:
            link = getattr(self.deezer, "link", None)
            if isinstance(link, str) and link:
                return link
        # youtube has no metadata block; lis.tn redirect is the only path.
        return None

    def streaming_urls(self) -> dict[str, str]:
        """All providers with a resolvable URL — direct or via lis.tn redirect.

        Returns ``{provider: url}`` for every provider where either the
        metadata block carries a direct URL OR the ``song_link`` is a lis.tn
        URL. Empty dict if neither path resolves for any provider.
        """
        out: dict[str, str] = {}
        for p in _LIS_TN_KEYS:
            url = self.streaming_url(p)  # type: ignore[arg-type]
            if url is not None:
                out[p] = url
        return out

    def preview_url(self) -> str | None:
        """First available 30-second audio preview URL, in priority order.

        Picks the first non-empty URL from ``apple_music.previews[0].url``,
        then ``spotify.preview_url``, then ``deezer.preview``. Returns None if
        no metadata block carries a preview.

        **Note:** previews are governed by their respective providers'
        terms of use (Apple Music, Spotify, Deezer). The SDK consumer is
        responsible for honoring those terms — including caching restrictions,
        attribution requirements, and any redistribution constraints.
        """
        # Apple Music: previews is a list of {"url": "..."} entries.
        if self.apple_music is not None:
            previews = getattr(self.apple_music, "previews", None)
            if previews is None:
                # Forward-compat: the field may live in model_extra if not typed.
                extra = getattr(self.apple_music, "model_extra", None) or {}
                previews = extra.get("previews")
            if isinstance(previews, list) and previews:
                first = previews[0]
                if isinstance(first, dict):
                    url = first.get("url")
                    if isinstance(url, str) and url:
                        return url
        # Spotify: preview_url field directly.
        if self.spotify is not None:
            spurl = getattr(self.spotify, "preview_url", None)
            if spurl is None:
                extra = getattr(self.spotify, "model_extra", None) or {}
                spurl = extra.get("preview_url")
            if isinstance(spurl, str) and spurl:
                return spurl
        # Deezer: preview field directly.
        if self.deezer is not None:
            dz = getattr(self.deezer, "preview", None)
            if dz is None:
                extra = getattr(self.deezer, "model_extra", None) or {}
                dz = extra.get("preview")
            if isinstance(dz, str) and dz:
                return dz
        return None


class EnterpriseMatch(_Forward):
    score: int | None = None
    timecode: str | None = None
    audio_id: int | None = None
    """Set only on matches from your custom catalog: the ``audio_id`` you
    passed to ``custom_catalog.add``. ``None`` for public matches."""
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    release_date: str | None = None
    label: str | None = None
    isrc: str | None = None
    upc: str | None = None
    song_link: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None
    start_seconds: float | None = None
    """Where this song starts in your file, in seconds (e.g. ``64.2``). Computed
    by the client from the fragment's file position and the in-fragment offset.
    ``None`` if the position can't be determined. ``start_offset``/``end_offset``
    are the raw, fragment-relative millisecond values behind this."""
    end_seconds: float | None = None
    """Where this song ends in your file, in seconds. ``None`` if unknown, for
    example if the match has no ``end_offset``."""

    def __repr__(self) -> str:
        parts: list[str] = []
        if self.artist:
            parts.append(f"artist={self.artist!r}")
        if self.title:
            parts.append(f"title={self.title!r}")
        if self.audio_id is not None:
            parts.append(f"audio_id={self.audio_id!r}")
        parts.append(f"timecode={self.timecode!r}")
        parts.append(f"score={self.score!r}")
        if self.song_link:
            parts.append(f"song_link={self.song_link!r}")
        return f"<EnterpriseMatch {' '.join(parts)}>"

    def pretty_print(self, *, stream: TextIO | None = None) -> None:
        """Print the full model state as indented JSON.

        See :py:meth:`RecognitionResult.pretty_print`.
        """
        out = stream if stream is not None else sys.stdout
        out.write(self.model_dump_json(indent=2))
        out.write("\n")

    @property
    def is_custom_match(self) -> bool:
        return self.audio_id is not None

    @property
    def is_public_match(self) -> bool:
        return self.audio_id is None and (self.artist is not None or self.title is not None)

    @property
    def thumbnail_url(self) -> str | None:
        """Cover-art URL for lis.tn-hosted song_links, else None."""
        return _lis_tn_url(self.song_link, "thumb")

    def streaming_url(self, provider: StreamingProvider) -> str | None:
        """Redirect URL for a streaming provider — see RecognitionResult.streaming_url."""
        _check_provider(provider)
        return _lis_tn_url(self.song_link, _LIS_TN_KEYS.get(provider))

    def streaming_urls(self) -> dict[str, str]:
        """All providers' redirect URLs — see RecognitionResult.streaming_urls."""
        out: dict[str, str] = {}
        for p, key in _LIS_TN_KEYS.items():
            url = _lis_tn_url(self.song_link, key)
            if url is not None:
                out[p] = url
        return out


class EnterpriseChunkResult(_Forward):
    songs: list[EnterpriseMatch] = []
    offset: str | None = None

    @field_validator("songs", mode="before")
    @classmethod
    def _coerce_songs(cls, v: Any) -> Any:
        return _coerce_model_list(v, EnterpriseMatch)


class Stream(_Forward):
    radio_id: int | None = None
    url: str | None = None
    stream_running: bool | None = None
    longpoll_category: str | None = None


class CatalogSong(_Forward):
    """A song in your custom catalog, from ``custom_catalog.list``."""

    audio_id: int | None = None
    """The ID that you passed to ``custom_catalog.add``."""
    duration_ms: int | None = None
    """How long the song is, in milliseconds."""


class StreamCallbackSong(_Forward):
    """One candidate song in a recognition match.

    A match's ``song`` is the top match; its ``alternatives`` are other
    candidates for the same play.
    """

    audio_id: int | None = None
    """Set only on matches from your custom catalog: the ``audio_id`` you
    passed to ``custom_catalog.add``. ``None`` for public matches."""
    artist: str | None = None
    title: str | None = None
    score: int | None = None
    album: str | None = None
    release_date: str | None = None
    label: str | None = None
    song_link: str | None = None
    isrc: str | None = None
    upc: str | None = None
    apple_music: AppleMusicMetadata | None = None
    spotify: SpotifyMetadata | None = None
    deezer: DeezerMetadata | None = None
    napster: NapsterMetadata | None = None
    """Deprecated: Napster has shut down, and the API no longer returns its data."""
    musicbrainz: list[MusicBrainzEntry] | None = None

    @field_validator("musicbrainz", mode="before")
    @classmethod
    def _coerce_musicbrainz(cls, v: Any) -> Any:
        if v is None:
            return None
        return _coerce_model_list(v, MusicBrainzEntry)


class StreamCallbackMatch(_Forward):
    """One recognition event from a stream callback or longpoll: one play of a song.

    The top match is always available as ``song``. Other candidates for the same
    play, which **may have a different artist or title** from the top match, are
    in ``alternatives``.

    The full unparsed callback body is available as ``raw_response`` for
    debugging or forwarding; unknown top-level keys round-trip through
    :py:attr:`pydantic.BaseModel.model_extra`.
    """

    radio_id: int | None = None
    timestamp: str | None = None
    play_length: int | None = None
    song: StreamCallbackSong = None  # type: ignore[assignment]  # the parser always sets it
    alternatives: list[StreamCallbackSong] = []
    raw_response: dict[str, Any] | None = None

    @field_validator("alternatives", mode="before")
    @classmethod
    def _coerce_alternatives(cls, v: Any) -> Any:
        return _coerce_model_list(v, StreamCallbackSong)


class StreamPlay(StreamCallbackMatch):
    """One stored play of a song on a stream: what the callback for it had, plus
    ``play_id`` and ``start_time``.

    ``play_length`` is ``None`` for streams with ``callbacks="before"``.
    ``raw_response`` is the play as the API returned it.
    """

    play_id: str | None = None
    """The ID of the play. It's the same in every request, so you can use it as a key."""
    start_time: int | None = None
    """When the play started, in seconds since 1970. ``timestamp`` has the same time as text."""


class StreamPlaysPage(_Forward):
    """One page of stored plays."""

    plays: list[StreamPlay] = []
    next_cursor: str | None = None
    """Pass it as ``cursor`` to get the next page. ``None`` on the last page."""


class StreamReportRow(_Forward):
    """How often one song was played. Which fields are set depends on ``group_by``."""

    radio_id: int | None = None
    """The stream, if the report is grouped by stream."""
    date: str | None = None
    """The day (``YYYY-MM-DD``) in the time zone of the report, if it is grouped by day."""
    artist: str = ""
    title: str = ""
    album: str = ""
    label: str = ""
    isrc: str = ""
    upc: str = ""
    audio_id: int | None = None
    """Set only for songs from your custom catalog."""
    plays: int = 0
    play_length: int = 0
    """For how long the song was played in all of these plays together, in seconds. Plays
    without a length count as 0, for example all plays of streams with ``callbacks="before"``."""


@dataclass(frozen=True)
class StreamReportFile:
    """An airplay report as a CSV or Excel file."""

    content: bytes = field(repr=False)
    filename: str
    """A name for the file, for example ``audd-airplay-20261201-20261231.csv``."""


class StreamCallbackNotification(_Forward):
    """Stream lifecycle event (e.g. ``stream stopped``, ``can't connect``)."""

    radio_id: int | None = None
    stream_running: bool | None = None
    notification_code: int | None = None
    notification_message: str | None = None
    # Outer ``time`` field on the callback envelope (epoch seconds).
    # Sits next to the ``notification`` block in the JSON, not inside it.
    time: int | None = None
    raw_response: dict[str, Any] | None = None


class LyricsResult(_Forward):
    artist: str | None = None
    title: str | None = None
    lyrics: str | None = None
    song_id: int | None = None
    media: str | None = None
    full_title: str | None = None
    artist_id: int | None = None
    song_link: str | None = None
