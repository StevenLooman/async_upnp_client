"""Test server functionality."""

import asyncio
import socket
import xml.etree.ElementTree as ET
from contextlib import suppress
from typing import (
    Any,
    AsyncGenerator,
    Awaitable,
    Callable,
    NamedTuple,
    cast,
)
from unittest.mock import Mock, patch

import aiohttp
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient
from aiohttp.web import Application, Request
from pytest_aiohttp.plugin import AiohttpClient

import async_upnp_client.server
from async_upnp_client.client import UpnpStateVariable
from async_upnp_client.const import DeviceInfo, ServiceInfo
from async_upnp_client.server import (
    UpnpServer,
    UpnpServerDevice,
    UpnpServerService,
    _get_delivery_url,
    callable_action,
    create_event_var,
    create_state_var,
)
from async_upnp_client.utils import CaseInsensitiveDict

from .conftest import read_file


class ServerServiceTest(UpnpServerService):
    """Test Service."""

    SERVICE_DEFINITION = ServiceInfo(
        service_id="urn:upnp-org:serviceId:TestServerService",
        service_type="urn:schemas-upnp-org:service:TestServerService:1",
        control_url="/upnp/control/TestServerService",
        event_sub_url="/upnp/event/TestServerService",
        scpd_url="/ContentDirectory.xml",
        xml=ET.Element("server_service"),
    )

    STATE_VARIABLE_DEFINITIONS = {
        "TestVariable_str": create_state_var("string"),
        "EventableTextVariable_ui4": create_event_var("ui4", default="0"),
        "A_ARG_TYPE_In_Var1_str": create_state_var("string"),
        "A_ARG_TYPE_In_Var2_ui4": create_state_var("ui4"),
    }

    @callable_action(
        name="SetValues",
        in_args={
            "In_Var1_str": "A_ARG_TYPE_In_Var1_str",
        },
        out_args={
            "TestVariable_str": "TestVariable_str",
            "EventableTextVariable_ui4": "EventableTextVariable_ui4",
        },
    )
    async def set_values(
        self,
        In_Var1_str: str,  # pylint: disable=invalid-name
    ) -> dict[str, UpnpStateVariable]:
        """Handle action."""
        self.state_variable("TestVariable_str").value = In_Var1_str
        return {
            "TestVariable_str": self.state_variable("TestVariable_str"),
            "EventableTextVariable_ui4": self.state_variable("EventableTextVariable_ui4"),
        }

    def set_eventable(self, value: int) -> None:
        """Eventable state-variable assignment."""
        event_var = self.state_variable("EventableTextVariable_ui4")
        event_var.value = value


class ServerDeviceTest(UpnpServerDevice):
    """Test device."""

    DEVICE_DEFINITION = DeviceInfo(
        device_type="urn:schemas-upnp-org:device:TestServerDevice:1",
        friendly_name="Test Server",
        manufacturer="Test",
        manufacturer_url=None,
        model_name="TestServer",
        model_url=None,
        udn="uuid:adca2e25-cbe4-427a-a5c3-9b5931e7b79b",
        upc=None,
        model_description="Test Server",
        model_number="v0.0.1",
        serial_number="0000001",
        presentation_url=None,
        url="/device.xml",
        icons=[],
        xml=ET.Element("server_device"),
    )
    EMBEDDED_DEVICES = []
    SERVICES = [ServerServiceTest]


class AppRunnerMock:
    """Mock AppRunner."""

    # pylint: disable=too-few-public-methods

    def __init__(self, app: Any, *_args: Any, **_kwargs: Any) -> None:
        """Initialize."""
        self.app = app

    async def setup(self) -> None:
        """Configure AppRunner."""


class MockSocket:
    """Mock socket without 'bind'."""

    def __init__(self, sock: socket.socket) -> None:
        """Initialize."""
        self.sock = sock

    def bind(self, addr: Any) -> None:
        """Ignore bind."""

    def __getattr__(self, name: str) -> Any:
        """Passthrough."""
        return getattr(self.sock, name)


class Callback:
    """HTTP server to process callbacks."""

    def __init__(self) -> None:
        """Initialize."""
        self.callback: Callable[[aiohttp.web.Request], Awaitable[aiohttp.web.Response]] | None = None
        self.session: TestClient[Request, Application] | None = None
        self.app = aiohttp.web.Application()
        self.requests: list[tuple[str, str]] = []
        self.app.router.add_route("*", "/{tail:.*}", self.handler)

    async def start(self, aiohttp_client: AiohttpClient) -> None:
        """Generate session."""
        self.session = await aiohttp_client(self.app)

    def set_callback(self, callback: Callable[[aiohttp.web.Request], Awaitable[aiohttp.web.Response]]) -> None:
        """Assign callback."""
        self.callback = callback

    def url(self, path: str) -> str:
        """Get the absolute URL of path on the callback server."""
        assert self.session
        return str(self.session.make_url(path))

    async def handler(self, request: aiohttp.web.Request) -> aiohttp.web.Response:
        """Handle callback."""
        self.requests.append((request.method, request.path))
        if self.callback:
            return await self.callback(request)  # pylint: disable=not-callable
        return aiohttp.web.Response(status=200)


class UpnpServerTuple(NamedTuple):
    """Upnp server tuple."""

    http_client: TestClient
    ssdp_sockets: list[socket.socket]
    callback: Callback
    server: UpnpServer


@pytest_asyncio.fixture
async def upnp_server(monkeypatch: Any, aiohttp_client: AiohttpClient) -> AsyncGenerator[UpnpServerTuple, None]:
    """Fixture to initialize device."""
    # pylint: disable=too-few-public-methods

    ssdp_sockets: list[socket.socket] = []
    http_client = None

    def get_ssdp_socket_mock(*_args: Any, **_kwargs: Any) -> tuple[MockSocket, None, None]:
        sock1, sock2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        ssdp_sockets.append(sock2)
        return MockSocket(sock1), None, None

    class TCPSiteMock:
        """Mock TCP connection."""

        def __init__(self, runner: aiohttp.web.AppRunner, *_args: Any, **_kwargs: Any) -> None:
            self.app = runner.app
            self.name = "TCPSiteMock"

        async def start(self) -> Any:
            """Create HTTP server."""
            nonlocal http_client
            http_client = await aiohttp_client(self.app)
            return http_client

    callback = Callback()
    monkeypatch.setattr(async_upnp_client.server, "AppRunner", AppRunnerMock)
    monkeypatch.setattr(async_upnp_client.server, "TCPSite", TCPSiteMock)
    monkeypatch.setattr(async_upnp_client.server, "get_ssdp_socket", get_ssdp_socket_mock)
    server = UpnpServer(ServerDeviceTest, ("127.0.0.1", 0), http_port=80, boot_id=1, config_id=1)
    await server.async_start()

    assert http_client
    assert aiohttp_client
    await callback.start(aiohttp_client)
    yield UpnpServerTuple(http_client, ssdp_sockets, callback, server)
    # await server.async_stop()
    for sock in ssdp_sockets:
        sock.close()


def _test_service(upnp_server: UpnpServerTuple) -> ServerServiceTest:
    """Get the service of the test device."""
    # pylint: disable=redefined-outer-name
    server_device = upnp_server.server._device  # pylint: disable=protected-access
    assert server_device
    return cast(
        ServerServiceTest,
        server_device.service("urn:schemas-upnp-org:service:TestServerService:1"),
    )


async def _wait_for_subscriber(upnp_server: UpnpServerTuple, sid: str) -> None:
    """Wait until the subscriber is stored, which is after its initial event was sent."""
    # pylint: disable=redefined-outer-name
    service = _test_service(upnp_server)
    async with asyncio.timeout(2):
        while not service.get_subscriber(sid):
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_init(upnp_server: UpnpServerTuple) -> None:
    """Test device query."""
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    response = await http_client.get("/device.xml")
    assert response.status == 200
    data = await response.text()
    assert data == read_file("server/device.xml").strip()


@pytest.mark.asyncio
async def test_action(upnp_server: UpnpServerTuple) -> None:
    """Test action execution."""
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    response = await http_client.post(
        "/upnp/control/TestServerService",
        data=read_file("server/action_request.xml"),
        headers={
            "content-type": 'text/xml; charset="utf-8"',
            "user-agent": "Linux/1.0 UPnP/1.1 test/1.0",
            "soapaction": "urn:schemas-upnp-org:service:TestServerService:1#SetValues",
        },
    )
    assert response.status == 200
    data = await response.text()
    assert data == read_file("server/action_response.xml").strip()


@pytest.mark.asyncio
async def test_subscribe(upnp_server: UpnpServerTuple) -> None:
    """Test subscription to server event."""
    # pylint: disable=redefined-outer-name
    event = asyncio.Event()
    expect = 0

    async def on_callback(request: aiohttp.web.Request) -> aiohttp.web.Response:
        nonlocal expect
        data = await request.read()
        assert data == read_file(f"server/subscribe_response_{expect}.xml").strip().encode()
        expect += 1
        event.set()
        return aiohttp.web.Response(status=200)

    http_client = upnp_server.http_client
    callback = upnp_server.callback
    server = upnp_server.server
    server_device = server._device  # pylint: disable=protected-access
    assert server_device
    service = cast(
        ServerServiceTest,
        server_device.service("urn:schemas-upnp-org:service:TestServerService:1"),
    )
    callback.set_callback(on_callback)
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"CALLBACK": f"<{callback.url('/foo/bar')}>", "NT": "upnp:event", "TIMEOUT": "Second-30"},
    )
    assert response.status == 200
    data = await response.text()
    assert not data
    sid = response.headers.get("SID")
    assert sid
    with suppress(TimeoutError):
        await asyncio.wait_for(event.wait(), 2)
    assert event.is_set()

    event.clear()
    while not service.get_subscriber(sid):
        await asyncio.sleep(0)
    service.set_eventable(1)
    with suppress(TimeoutError):
        await asyncio.wait_for(event.wait(), 2)
    assert event.is_set()


@pytest.mark.asyncio
async def test_subscribe_renewal_unknown_sid_is_412(upnp_server: UpnpServerTuple) -> None:
    """A renewal with a SID the server does not know is 412, not 404.

    UDA 1.1 section 4.1.2: "412 Precondition Failed: SID does not correspond
    to a known, un-expired subscription". 412 is what tells a control point
    to subscribe afresh; a control point that renews against a restarted
    server and gets 404 does not.
    """
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    callback = upnp_server.callback

    # Positive control: a renewal of a live subscription is 200.
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"CALLBACK": f"<{callback.url('/foo/bar')}>", "NT": "upnp:event", "TIMEOUT": "Second-30"},
    )
    assert response.status == 200
    sid = response.headers.get("SID")
    assert sid
    await _wait_for_subscriber(upnp_server, sid)
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"SID": sid, "TIMEOUT": "Second-30"},
    )
    assert response.status == 200

    # The case under test: a SID from a previous incarnation of the server.
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"SID": "uuid:00000000-0000-0000-0000-000000000000", "TIMEOUT": "Second-30"},
    )
    assert response.status == 412

    # And a new subscription with no CALLBACK: also 412 per the same table.
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"NT": "upnp:event", "TIMEOUT": "Second-30"},
    )
    assert response.status == 412


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "callback_header",
    [
        "<http://127.0.0.2:{port}/foo/bar>",  # Another host than the subscriber.
        "<http://localhost:{port}/foo/bar>",  # A DNS name, even one for the subscriber.
        "<http://127.0.0.1%.localhost:{port}/foo/bar>",  # A DNS name starting with the subscriber's address.
        "<https://127.0.0.1:{port}/foo/bar>",  # Not http.
        "</foo/bar>",  # Not absolute.
        "http://127.0.0.1:{port}/foo/bar",  # Not enclosed in angle brackets.
        "<>",
        "<http://127.0.0.1:99999/foo/bar>",  # Invalid port.
    ],
)
async def test_subscribe_refuses_callback(upnp_server: UpnpServerTuple, callback_header: str) -> None:
    """A new subscription is refused unless its delivery URL is an http URL to the subscriber's IP address.

    UDA 2.0: a delivery URL not on the same network segment as the event subscription URL shall not be
    accepted (CallStranger, CVE-2020-12695). UDA 1.1 section 4.1.2: an invalid CALLBACK is 412.
    """
    # pylint: disable=redefined-outer-name, protected-access
    http_client = upnp_server.http_client
    callback = upnp_server.callback
    assert callback.session
    callback_header = callback_header.format(port=callback.session.port)

    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"CALLBACK": callback_header, "NT": "upnp:event", "TIMEOUT": "Second-30"},
    )
    assert response.status == 412
    assert not response.headers.get("SID")

    await asyncio.sleep(0.1)
    assert not callback.requests
    assert not _test_service(upnp_server)._subscribers


@pytest.mark.parametrize("timeout", ["Second-x", "Second-1000000000000", "Second-" + "9" * 30])
async def test_subscribe_invalid_timeout(upnp_server: UpnpServerTuple, timeout: str) -> None:
    """A TIMEOUT which is not a number or is too large is a bad request, and does not affect the subscription."""
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    callback = f"<{upnp_server.callback.url('/foo/bar')}>"
    path = "/upnp/event/TestServerService"

    response = await http_client.request("SUBSCRIBE", path, headers={"CALLBACK": callback, "TIMEOUT": timeout})
    assert response.status == 400
    assert not upnp_server.callback.requests

    response = await http_client.request("SUBSCRIBE", path, headers={"CALLBACK": callback, "TIMEOUT": "Second-30"})
    sid = response.headers["SID"]
    await _wait_for_subscriber(upnp_server, sid)
    response = await http_client.request("SUBSCRIBE", path, headers={"SID": sid, "TIMEOUT": timeout})
    assert response.status == 400
    subscriber = _test_service(upnp_server).get_subscriber(sid)
    assert subscriber
    assert subscriber.timeout == 30


@pytest.mark.asyncio
async def test_subscribe_uses_first_acceptable_delivery_url(upnp_server: UpnpServerTuple) -> None:
    """Of several delivery URLs in CALLBACK (UDA 1.1 section 4.1.2), the first acceptable one is used."""
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    callback = upnp_server.callback
    assert callback.session
    port = callback.session.port

    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={
            "CALLBACK": f"<http://127.0.0.2:{port}/zeroth><{callback.url('/first')}><{callback.url('/second')}>",
            "NT": "upnp:event",
            "TIMEOUT": "Second-30",
        },
    )
    assert response.status == 200
    sid = response.headers.get("SID")
    assert sid
    await _wait_for_subscriber(upnp_server, sid)

    assert callback.requests == [("NOTIFY", "/first")]
    subscriber = _test_service(upnp_server).get_subscriber(sid)
    assert subscriber
    assert subscriber.url == callback.url("/first")


@pytest.mark.asyncio
async def test_subscribe_does_not_follow_redirect(upnp_server: UpnpServerTuple) -> None:
    """An event NOTIFY does not follow a redirect, which could send it to another host."""
    # pylint: disable=redefined-outer-name
    http_client = upnp_server.http_client
    callback = upnp_server.callback

    async def on_callback(request: aiohttp.web.Request) -> aiohttp.web.Response:
        if request.path == "/redirected":
            return aiohttp.web.Response(status=200)
        return aiohttp.web.Response(status=303, headers={"Location": callback.url("/redirected")})

    callback.set_callback(on_callback)
    response = await http_client.request(
        "SUBSCRIBE",
        "/upnp/event/TestServerService",
        headers={"CALLBACK": f"<{callback.url('/foo/bar')}>", "NT": "upnp:event", "TIMEOUT": "Second-30"},
    )
    assert response.status == 200
    sid = response.headers.get("SID")
    assert sid
    await _wait_for_subscriber(upnp_server, sid)

    assert callback.requests == [("NOTIFY", "/foo/bar")]


@pytest.mark.parametrize(
    ("callback", "peername", "expected"),
    [
        ("<http://192.168.1.2:8000/cb>", ("192.168.1.2", 1234), "http://192.168.1.2:8000/cb"),
        ("  <http://192.168.1.2/cb> ", ("192.168.1.2", 1234), "http://192.168.1.2/cb"),
        ("<HTTP://192.168.1.2>", ("192.168.1.2", 1234), "http://192.168.1.2/"),
        ("<http://192.168.1.2/cb?a=1#frag>", ("192.168.1.2", 1234), "http://192.168.1.2/cb?a=1"),
        # IPv4-mapped IPv6, for the peer on a dual-stack socket or in the URL.
        ("<http://192.168.1.2/cb>", ("::ffff:192.168.1.2", 1234, 0, 0), "http://192.168.1.2/cb"),
        ("<http://[::ffff:192.168.1.2]/cb>", ("192.168.1.2", 1234), "http://192.168.1.2/cb"),
        ("<http://[2001:DB8::0:2]:8000/cb>", ("2001:db8::2", 1234, 0, 0), "http://[2001:db8::2]:8000/cb"),
        # IPv6 link-local: the scope of the connection is used, a zone in the URL is ignored.
        ("<http://[fe80::1]/cb>", ("fe80::1", 1234, 0, 3), "http://[fe80::1%3]/cb"),
        ("<http://[fe80::1%25eth0]/cb>", ("fe80::1", 1234, 0, 3), "http://[fe80::1%3]/cb"),
        ("<http://[fe80::1%2]/cb>", ("fe80::1", 1234, 0, 3), "http://[fe80::1%3]/cb"),
        ("<http://[fe80::1]/cb>", ("fe80::1", 1234, 0, 0), None),  # No scope, cannot be delivered.
        ("<http://[fe80::2]/cb>", ("fe80::1", 1234, 0, 3), None),
        # The first acceptable delivery URL is used.
        (
            "<http://192.168.1.3/a><http://192.168.1.2/b><http://192.168.1.2/c>",
            ("192.168.1.2", 1234),
            "http://192.168.1.2/b",
        ),
        # Other hosts than the subscriber.
        ("<http://192.168.1.3/cb>", ("192.168.1.2", 1234), None),
        ("<http://127.0.0.1/cb>", ("192.168.1.2", 1234), None),
        ("<http://169.254.169.254/latest/meta-data>", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2:80@127.0.0.1/cb>", ("192.168.1.2", 1234), None),
        # DNS names, including ones starting with the subscriber's address.
        ("<http://192.168.1.2.nip.io/cb>", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2%.evil.example/cb>", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2%2eevil.example/cb>", ("192.168.1.2", 1234), None),
        ("<http://[::ffff:192.168.1.2%.evil.example]/cb>", ("192.168.1.2", 1234), None),
        ("<http://0x7f.1/cb>", ("127.0.0.1", 1234), None),  # Not an IP literal Python accepts.
        # Not an acceptable URL or CALLBACK header.
        ("<http://user@192.168.1.2/cb>", ("192.168.1.2", 1234), None),
        ("<https://192.168.1.2/cb>", ("192.168.1.2", 1234), None),
        ("<file:///etc/passwd>", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2:99999/cb>", ("192.168.1.2", 1234), None),
        ("http://192.168.1.2/cb", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2/cb> junk", ("192.168.1.2", 1234), None),
        ("<http://192.168.1.2/cb>", None, None),  # No peer, e.g. a closed transport.
    ],
)
def test_get_delivery_url(callback: str, peername: Any, expected: str | None) -> None:
    """Test which delivery URLs are accepted from which peer, and how they are rebuilt."""
    assert _get_delivery_url(callback, peername) == expected


def test_send_search_response_ok(upnp_server: UpnpServerTuple) -> None:
    """Test sending search response without any failure."""
    # pylint: disable=redefined-outer-name, protected-access
    server = upnp_server.server
    search_responser = server._search_responder
    assert search_responser
    assert search_responser._response_transport
    response_transport = cast(Mock, search_responser._response_transport)
    assert response_transport
    response_transport.sendto = Mock(side_effect=None)

    headers = CaseInsensitiveDict(
        {
            "HOST": "192.168.1.100",
            "man": '"ssdp:discover"',
            "st": "upnp:rootdevice",
            "_remote_addr": ("192.168.1.101", 31234),
        }
    )
    search_responser._on_data("M-SEARCH * HTTP/1.1", headers)

    response_transport.sendto.assert_called()


def test_send_search_response_oserror(upnp_server: UpnpServerTuple) -> None:
    """Test sending search response and failing, but the error is handled."""
    # pylint: disable=redefined-outer-name, protected-access
    server = upnp_server.server
    search_responser = server._search_responder
    assert search_responser
    assert search_responser._response_transport
    response_transport = cast(Mock, search_responser._response_transport)
    assert response_transport
    response_transport.sendto = Mock(side_effect=None)

    headers = CaseInsensitiveDict(
        {
            "HOST": "192.168.1.100",
            "man": '"ssdp:discover"',
            "st": "upnp:rootdevice",
            "_remote_addr": ("192.168.1.101", 31234),
        }
    )
    search_responser._on_data("M-SEARCH * HTTP/1.1", headers)

    response_transport.sendto.assert_called()


@pytest.mark.parametrize(
    "search_target",
    [
        "urn:schemas-upnp-org:device:TestServerDevice:1",
        "urn:schemas-upnp-org:device:testserverdevice:1",
        "urn:schemas-upnp-org:service:TestServerService:1",
        "urn:schemas-upnp-org:service:testserverservice:1",
    ],
)
def test_send_search_response_st_as_requested(upnp_server: UpnpServerTuple, search_target: str) -> None:
    """Test that the ST of a search response is the request's ST, spelled as the request spelled it."""
    # pylint: disable=redefined-outer-name, protected-access
    server = upnp_server.server
    search_responder = server._search_responder
    assert search_responder
    assert search_responder._response_transport
    response_transport = cast(Mock, search_responder._response_transport)
    sent: list[bytes] = []
    response_transport.sendto = Mock(side_effect=lambda data, _addr: sent.append(data))

    headers = CaseInsensitiveDict(
        {
            "HOST": "192.168.1.100",
            "man": '"ssdp:discover"',
            "st": search_target,
            "_remote_addr": ("192.168.1.101", 31234),
        }
    )
    search_responder._on_data("M-SEARCH * HTTP/1.1", headers)

    assert len(sent) == 1
    st_lines = [line for line in sent[0].decode().split("\r\n") if line.lower().startswith("st:")]
    assert st_lines == [f"ST:{search_target}"]


def test_send_search_response_with_mx_is_sent_once(upnp_server: UpnpServerTuple, monkeypatch: Any) -> None:
    """Test that a search with an MX header is answered once, after the delay, not immediately as well."""
    # pylint: disable=redefined-outer-name, protected-access
    server = upnp_server.server
    search_responder = server._search_responder
    assert search_responder
    assert search_responder._response_transport
    response_transport = cast(Mock, search_responder._response_transport)
    response_transport.sendto = Mock(side_effect=None)

    scheduled: list[tuple[Callable[..., None], tuple[Any, ...]]] = []
    loop = Mock()
    loop.time = Mock(return_value=0.0)
    loop.call_at = Mock(side_effect=lambda _when, callback, *args: scheduled.append((callback, args)))
    monkeypatch.setattr(search_responder, "_loop", loop)

    headers = CaseInsensitiveDict(
        {
            "HOST": "192.168.1.100",
            "man": '"ssdp:discover"',
            "st": "upnp:rootdevice",
            "mx": "3",
            "_remote_addr": ("192.168.1.101", 31234),
        }
    )
    search_responder._on_data("M-SEARCH * HTTP/1.1", headers)

    # The response is deferred: scheduled once, nothing on the wire yet.
    assert len(scheduled) == 1
    response_transport.sendto.assert_not_called()

    # When the delay elapses, the one response is sent.
    callback, args = scheduled[0]
    callback(*args)
    assert response_transport.sendto.call_count == 1


class RateLimitedServiceTest(UpnpServerService):
    """Test Service with a rate limited eventable state variable."""

    SERVICE_DEFINITION = ServiceInfo(
        service_id="urn:upnp-org:serviceId:RateLimitedService",
        service_type="urn:schemas-upnp-org:service:RateLimitedService:1",
        control_url="/upnp/control/RateLimitedService",
        event_sub_url="/upnp/event/RateLimitedService",
        scpd_url="/RateLimitedService.xml",
        xml=ET.Element("server_service"),
    )

    STATE_VARIABLE_DEFINITIONS = {
        "RateLimitedVariable_ui4": create_event_var("ui4", max_rate=0.2),
    }


async def test_rate_limited_event_is_sent_later() -> None:
    """Test a change within max_rate of the last event is sent once max_rate has passed."""
    service = RateLimitedServiceTest(Mock())
    state_var = service.state_variable("RateLimitedVariable_ui4")

    with patch.object(service, "async_send_events") as async_send_events:
        state_var.value = 1
        await asyncio.sleep(0.05)
        assert async_send_events.await_count == 1

        # Within max_rate of the last event: deferred.
        state_var.value = 2
        await asyncio.sleep(0.05)
        assert async_send_events.await_count == 1
        await asyncio.sleep(0.3)
        assert async_send_events.await_count == 2

        # Once the deferred event has been sent, later changes are evented again.
        state_var.value = 3
        await asyncio.sleep(0.5)
        assert async_send_events.await_count == 3


async def test_rate_limited_changes_without_await_are_sent_once() -> None:
    """Test two changes without an await in between send one event, and the second is deferred."""
    service = RateLimitedServiceTest(Mock())
    state_var = service.state_variable("RateLimitedVariable_ui4")

    with patch.object(service, "async_send_events") as async_send_events:
        state_var.value = 1
        state_var.value = 2
        await asyncio.sleep(0.05)
        assert async_send_events.await_count == 1
        await asyncio.sleep(0.3)
        assert async_send_events.await_count == 2


class RateLimitedDeviceTest(UpnpServerDevice):
    """Test device with a rate limited service."""

    DEVICE_DEFINITION = ServerDeviceTest.DEVICE_DEFINITION
    EMBEDDED_DEVICES = []
    SERVICES = [RateLimitedServiceTest]


async def test_deferred_event_is_cancelled_on_stop() -> None:
    """Test a deferred event is not sent after the server has stopped."""
    server = UpnpServer(RateLimitedDeviceTest, ("127.0.0.1", 0), http_port=80, boot_id=1, config_id=1)
    server._create_device()  # pylint: disable=protected-access
    device = server._device  # pylint: disable=protected-access
    assert device
    service = cast(RateLimitedServiceTest, device.all_services[0])
    state_var = service.state_variable("RateLimitedVariable_ui4")

    with patch.object(service, "async_send_events") as async_send_events:
        state_var.value = 1
        await asyncio.sleep(0.05)
        state_var.value = 2  # Deferred.
        await server.async_stop()
        await asyncio.sleep(0.3)
        assert async_send_events.await_count == 1
