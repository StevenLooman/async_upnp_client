"""Unit tests for event handler module."""

import asyncio
from datetime import timedelta
from http import HTTPStatus
from typing import Awaitable, Callable, Generator, Mapping, Sequence
from unittest.mock import Mock, patch

import pytest

from async_upnp_client import event_handler as event_handler_module
from async_upnp_client.client import UpnpService, UpnpStateVariable
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.const import HttpRequest, HttpResponse
from async_upnp_client.event_handler import UpnpEventHandler, UpnpEventHandlerRegister
from async_upnp_client.exceptions import UpnpConnectionError, UpnpError, UpnpResponseError

from .conftest import RESPONSE_MAP, UpnpTestNotifyServer, UpnpTestRequester


@pytest.fixture
def patched_local_ip() -> Generator:
    """Patch get_local_ip to `'192.168.1.2"`."""
    with patch("async_upnp_client.event_handler.get_local_ip") as mock:
        yield mock


@pytest.mark.asyncio
async def test_subscribe() -> None:
    """Test subscribing to a UpnpService."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler

    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    sid, timeout = await event_handler.async_subscribe(service)
    assert event_handler.service_for_sid("uuid:dummy") == service
    assert sid == "uuid:dummy"
    assert timeout == timedelta(seconds=300)
    assert event_handler.callback_url == "http://192.168.1.2:8090/notify"


@pytest.mark.asyncio
async def test_subscribe_renew() -> None:
    """Test renewing an existing subscription to a UpnpService."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler

    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    sid, timeout = await event_handler.async_subscribe(service)
    assert sid == "uuid:dummy"
    assert event_handler.service_for_sid("uuid:dummy") == service
    assert timeout == timedelta(seconds=300)

    sid, timeout = await event_handler.async_resubscribe(service)
    assert event_handler.service_for_sid("uuid:dummy") == service
    assert sid == "uuid:dummy"
    assert timeout == timedelta(seconds=300)


@pytest.mark.asyncio
async def test_subscribe_and_renew_send_a_whole_number_of_seconds() -> None:
    """Test the TIMEOUT header is a whole number of seconds on both requests.

    timedelta.total_seconds() is a float, so a renewal asked for
    "Second-1800.0" where a subscribe asked for "Second-1800". A device
    parsing the header as an integer rejects the renewal, and the caller
    silently loses and replaces the subscription every time it renews.

    timedelta.seconds is not the whole of it either: it is the seconds
    component, and is zero for a timeout of a day or more.
    """
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler

    requests: list[HttpRequest] = []
    original = requester.async_http_request

    async def recording(http_request: HttpRequest) -> HttpResponse:
        requests.append(http_request)
        return await original(http_request)

    requester.async_http_request = recording  # type: ignore[method-assign]

    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    await event_handler.async_subscribe(service, timeout=timedelta(seconds=1800))
    await event_handler.async_resubscribe(service, timeout=timedelta(seconds=1800))
    await event_handler.async_subscribe(service, timeout=timedelta(days=2))
    await event_handler.async_resubscribe(service, timeout=timedelta(days=2))

    timeouts = [request.headers["TIMEOUT"] for request in requests if request.method == "SUBSCRIBE"]
    assert timeouts == ["Second-1800", "Second-1800", "Second-172800", "Second-172800"]


@pytest.mark.asyncio
async def test_unsubscribe() -> None:
    """Test unsubscribing from a UpnpService."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler

    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    sid, timeout = await event_handler.async_subscribe(service)
    assert event_handler.service_for_sid("uuid:dummy") == service
    assert sid == "uuid:dummy"
    assert timeout == timedelta(seconds=300)

    old_sid = await event_handler.async_unsubscribe(service)
    assert event_handler.service_for_sid("uuid:dummy") is None
    assert old_sid == "uuid:dummy"


@pytest.mark.asyncio
async def test_on_notify_upnp_event() -> None:
    """Test handling of a UPnP event."""
    changed_vars: Sequence[UpnpStateVariable] = []

    def on_event(_self: UpnpService, changed_state_variables: Sequence[UpnpStateVariable]) -> None:
        nonlocal changed_vars
        changed_vars = changed_state_variables

    requester = UpnpTestRequester(RESPONSE_MAP)
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    service.on_event = on_event
    await event_handler.async_subscribe(service)

    headers = {
        "NT": "upnp:event",
        "NTS": "upnp:propchange",
        "SID": "uuid:dummy",
    }
    body = """
<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">
    <e:property>
        <Volume>60</Volume>
    </e:property>
</e:propertyset>
"""

    http_request = HttpRequest("NOTIFY", "http://dlna_dmr:1234/upnp/event/RenderingControl1", headers, body)
    result = await event_handler.handle_notify(http_request)
    assert result == 200

    assert len(changed_vars) == 1

    state_var = service.state_variable("Volume")
    assert state_var.value == 60


NOTIFY_HEADERS = {"NT": "upnp:event", "NTS": "upnp:propchange", "SID": "uuid:dummy"}
VOLUME_60_EVENT = (
    '<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
    "<e:property><Volume>60</Volume></e:property>"
    "</e:propertyset>"
)


@pytest.mark.parametrize("value", ["", "x", "9:00", "banana"])
async def test_on_notify_invalid_date_time(value: str) -> None:
    """An invalid date/time does not lose the other values of the event."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    event_handler = UpnpTestNotifyServer(requester=requester, source=("192.168.1.2", 8090)).event_handler
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    service.on_event = Mock()
    await event_handler.async_subscribe(service)

    body = (
        '<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        f"<e:property><SV1>{value}</SV1></e:property><e:property><Volume>60</Volume></e:property>"
        "</e:propertyset>"
    )
    request = HttpRequest("NOTIFY", "http://192.168.1.2:8090/notify", NOTIFY_HEADERS, body)
    assert await event_handler.handle_notify(request) == HTTPStatus.OK

    assert service.state_variable("SV1").value_unchecked is UpnpStateVariable.UPNP_VALUE_ERROR
    assert service.state_variable("Volume").value == 60
    service.on_event.assert_called_once()


class EarlyNotifyRequester(UpnpTestRequester):
    """Test requester which lets the device send NOTIFYs before it answers a SUBSCRIBE."""

    # pylint: disable=too-few-public-methods

    def __init__(self, response_map: Mapping[tuple[str, str], HttpResponse]) -> None:
        """Initialize."""
        super().__init__(response_map)
        self.on_subscribe: Callable[[], Awaitable[None]] | None = None

    async def async_http_request(self, http_request: HttpRequest) -> HttpResponse:
        """Call on_subscribe before answering a SUBSCRIBE."""
        if http_request.method == "SUBSCRIBE" and self.on_subscribe:
            await self.on_subscribe()
        return await super().async_http_request(http_request)


async def _rendering_control(
    requester: UpnpTestRequester,
) -> tuple[UpnpEventHandler, UpnpService]:
    """Create an event handler and the RenderingControl service, which gets SID uuid:dummy."""
    event_handler = UpnpTestNotifyServer(requester=requester, source=("192.168.1.2", 8090)).event_handler
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    return event_handler, service


def _notify(sid: str, body: str = VOLUME_60_EVENT) -> HttpRequest:
    """Create a NOTIFY request for sid."""
    return HttpRequest("NOTIFY", "http://192.168.1.2:8090/notify", {**NOTIFY_HEADERS, "SID": sid}, body)


async def test_on_notify_unknown_sid_refused() -> None:
    """A NOTIFY for an unknown SID is refused and not stored, when no SUBSCRIBE is pending."""
    # pylint: disable=protected-access
    requester = UpnpTestRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    assert await event_handler.handle_notify(_notify("uuid:dummy")) == HTTPStatus.PRECONDITION_FAILED
    await event_handler.async_subscribe(service)
    assert await event_handler.handle_notify(_notify("uuid:other")) == HTTPStatus.PRECONDITION_FAILED
    assert not event_handler._backlog
    assert service.state_variable("Volume").value is None


async def test_on_notify_before_subscribe_response() -> None:
    """The initial event, sent before the response to the SUBSCRIBE, is replayed once subscribed."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    async def send_initial_event() -> None:
        assert await event_handler.handle_notify(_notify("uuid:dummy")) == HTTPStatus.OK

    requester.on_subscribe = send_initial_event
    sid, _ = await event_handler.async_subscribe(service)

    assert sid == "uuid:dummy"
    assert service.state_variable("Volume").value == 60
    assert not event_handler._backlog


async def test_on_notify_empty_sid_refused() -> None:
    """A NOTIFY with an empty SID is refused, also while a SUBSCRIBE is pending."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    async def send_empty_sid() -> None:
        assert await event_handler.handle_notify(_notify("")) == HTTPStatus.PRECONDITION_FAILED
        assert not event_handler._backlog

    requester.on_subscribe = send_empty_sid
    await event_handler.async_subscribe(service)


async def test_on_notify_new_sid_before_renewal_response() -> None:
    """An event for the new SID a device gives on a renewal is replayed, if sent before the response."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    await event_handler.async_subscribe(service)
    requester.response_map[("SUBSCRIBE", service.event_sub_url)] = HttpResponse(200, {"sid": "uuid:new"}, "")

    async def send_event() -> None:
        assert await event_handler.handle_notify(_notify("uuid:new")) == HTTPStatus.OK

    requester.on_subscribe = send_event
    sid, _ = await event_handler.async_resubscribe(service)

    assert sid == "uuid:new"
    assert service.state_variable("Volume").value == 60
    assert not event_handler._backlog


async def test_backlog_kept_for_concurrent_subscribe() -> None:
    """The backlog is kept until the last of several concurrent SUBSCRIBEs is done."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    other_service = service.device.service("urn:schemas-upnp-org:service:ConnectionManager:1")
    pending = asyncio.Event()
    release = asyncio.Event()

    async def hold() -> None:
        pending.set()
        await release.wait()

    requester.on_subscribe = hold
    task = asyncio.create_task(event_handler.async_subscribe(service))
    await pending.wait()
    assert await event_handler.handle_notify(_notify("uuid:dummy")) == HTTPStatus.OK

    requester.on_subscribe = None
    await event_handler.async_subscribe(other_service)
    assert "uuid:dummy" in event_handler._backlog

    release.set()
    await task
    assert service.state_variable("Volume").value == 60
    assert not event_handler._backlog


async def test_backlog_cleared_on_unsubscribe_all() -> None:
    """The backlog is cleared by async_unsubscribe_all(), also while a SUBSCRIBE is pending."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    async def unsubscribe_all() -> None:
        await event_handler.handle_notify(_notify("uuid:other"))
        assert event_handler._backlog
        await event_handler.async_unsubscribe_all()
        assert not event_handler._backlog

    requester.on_subscribe = unsubscribe_all
    await event_handler.async_subscribe(service)


async def test_backlog_keeps_only_body() -> None:
    """Only the body of an early event is kept, not its headers, and on_pre_notify is called once."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    event_handler.on_pre_notify = Mock(side_effect=lambda request: request)

    async def send_initial_event() -> None:
        await event_handler.handle_notify(_notify("uuid:dummy"))
        assert event_handler._backlog == {"uuid:dummy": VOLUME_60_EVENT}

    requester.on_subscribe = send_initial_event
    await event_handler.async_subscribe(service)
    assert service.state_variable("Volume").value == 60
    event_handler.on_pre_notify.assert_called_once()


@pytest.mark.parametrize("error", [RuntimeError("callback"), UpnpError("callback"), UpnpConnectionError("callback")])
@pytest.mark.parametrize("renew", [False, True])
async def test_error_in_replay_does_not_fail_subscribe(
    error: Exception, renew: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """An error in on_event for an early event is logged, and does not fail the subscribe or renewal."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    if renew:
        await event_handler.async_subscribe(service)
    service.on_event = Mock(side_effect=error)
    requester.response_map[("SUBSCRIBE", service.event_sub_url)] = HttpResponse(200, {"sid": "uuid:new"}, "")

    async def send_event() -> None:
        assert await event_handler.handle_notify(_notify("uuid:new")) == HTTPStatus.OK

    requester.on_subscribe = send_event
    sid, _ = await (event_handler.async_resubscribe(service) if renew else event_handler.async_subscribe(service))

    assert sid == "uuid:new"
    assert list(event_handler._subscriptions) == ["uuid:new"]
    service.on_event.assert_called_once()
    assert "Error handling backlogged NOTIFY for SID: uuid:new" in caplog.text


async def test_backlog_same_sid_is_newest() -> None:
    """A second early event of a SID replaces the first one, and is the last to be dropped."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    async def send_events() -> None:
        for sid in ("uuid:dummy", "uuid:other", "uuid:dummy"):
            await event_handler.handle_notify(_notify(sid))
        assert list(event_handler._backlog) == ["uuid:other", "uuid:dummy"]

    requester.on_subscribe = send_events
    await event_handler.async_subscribe(service)


async def test_backlog_limited_entries() -> None:
    """A flood of NOTIFYs with distinct SIDs keeps at most BACKLOG_MAX_ENTRIES, dropping the oldest."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    max_entries = event_handler_module.BACKLOG_MAX_ENTRIES

    async def flood() -> None:
        for i in range(max_entries * 3):
            assert await event_handler.handle_notify(_notify(f"uuid:attacker-{i}")) == HTTPStatus.OK
        assert len(event_handler._backlog) == max_entries
        assert "uuid:attacker-0" not in event_handler._backlog
        # The real initial event arrives last and is kept.
        await event_handler.handle_notify(_notify("uuid:dummy"))
        assert len(event_handler._backlog) == max_entries

    requester.on_subscribe = flood
    await event_handler.async_subscribe(service)

    assert service.state_variable("Volume").value == 60
    assert not event_handler._backlog


async def test_backlog_limited_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backlog keeps at most BACKLOG_MAX_SIZE of bodies, and does not store a larger body."""
    # pylint: disable=protected-access
    monkeypatch.setattr(event_handler_module, "BACKLOG_MAX_SIZE", 1000)
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)

    async def send_large() -> None:
        assert await event_handler.handle_notify(_notify("uuid:big", "x" * 1001)) == HTTPStatus.OK
        assert not event_handler._backlog
        for i in range(3):
            await event_handler.handle_notify(_notify(f"uuid:half-{i}", "x" * 400))
        assert list(event_handler._backlog) == ["uuid:half-1", "uuid:half-2"]

    requester.on_subscribe = send_large
    await event_handler.async_subscribe(service)
    assert not event_handler._backlog


async def test_backlog_cleared_on_failed_subscribe() -> None:
    """The backlog is cleared when the pending SUBSCRIBE fails."""
    # pylint: disable=protected-access
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    requester.response_map[("SUBSCRIBE", "http://dlna_dmr:1234/upnp/event/RenderingControl1")] = HttpResponse(
        500, {}, ""
    )
    event_handler, service = await _rendering_control(requester)

    async def send_initial_event() -> None:
        assert await event_handler.handle_notify(_notify("uuid:dummy")) == HTTPStatus.OK
        assert event_handler._backlog

    requester.on_subscribe = send_initial_event
    with pytest.raises(UpnpResponseError):
        await event_handler.async_subscribe(service)
    assert not event_handler._backlog


@pytest.mark.parametrize("body", ["", "not xml", '<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'])
@pytest.mark.parametrize("backlog", [False, True])
async def test_on_notify_invalid_xml(body: str, backlog: bool) -> None:
    """An event which cannot be parsed is a bad request, and does not fail the subscription if it came early."""
    requester = EarlyNotifyRequester(RESPONSE_MAP)
    event_handler, service = await _rendering_control(requester)
    service.on_event = Mock()
    request = _notify("uuid:dummy", body)

    async def send_early() -> None:
        assert await event_handler.handle_notify(request) == HTTPStatus.OK

    if backlog:
        requester.on_subscribe = send_early
    sid, _ = await event_handler.async_subscribe(service)
    assert sid == "uuid:dummy"
    if not backlog:
        assert await event_handler.handle_notify(request) == HTTPStatus.BAD_REQUEST
    service.on_event.assert_not_called()


@pytest.mark.asyncio
async def test_register_device(patched_local_ip: Mock) -> None:
    """Test registering a device with a UpnpEventHandlerRegister."""
    # pylint: disable=redefined-outer-name
    requester = UpnpTestRequester(RESPONSE_MAP)
    register = UpnpEventHandlerRegister(requester, UpnpTestNotifyServer)
    patched_local_ip.return_value = "192.168.1.2"

    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")

    event_handler = await register.async_add_device(device)
    assert event_handler is not None
    assert event_handler.callback_url == "http://192.168.1.2:0/notify"
    assert register.has_event_handler_for_device(device)


@pytest.mark.asyncio
async def test_register_device_different_source_address(patched_local_ip: Mock) -> None:
    """Test registering two devices with different source IPs with a UpnpEventHandlerRegister."""
    # pylint: disable=redefined-outer-name
    requester = UpnpTestRequester(RESPONSE_MAP)
    register = UpnpEventHandlerRegister(requester, UpnpTestNotifyServer)
    factory = UpnpFactory(requester)

    patched_local_ip.return_value = "192.168.1.2"
    device_1 = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    event_handler_1 = await register.async_add_device(device_1)
    assert event_handler_1 is not None
    assert event_handler_1.callback_url == "http://192.168.1.2:0/notify"

    patched_local_ip.return_value = "192.168.2.2"
    device_2 = await factory.async_create_device("http://igd:1234/device.xml")
    event_handler_2 = await register.async_add_device(device_2)
    assert event_handler_2 is not None
    assert event_handler_2.callback_url == "http://192.168.2.2:0/notify"


@pytest.mark.asyncio
async def test_remove_device(patched_local_ip: Mock) -> None:
    """Test removing a device from a UpnpEventHandlerRegister."""
    # pylint: disable=redefined-outer-name
    requester = UpnpTestRequester(RESPONSE_MAP)
    register = UpnpEventHandlerRegister(requester, UpnpTestNotifyServer)
    factory = UpnpFactory(requester)

    patched_local_ip.return_value = "192.168.1.2"
    device_1 = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    device_2 = await factory.async_create_device("http://igd:1234/device.xml")

    event_handler_1 = await register.async_add_device(device_1)
    event_handler_2 = await register.async_add_device(device_2)
    assert event_handler_1 is event_handler_2

    removed_event_handler_1 = await register.async_remove_device(device_1)
    assert removed_event_handler_1 is None  # UpnpEventHandler is still being used
    removed_event_handler_2 = await register.async_remove_device(device_2)
    assert removed_event_handler_2 is event_handler_1
