# audd-python

[![Powered by AudD](https://img.shields.io/badge/Music_Recognition-AudD_API-2a4eef)](https://audd.io)
[![CI](https://github.com/AudDMusic/audd-python/actions/workflows/ci.yml/badge.svg)](https://github.com/AudDMusic/audd-python/actions/workflows/ci.yml)
[![Contract](https://github.com/AudDMusic/audd-python/actions/workflows/contract.yml/badge.svg)](https://github.com/AudDMusic/audd-python/actions/workflows/contract.yml)
[![PyPI](https://img.shields.io/pypi/v/audd.svg)](https://pypi.org/project/audd/)
[![Python versions](https://img.shields.io/pypi/pyversions/audd.svg)](https://pypi.org/project/audd/)

Official Python SDK for [music recognition API](https://audd.io): identify music from a short audio clip, a long audio file, or a live stream.

The API itself is so simple that it can easily be used even without an SDK: [docs.audd.io](https://docs.audd.io).

## Quickstart

```bash
pip install audd
```

Get your API token at [dashboard.audd.io](https://dashboard.audd.io). The first 300 requests are free.

Recognize from a URL:

```python
from audd import AudD

audd = AudD("your-api-token")
result = audd.recognize("https://audd.tech/example.mp3")
if result:
    print(f"{result.artist} — {result.title}")
```

Recognize from a local file:

```python
from audd import AudD

audd = AudD("your-api-token")
result = audd.recognize("/path/to/clip.mp3")
if result:
    print(f"{result.artist} — {result.title}")
```

`recognize()` accepts a URL, a filesystem path, a file-like object opened in binary mode, or `bytes` — it auto-detects. It returns a `RecognitionResult` on a match, or `None` when the clip isn't recognized.

For longer audio files (full-length songs, short-form videos, podcasts, broadcasts, DJ sets), use `recognize_enterprise(source, limit=...)` — it returns a `list[EnterpriseMatch]`, one per song detected across the file.

## Authentication

Pass the token positionally:

```python
audd = AudD("your-token")
```

Or omit it and set `AUDD_API_TOKEN` in the environment — the SDK reads it on construction:

```python
import os
os.environ["AUDD_API_TOKEN"] = "your-token"
audd = AudD()
```

For long-running services that rotate tokens (e.g., from a secret manager), call `audd.set_api_token(new_token)`. In-flight requests finish on the previous token; subsequent requests use the new one.

## What you get back

By default `recognize()` returns the core tags plus AudD's universal song link — no metadata-block opt-in needed:

```python
from audd import AudD

audd = AudD()
result = audd.recognize("https://audd.tech/example.mp3")
if result is None:
    raise SystemExit("no match")

# Core tags
print(result.artist, "—", result.title)
print(result.album, result.release_date, result.label)

# AudD's universal song page (works in any browser, links into all providers)
print(result.song_link)

# Helpers — driven off song_link, work without any return_metadata opt-in
print(result.thumbnail_url)             # cover-art URL, or None
print(result.streaming_url("spotify"))  # direct or lis.tn redirect, or None
print(result.streaming_urls())          # {"spotify": "...", "deezer": "...", ...}
```

If you need provider-specific metadata blocks, opt in per call. Request only what you need — each provider you ask for adds latency:

```python
result = audd.recognize(
    "https://audd.tech/example.mp3",
    return_metadata=["apple_music", "spotify"],
)
if result:
    if result.apple_music:
        print(result.apple_music.url)  # direct Apple Music link
    if result.spotify:
        print(result.spotify.uri)      # spotify:track:...
    print(result.preview_url())        # first preview across requested providers, or None
```

Valid `return_metadata` values: `apple_music`, `spotify`, `deezer`, `musicbrainz`. An attribute is `None` when you didn't request it, or when there's no data from that provider for the song.

`EnterpriseMatch` (returned by `recognize_enterprise`) carries the same core tags plus `score`, `isrc`, `upc`, `audio_id` for custom-catalog matches, and — the fields you need for a long file — **`start_seconds` and `end_seconds`**: where this song plays in your file, in seconds (e.g. `64.2` to `71.8`). Feed them straight to a player or `ffmpeg`. They're computed for you while parsing the chunked enterprise response, and `recognize_enterprise` requests accurate offsets by default so they're precise to the sub-second. If the response doesn't say where the song ends, `end_seconds` is `None`. (`start_offset`/`end_offset` are the raw millisecond positions *within* AudD's internal 12-second scan fragment that these are derived from; you rarely need them directly.) Access to `isrc`, `upc`, and `score` requires a Startup plan or higher — [contact us](mailto:api@audd.io) for enterprise features.

For ad-hoc inspection during development, `result.pretty_print()` dumps the full state — typed fields plus everything in `model_extra` — as indented JSON.

## Reading additional metadata

The typed models cover what AudD documents. To read additional fields the server returns, go through `model_extra`:

```python
result = audd.recognize("https://audd.tech/example.mp3", return_metadata=["apple_music"])
if result:
    # Top-level extras
    genre = result.model_extra.get("genre")

    # Nested extras inside a typed metadata block
    if result.apple_music:
        artwork = result.apple_music.model_extra.get("artwork")
```

This is the supported API for fields outside the typed surface, such as per-account custom fields.

For the **request** side, every call accepts an `extra_parameters` dict for sending additional form fields the typed kwargs don't cover:

```python
result = audd.recognize(
    "https://audd.tech/example.mp3",
    return_metadata="apple_music",
    extra_parameters={"some_beta_flag": "true"},
)
```

The same `extra_parameters` kwarg is on `recognize_enterprise`, `streams.set_callback_url`, `streams.add`, and the methods for [past plays and airplay reports](#past-plays-and-airplay-reports). Typed kwargs win on collision: if `extra_parameters={"return": "spotify"}` and `return_metadata="apple_music"` are both set, the request sends `return=apple_music`.

## Async

Same surface, with `await`:

```python
import asyncio
from audd import AsyncAudD

async def main():
    async with AsyncAudD() as audd:
        result = await audd.recognize("https://audd.tech/example.mp3")
        print(result)

asyncio.run(main())
```

`AsyncAudD` exposes the same `recognize`, `recognize_enterprise`, `streams`, `custom_catalog`, and `advanced` namespaces as `AudD`. Use `async with` (or `await audd.aclose()`) to release the underlying `httpx.AsyncClient`.

## Errors

Every server-side error becomes a typed exception. The hierarchy lets you handle whole families with one `except`:

```
AudDError
├── AudDConnectionError       # network / TLS / timeout
├── AudDSerializationError    # malformed JSON
└── AudDAPIError              # status=error from server
    ├── AudDAuthenticationError   # 900 / 901 / 903
    ├── AudDQuotaError            # 902
    ├── AudDSubscriptionError     # 904 / 905
    │   └── AudDCustomCatalogAccessError  # 904 / 905 from custom_catalog
    ├── AudDInvalidRequestError   # 50 / 51 / 600 / 601 / 602 / 612 / 700–702 / 906
    ├── AudDInvalidAudioError     # 300 / 400 / 500
    ├── AudDStreamLimitError      # 610
    ├── AudDRateLimitError        # 611 / 613 / 614
    ├── AudDNotReleasedError      # 907
    ├── AudDBlockedError          # 19 / 31337
    ├── AudDNeedsUpdateError      # 20
    └── AudDServerError           # 100 / 1000 / unknown
```

Idiomatic catch:

```python
from audd import AudD, AudDAuthenticationError, AudDInvalidAudioError, AudDAPIError

try:
    result = AudD().recognize("https://audd.tech/example.mp3")
except AudDAuthenticationError as e:
    raise SystemExit(f"check your token: [#{e.error_code}] {e.message}")
except AudDInvalidAudioError as e:
    print(f"audio rejected: {e.message}")
except AudDAPIError as e:
    # Catch-all for anything the server reported
    print(f"AudD #{e.error_code}: {e.message} (request_id={e.request_id})")
```

Every `AudDAPIError` carries `error_code`, `message`, `http_status`, `request_id`, `requested_params`, `request_method`, `branded_message`, and `raw_response` — enough to log a full incident or open a support ticket.

## Configuration

```python
import httpx
from audd import AudD

audd = AudD(
    "your-token",
    max_retries=3,            # attempts per call, the first one included
    backoff_factor=0.5,       # initial backoff seconds (jittered)
    httpx_client=httpx.Client(proxy="http://corp-proxy:8080", timeout=60.0),
    on_event=lambda e: print(e),
)
```

**Timeouts.** The default `httpx` timeouts are 30s connect / 60s read for standard endpoints (90s for [past plays](#past-plays-and-airplay-reports) and the [custom catalog](#custom-catalog-advanced), 150s for airplay reports), 30s connect / 1 hour read for the enterprise endpoint (which can legitimately process multi-hour files), and the poll's `timeout` plus 10s read for longpoll. Override per call with `timeout=` (seconds) on `recognize` and `recognize_enterprise`.

**Retries.** Calls are classified by cost and retried accordingly:

| Class | Endpoints | Retried on |
|---|---|---|
| `RECOGNITION` | `recognize`, `recognize_enterprise`, `advanced.*` | connection errors **before** the upload completes, and 5xx responses |
| `READ` | `streams.list`, `streams.get_callback_url`, past plays, airplay reports, `custom_catalog.list`, longpoll | any network error, plus 408, 429, and 5xx |
| `MUTATING` | `streams.set_callback_url`, `streams.add`, `streams.delete`, `custom_catalog.delete` | connection errors **before** the upload completes — never 5xx (the change may already have been applied) |
| — | `custom_catalog.add` | never retried automatically — check the error before sending it again |

A 5xx response arrives after the upload, so each retry of a recognition sends the audio again: with `max_retries=1`, every call is sent once. A timeout or a dropped connection after the upload isn't retried, because the server may already have the audio.

**Custom HTTP client.** Inject your own `httpx.Client` (sync) or `httpx.AsyncClient` (async) to add proxies, mTLS, custom transports, or shared connection pools. The SDK adds its `User-Agent` if you don't set one. Standard endpoints use your client's own timeouts, so set `timeout=` on it (httpx defaults to 5s); the enterprise endpoint, longpoll, past plays, airplay reports, and the custom catalog always get the timeouts above.

**Inspection.** Pass an `on_event=` callable to receive a frozen `AudDEvent` for every `recognize` / `recognize_enterprise` request, response, and exception — useful for metrics, tracing, or dropping a `request_id` into your logs. Events never carry the api_token or request bytes; exceptions raised from the hook are swallowed so observability can't break the request path.

**Concurrency.** A single `AudD` (or `AsyncAudD`) instance is safe to share across threads, asyncio tasks, or worker processes — construct it once at startup and reuse it. The recommended pattern is one client per process.

## Streams

Real-time recognition off radio streams, broadcast feeds, and any other long-running URL. Configure once, then receive callbacks on your server, poll for events, or [read the plays later](#past-plays-and-airplay-reports).

```python
audd.streams.set_callback_url("https://your.server/audd-callback")
audd.streams.add("https://your.stream.url/listen.m3u8", radio_id=42)

for stream in audd.streams.list():
    print(stream.radio_id, stream.url, stream.stream_running)
```

Inside your callback receiver, hand the framework request to the SDK — it reads the body and parses it into a typed match or notification:

```python
from audd import AudDSerializationError

def on_callback(request):
    """Call this from your route, then answer 200 OK in every case."""
    try:
        match, notif = audd.streams.handle_callback(request)
    except AudDSerializationError as e:
        print("not a callback:", e)
        return
    if match:
        print(match.song.artist, "—", match.song.title)
    elif notif:
        print("notification:", notif.notification_message)
```

Answer `200 OK` to every POST on the callback path, and log a body you can't read: a callback that gets another status is [put in a queue and sent again](https://docs.audd.io/streams#using-callbacks).

A match is one play of a song. `match.song` is the top match; `match.alternatives` can have other candidates for the same play, sometimes with a different artist or title.

`handle_callback(request)` reads + parses; on `AsyncAudD` it awaits the body read. If you already have the bytes (queue consumer, replay tool), call `audd.streams.parse_callback(body)` instead — it accepts a `dict`, `bytes`, or `str`.

#### Per-framework wiring

Register a POST route and pass the request object to `on_callback()` from above.

`Flask`:

```python
from flask import Flask, request

app = Flask(__name__)

@app.post("/audd-callback")
def audd_callback():
    on_callback(request)
    return "", 200
```

`Django` (function-based view; add the URL to `urls.py`):

```python
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

@csrf_exempt
@require_POST
def audd_callback(request):
    on_callback(request)
    return HttpResponse(status=200)
```

`FastAPI` (uses `AsyncAudD`; `aiohttp` is the same with its own request and response):

```python
from audd import AsyncAudD, AudDSerializationError
from fastapi import FastAPI, Request

app = FastAPI()
audd = AsyncAudD()

@app.post("/audd-callback")
async def audd_callback(request: Request):
    try:
        match, notif = await audd.streams.handle_callback(request)
    except AudDSerializationError as e:
        print("not a callback:", e)
        return {"ok": True}
    if match:
        print(match.song.artist, "—", match.song.title)
    elif notif:
        print("notification:", notif.notification_message)
    return {"ok": True}
```

For frameworks that hand you only the raw body bytes (Sanic, Starlette without `Request`, queue consumers, replay tools), use `parse_callback`. It's a static method: a server that only receives callbacks needs no client and no API token.

```python
from audd.streams import Streams

match, notif = Streams.parse_callback(body_bytes)
```

### Longpoll

If you can't expose a public callback URL, longpoll instead. AudD still requires a callback URL to be configured for the account (`https://audd.tech/empty/` works as a no-op receiver), and the SDK preflights this for you — pass `skip_callback_check=True` to skip if you've already verified.

The poll handle exposes three iterators — `matches`, `notifications`, `errors` — populated by a background thread (or task, in async). Use it as a context manager for clean shutdown:

```python
radio_id = 1  # any integer you choose — your handle for this stream

with audd.streams.longpoll(radio_id=radio_id, timeout=30) as poll:
    for match in poll.matches:
        print(match.song.artist, "—", match.song.title)
    for err in poll.errors:
        raise err
```

`poll.matches` keeps going until the subscription stops: on `poll.close()`, or on an error — an HTTP 4xx, a request the server rejects, or a network failure or 5xx that outlasts `max_retries`. The error is then waiting on `poll.errors`, which the second loop raises. Each request waits up to `timeout` seconds (1–120, default 50) for new events, and the next request asks only for events newer than the last one seen.

To consume matches, notifications, and errors concurrently, use `AsyncAudD` and `asyncio.gather`:

```python
import asyncio
from audd import AsyncAudD

async def main():
    async with AsyncAudD() as audd:
        category = audd.streams.derive_longpoll_category(42)
        poll = await audd.streams.longpoll(category, timeout=30)
        async with poll:
            async def consume_matches():
                async for m in poll.matches:
                    print(m.song.artist, "—", m.song.title)
            async def watch_errors():
                async for err in poll.errors:
                    print("terminal:", err)
                    return
            await asyncio.gather(consume_matches(), watch_errors())

asyncio.run(main())
```

`derive_longpoll_category` is a local computation: `MD5(MD5(api_token) + radio_id)[:9]`. The category alone is sufficient to subscribe — the api_token is never sent over the wire for longpolls.

#### Tokenless consumers

For browser widgets, embedded extensions, or any context where shipping the api_token would leak it: derive the category server-side, ship only the category to the consumer, and have the consumer use `LongpollConsumer`:

```python
from audd import LongpollConsumer

# `category` was derived on your server and shared with this process.
with LongpollConsumer(category="abc123def") as consumer:
    with consumer.iterate(timeout=30) as poll:
        for match in poll.matches:
            print(match.song.artist, "—", match.song.title)
        for err in poll.errors:
            raise err
```

`AsyncLongpollConsumer` is the async equivalent.

### Past plays and airplay reports

AudD stores the plays of your streams for 13 months, so you can also read them later, without a server of your own. `streams.plays()` goes through all the plays in a time range:

```python
from datetime import datetime, timedelta, timezone

start = datetime(2026, 12, 20, tzinfo=timezone.utc)
end = start + timedelta(days=7)

for play in audd.streams.plays(42, from_time=start, to_time=end):
    print(play.timestamp, play.song.artist, "—", play.song.title)
```

A play has everything that a match from a callback has, and also a `play_id` and a `start_time`. Leave out the `radio_id` to get the plays of all your streams, or pass a list of IDs. Without times, you get the last 24 hours. `plays_page()` returns a single page with a `next_cursor`, for example for a web page with a "Next" button.

`streams.report()` counts the plays of each song:

```python
for row in audd.streams.report(start, end, group_by="song"):
    print(row.plays, row.artist, "—", row.title)
```

Without `group_by`, there's a row for each stream, song and day. The days are in UTC, or in the time zone that you set as `timezone`, for example `Europe/Berlin`. If you set one, let the report begin and end at midnight there, too: otherwise, the first and the last day aren't complete.

`report_file()` gets the report as a CSV or Excel file:

```python
from pathlib import Path

file = audd.streams.report_file(start, end, format="xlsx")
Path(file.filename).write_bytes(file.content)
```

A report can cover up to 93 days, and `plays()` any number of days. The first stored plays are from December 19, 2026, and plays are stored only while your account has a callback URL (`https://audd.tech/empty/` is enough). With `AsyncAudD`, use `async for` with `plays()`, and `await` the other methods. The [docs](https://docs.audd.io/streams#past-plays-and-airplay-reports) have all the fields.

## Custom catalog (advanced)

> **The custom-catalog endpoint is NOT how you submit audio for music recognition.**
> For recognition, use `recognize()` (or `recognize_enterprise()` for longer audio files). The custom-catalog endpoint adds songs to your *private* fingerprint database.
> Requires special access — contact api@audd.io. With this access, `recognize()` searches your songs instead of our music database.

```python
audd.custom_catalog.add(audio_id=42, source="https://my.song.mp3")

for song in audd.custom_catalog.list():
    print(song.audio_id, song.duration_ms)

audd.custom_catalog.delete(audio_id=42)
```

The formats and the limits are in the [documentation](https://docs.audd.io/upload_audio_endpoint).

`add()` is sent once and never retried automatically: check the error before sending it again (an upload to an `audio_id` that already holds a song replaces it).

When a later `recognize()` or `recognize_enterprise()` call matches one of your songs, the match carries the same `audio_id` and `is_custom_match` is `True`:

```python
result = audd.recognize("https://my.recording.mp3")
if result and result.is_custom_match:
    print(result.audio_id)  # 42
```

## License

MIT — see [LICENSE](./LICENSE).

## Support

- Documentation: <https://docs.audd.io>
- Tokens: <https://dashboard.audd.io>
- Issues: <https://github.com/AudDMusic/audd-python/issues>
- Email: api@audd.io
