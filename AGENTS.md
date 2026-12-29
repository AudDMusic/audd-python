# AGENTS.md

This repository is the official Python SDK for the AudD music recognition API, published on PyPI as `audd`. It wraps the API (`https://api.audd.io/`, `https://enterprise.audd.io/`): recognition, enterprise recognition of long files, streams and longpoll, custom catalog uploads.

## Layout

- `src/audd/client.py`: `AudD` (sync) and `AsyncAudD` (async), the entry points
- `src/audd/models.py`: response models and the lenient parsing helpers
- `src/audd/errors.py`: the `AudDError` exception hierarchy
- `src/audd/streams.py`, `longpoll.py`, `_callbacks.py`, `_history.py`: streams, longpoll, callback parsing, stored plays and airplay reports
- `src/audd/custom_catalog.py`, `advanced.py`: custom catalog uploads, the `advanced` namespace
- `src/audd/_http.py`, `_retry.py`, `_source.py`: transport, retry classes, source detection
- `src/audd/_version.py`: the package version (hatch reads it)
- `tests/unit/`: offline tests, HTTP mocked with `respx`
- `tests/typing/`: a program as users write it, checked by mypy and never run
- `tests/contract/`: response parsing checked against fixtures from AudDMusic/audd-openapi
- `tests/integration/`: live API tests
- `examples/`: runnable scripts

## Commands

What CI runs (`.github/workflows/ci.yml`, Python 3.10 to 3.13):

```sh
pip install -e '.[dev]'
python -m ruff check src/audd/ tests/
python -m mypy
python -m pytest tests/unit/ -v --tb=short
```

Contract tests (`.github/workflows/contract.yml`) need a checkout of https://github.com/AudDMusic/audd-openapi; without one they skip:

```sh
AUDD_OPENAPI_FIXTURES=../audd-openapi/fixtures python -m pytest tests/contract/ -v --tb=short
```

## Tests and the live API

- Tests must not call the live API. Mock HTTP with `respx`, as `tests/unit/` does.
- `tests/integration/` sends real requests to `https://api.audd.io/` whenever `AUDD_API_TOKEN` is set. Run `pytest tests/unit/`, not a bare `pytest`, in a shell that has a token.
- Never put a real API token in code, tests, fixtures or docs. Use `your-api-token`.

## Conventions a change must keep

- Parsing never raises on a missing or wrong-typed field: a convertible value is coerced, anything else becomes `None` and the rest of the result survives. Exceptions come only from `status: error` responses, undecodable JSON, transport failures and invalid caller input. `tests/unit/test_response_tolerance.py` covers this; extend it when you add a field.
- `recognize()` returns `None` when the request succeeded and no song matched. That is not an error.
- Public names use `AudD` casing (`AudD`, `AsyncAudD`, `AudDError`, `AudDEvent`), never `Audd`.
- `AsyncAudD` keeps the same namespaces and methods as `AudD`.
- Retries follow the classes in the README's Configuration section: recognition is retried only when no connection could be made or it broke during the upload, and after a 5xx, and `custom_catalog.add` is never retried automatically.
- `on_event` events never carry the API token or the request bytes.
- New fields the server returns stay reachable through `model_extra`; request fields the SDK doesn't type go through `extra_parameters`, and typed arguments win on collision.
- README.md is the full reference. Update it when the public API changes.
- Pushing a `v*` tag runs `.github/workflows/release.yml`, which publishes to PyPI. Don't tag or publish unless asked.

## Using this SDK in another project

```sh
pip install audd
```

From the README:

```python
from audd import AudD

audd = AudD("your-api-token")
result = audd.recognize("https://audd.tech/example.mp3")
if result:
    print(f"{result.artist} — {result.title}")
```

- `AudD()` with no argument reads the token from `AUDD_API_TOKEN`. Get a token at https://dashboard.audd.io.
- For long files (full songs, videos, broadcasts, DJ sets) use the enterprise endpoint. It counts one request per 12 seconds of audio, so always pass `limit` while developing:

  ```python
  matches = audd.recognize_enterprise("/path/to/broadcast.mp3", limit=1)
  ```

- Full docs: https://docs.audd.io/sdks/python (markdown: https://docs.audd.io/sdks/python.md). Guide for agents adding AudD to a project: https://docs.audd.io/AGENTS.md
