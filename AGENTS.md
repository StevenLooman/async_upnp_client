# AGENTS.md

This file provides guidance to AI coding agents when working with code in this repository.

`async_upnp_client` is an asyncio UPnP client (and server) library, written initially for Home Assistant. It targets Python >= 3.11 and is published to PyPI.

## Commands

Everything runs through `tox`; each environment installs its own pinned tools from `requirements/tox-<env>/requirements.txt`. The local `.venv` has `tox`, `towncrier`, `bump2version`, `griffe` and `pre-commit`, but not the test plugins (`pytest-asyncio`, `pytest-aiohttp`) or most linters, so running `pytest` directly from it fails at collection.

```sh
tox                                   # all Python versions + all linters (what CI runs)
tox -e py312                          # tests on one interpreter
tox -e py312 -- tests/test_ssdp.py    # one file
tox -e py312 -- tests/profiles/test_dlna_dmr.py -k test_can_stop   # by name
tox -e ruff                           # ruff check + ruff format --check
tox -e pylint
tox -e mypy
tox -e codespell
tox -e deptry
tox -e griffe                         # propose the next version (scripts/next_bump.py); exits 1 without pending fragments
```

`ruff`, `pylint`, `codespell` and `mypy` check both `async_upnp_client` and `tests`. To apply formatting rather than check it, run `ruff format` / `ruff check --fix` (or let `pre-commit` do it).

Tests must be run from the repository root: fixtures are read relative to it (`tests/fixtures/...`).

## Conventions

- Line length is 119. Ruff enforces pydocstyle (`pep257` convention): every module, class and function needs a docstring, tests included.
- mypy runs with `disallow_untyped_defs` and friends on the tests as well; everything is fully typed.
- pylint is part of CI. Existing code silences it per class/function with `# pylint: disable=...` comments rather than through global configuration.
- Parse XML which came from the network with `defusedxml` (`DET`); `xml.etree.ElementTree` (`ET`) is only used for types and for building XML.
- `pytest-asyncio` runs in `auto` mode: `async def` tests need no marker.
- Development happens on the `development` branch, which is also the target for pull requests.

## Change fragments

Every pull request needs a towncrier fragment `changes/<pr-number>.<type>.rst`, where type is one of `feature`, `bugfix`, `doc`, `removal`, `misc`. CI fails the pull request without one (dependabot and pre-commit-ci are exempt). Create it with `towncrier create <pr-number>.<type>` and write a short, user-facing description in reStructuredText; see `CHANGES.rst` for the tone.

The fragment type matters beyond the changelog section: `scripts/next_bump.py` derives the next version from the pending fragment types (`removal` → major, or minor while on 0.x; `feature` → minor; anything else → patch), and raises the bump when griffe finds a breaking change of the public API compared to the latest release tag.

Do not edit `CHANGES.rst` or the version by hand. `scripts/release.py` runs towncrier, commits, and runs bump2version, which updates the version in both `setup.cfg` and `async_upnp_client/__init__.py`. Pushing the resulting tag publishes to PyPI.

## Architecture

The modules follow the chapters of the UPnP Device Architecture (UDA) specification; `README.rst` has the mapping. Changelog entries and comments cite UDA sections, so do the same when fixing protocol behaviour.

### HTTP is abstracted behind `UpnpRequester`

The core (`client.py`, `client_factory.py`, `event_handler.py`, `profiles/`) never talks to aiohttp directly. It passes `HttpRequest`/`HttpResponse` (from `const.py`) through the abstract `UpnpRequester`. The aiohttp-specific implementations (`AiohttpRequester`, `AiohttpSessionRequester`, `AiohttpNotifyServer`) live in `aiohttp.py`, which is excluded from coverage together with `cli.py`.

This is what makes the tests work without a network: `tests/conftest.py` provides `UpnpTestRequester`, which answers from `RESPONSE_MAP`, a dict of `(method, url)` to `HttpResponse` built from the XML files in `tests/fixtures/`. A test for a new device, service or action adds a fixture file and an entry to that map (or to a copy of it in the test). `UpnpRecordingTestRequester` additionally records requests and can answer named actions with an empty SOAP response. `UpnpTestNotifyServer` stands in for the notify server.

Requests to a device or control point must set `allow_redirects=False`; the `HttpRequest` default is `True`. Only the original URL is validated, so following a redirect allows SSRF (CWE-918). Enforce it after any `on_pre_*` hook, since a hook may build a new request.

### Client object model

`UpnpFactory.async_create_device(description_url)` fetches the device description and each service's SCPD and builds the tree `UpnpDevice` → `UpnpService` → `UpnpAction` / `UpnpStateVariable` (all in `client.py`). Embedded devices are supported; use `all_devices` / `all_services` to walk the whole tree.

- `non_strict=True` on the factory makes parsing tolerant of the many devices which violate the specification (bad namespaces, unknown data types, missing state tables, invalid values). The CLI uses non-strict mode unless `--strict` is given. New parsing code has to decide how it behaves in both modes; many fixtures named `*_bad_*`, `*_invalid_*` or `*_missing_*` exist to cover the non-strict path.
- The factory takes `on_pre_*`/`on_post_*` hooks which may rewrite the request or response for device specs, service specs and action calls. They are an extension point for consumers of the library; the library itself contains no device-specific workarounds, tolerance for non-conforming devices is generic and goes through `non_strict`.
- Argument and state variable values are coerced and validated with `voluptuous` schemas built from the SCPD.

### Eventing

`UpnpEventHandler` manages subscriptions (SUBSCRIBE / renew / UNSUBSCRIBE through the requester) and dispatches incoming NOTIFY requests to the matching `UpnpService`, which updates its `UpnpStateVariable`s and calls `on_event`. A `UpnpNotifyServer` owns the callback URL the device posts to; `AiohttpNotifyServer` is the real one.

### Profiles

`profiles/profile.py` defines `UpnpProfileDevice`, a typed convenience wrapper around a `UpnpDevice` for a standardised device class. A subclass declares `DEVICE_TYPES`, the required `SERVICE_IDS` and `_SERVICE_TYPES` (aliases for the service versions it accepts), and the base class handles finding the (possibly embedded) matching device, service lookup, and subscribing to all services with automatic resubscription. Implemented profiles: `dlna.py` (`DmrDevice`, `DmsDevice`), `igd.py` (`IgdDevice`), `ohmedia.py` (`OhmDevice`, OpenHome) and `printer.py`.

### SSDP

- `ssdp.py`: packet building/decoding, `SsdpProtocol` and socket set-up. Packet and header parsing is on a hot path (Home Assistant receives a lot of SSDP traffic) and is cached with `lru_cache`; headers are `CaseInsensitiveDict` (`utils.py`).
- `advertisement.py` (`SsdpAdvertisementListener`) and `search.py` (`SsdpSearchListener`, `async_search`) are the two thin primitives.
- `ssdp_listener.py` (`SsdpListener`, `SsdpDeviceTracker`, `SsdpDevice`) combines both into a long-running tracker of the devices on the network, with callbacks on changes. It also validates what it receives (for example `is_valid_location`), since SSDP input is untrusted.
- `device_updater.py` (`DeviceUpdater`) listens for advertisements and updates an existing `UpnpDevice` in place.
- `description_cache.py` (`DescriptionCache`) fetches and caches device descriptions by location, including failures.
- All SSDP code takes addresses as `AddressTupleVXType`. IPv6 multicast needs a `scope_id`; see the "IPv6 support" section of `README.rst`.

### Server

`server.py` is the device side: `UpnpServer` serves descriptions, actions and event subscriptions over aiohttp, and `SsdpSearchResponder` / `SsdpAdvertisementAnnouncer` handle discovery. `UpnpServerDevice`, `UpnpServerService` and `UpnpServerAction` subclass the client classes, and actions are declared with the `@callable_action` decorator. `contrib/dummy_router.py`, `contrib/dummy_tv.py` and `contrib/media_server.py` are runnable example devices built on it.

### Exceptions

Library-specific errors derive from `UpnpError` (`exceptions.py`); lookups and argument checks can also raise built-ins such as `KeyError` and `ValueError`. Several classes also inherit from the matching aiohttp or built-in exception (`UpnpConnectionError` is an `aiohttp.ClientConnectionError`, `UpnpConnectionTimeoutError` a `TimeoutError`, `UpnpXmlParseError` an `ET.ParseError`) so existing `except` clauses in consumers keep working. Keep that dual inheritance when touching the hierarchy.

### Public API

There is no `__all__` and no private package: griffe treats every non-underscore name in `async_upnp_client` as public API, and Home Assistant depends on much of it. Renaming or removing such a name, or changing a signature incompatibly, is a breaking change and needs a `removal` fragment.

## CLI

The package installs `upnp-client` (`async_upnp_client/cli.py`): `call-action`, `subscribe`, `search` and `advertisements`, with `--pprint` and `--debug-traffic`. It prints one JSON object per result and is the quickest way to try a change against a real device; `README.rst` has examples.
