"""Tests that requests to a device do not follow HTTP redirects (GHSA-hgjw-7pcx-wqrh).

A device chooses where its redirects go, so following one would bypass the checks on the URLs in its description.
"""

from typing import Any, AsyncGenerator, Callable

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from async_upnp_client.aiohttp import AiohttpRequester, AiohttpSessionRequester
from async_upnp_client.client import UpnpRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.const import HttpRequest
from async_upnp_client.description_cache import DescriptionCache
from async_upnp_client.exceptions import UpnpResponseError
from async_upnp_client.profiles.dlna import DmrDevice

from .conftest import UpnpTestNotifyServer, read_file

# pylint: disable=redefined-outer-name

RENDERING_CONTROL = "urn:schemas-upnp-org:service:RenderingControl:1"


class RedirectingDevice:
    """A device which redirects requests to some of its paths to another server."""

    def __init__(self) -> None:
        """Initialize."""
        self.redirects: dict[str, int] = {}
        self.redirected: list[tuple[str, str]] = []
        self.make_url: Callable[[str], Any] = str
        self.make_internal_url: Callable[[str], Any] = str

    def url(self, path: str) -> str:
        """Get the absolute URL of path on the device."""
        return str(self.make_url(path))

    async def handle(self, request: web.Request) -> web.Response:
        """Answer as the device."""
        if status := self.redirects.get(request.path):
            return web.Response(status=status, headers={"Location": str(self.make_internal_url(request.path))})
        if request.method == "SUBSCRIBE":
            return web.Response(headers={"SID": "uuid:dummy", "TIMEOUT": "Second-300"})
        if request.method == "POST":
            return web.Response(text=read_file("dlna/dmr/action_GetVolume.xml"))
        return web.Response(text=read_file(f"dlna/dmr{request.path}"))

    async def handle_internal(self, request: web.Request) -> web.Response:
        """Record a request which followed the redirect."""
        self.redirected.append((request.method, request.path))
        return web.Response(headers={"SID": "uuid:internal", "Content-Type": "audio/mpeg"})


@pytest_asyncio.fixture
async def redirecting_device(aiohttp_server: Any) -> RedirectingDevice:
    """Fixture for the device and the server it redirects to."""
    device = RedirectingDevice()
    for handler, attribute in ((device.handle, "make_url"), (device.handle_internal, "make_internal_url")):
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        server = await aiohttp_server(app)
        setattr(device, attribute, server.make_url)
    return device


@pytest_asyncio.fixture(params=[AiohttpRequester, AiohttpSessionRequester])
async def requester(request: pytest.FixtureRequest) -> AsyncGenerator[UpnpRequester, None]:
    """Fixture for both aiohttp requesters."""
    if request.param is AiohttpRequester:
        yield AiohttpRequester()
        return
    async with aiohttp.ClientSession() as session:
        yield AiohttpSessionRequester(session)


def _rebuild(request: HttpRequest) -> HttpRequest:
    """Rebuild the request, like a hook that does not know about the allow_redirects field."""
    return HttpRequest(request.method, request.url, request.headers, request.body)


def _rebuild_action(_action: Any, _args: Any, request: HttpRequest) -> HttpRequest:
    """Rebuild the request of an action call."""
    return _rebuild(request)


def _factory(requester: UpnpRequester, non_strict: bool = False, rebuilding_hooks: bool = False) -> UpnpFactory:
    """Create a factory, optionally with pre-hooks which rebuild the request."""
    if not rebuilding_hooks:
        return UpnpFactory(requester, non_strict=non_strict)
    return UpnpFactory(
        requester,
        non_strict=non_strict,
        on_pre_receive_device_spec=_rebuild,
        on_pre_receive_service_spec=_rebuild,
        on_pre_call_action=_rebuild_action,
    )


async def test_requester_allow_redirects(redirecting_device: RedirectingDevice, requester: UpnpRequester) -> None:
    """A requester follows redirects unless the request says not to."""
    redirecting_device.redirects["/foo"] = 302
    url = redirecting_device.url("/foo")

    response = await requester.async_http_request(HttpRequest("GET", url, {}, None, allow_redirects=False))
    assert response.status_code == 302
    assert not redirecting_device.redirected

    response = await requester.async_http_request(HttpRequest("GET", url, {}, None))
    assert response.status_code == 200
    assert redirecting_device.redirected == [("GET", "/foo")]


@pytest.mark.parametrize("rebuilding_hooks", [False, True])
@pytest.mark.parametrize("non_strict", [False, True])
@pytest.mark.parametrize("path", ["/device.xml", "/RenderingControl_1.xml"])
async def test_description_redirect(
    redirecting_device: RedirectingDevice,
    requester: UpnpRequester,
    path: str,
    non_strict: bool,
    rebuilding_hooks: bool,
) -> None:
    """A redirect of a device or service description is an error, and is not followed."""
    # pylint: disable=too-many-arguments, too-many-positional-arguments
    redirecting_device.redirects[path] = 302
    factory = _factory(requester, non_strict, rebuilding_hooks)

    with pytest.raises(UpnpResponseError) as exc_info:
        await factory.async_create_device(redirecting_device.url("/device.xml"))

    assert exc_info.value.status == 302
    assert not redirecting_device.redirected


@pytest.mark.parametrize("rebuilding_hooks", [False, True])
async def test_action_and_ping_redirect(
    redirecting_device: RedirectingDevice, requester: UpnpRequester, rebuilding_hooks: bool
) -> None:
    """A redirect of an action call is an error, and neither it nor one of a ping is followed."""
    factory = _factory(requester, rebuilding_hooks=rebuilding_hooks)
    device = await factory.async_create_device(redirecting_device.url("/device.xml"))
    action = device.service(RENDERING_CONTROL).action("GetVolume")
    assert not action.create_request(InstanceID=0, Channel="Master").allow_redirects
    assert (await action.async_call(InstanceID=0, Channel="Master"))["CurrentVolume"] == 3

    redirecting_device.redirects["/upnp/control/RenderingControl1"] = 307
    with pytest.raises(UpnpResponseError) as exc_info:
        await action.async_call(InstanceID=0, Channel="Master")
    assert exc_info.value.status == 307

    redirecting_device.redirects["/device.xml"] = 302
    await device.async_ping()
    assert not redirecting_device.redirected


async def test_event_subscription_redirect(redirecting_device: RedirectingDevice, requester: UpnpRequester) -> None:
    """A redirect of a SUBSCRIBE, its renewal or an UNSUBSCRIBE is an error, and is not followed."""
    device = await _factory(requester).async_create_device(redirecting_device.url("/device.xml"))
    service = device.service(RENDERING_CONTROL)
    event_handler = UpnpTestNotifyServer(requester=requester, source=("192.168.1.2", 8090)).event_handler
    path = "/upnp/event/RenderingControl1"

    redirecting_device.redirects[path] = 307
    with pytest.raises(UpnpResponseError) as exc_info:
        await event_handler.async_subscribe(service)
    assert exc_info.value.status == 307

    del redirecting_device.redirects[path]
    sid, _ = await event_handler.async_subscribe(service)
    redirecting_device.redirects[path] = 307
    with pytest.raises(UpnpResponseError):
        await event_handler.async_resubscribe(sid)

    del redirecting_device.redirects[path]
    sid, _ = await event_handler.async_subscribe(service)
    redirecting_device.redirects[path] = 307
    with pytest.raises(UpnpResponseError):
        await event_handler.async_unsubscribe(sid)
    assert not redirecting_device.redirected


async def test_description_cache_redirect(redirecting_device: RedirectingDevice, requester: UpnpRequester) -> None:
    """A redirect of a discovered location gives no description, and is not followed."""
    redirecting_device.redirects["/device.xml"] = 302
    cache = DescriptionCache(requester)

    assert await cache.async_get_description_dict(redirecting_device.url("/device.xml")) is None
    assert not redirecting_device.redirected


async def test_media_redirect_is_followed(redirecting_device: RedirectingDevice, requester: UpnpRequester) -> None:
    """The URL of media to play is given by the user of the library, and may redirect."""
    device = await _factory(requester).async_create_device(redirecting_device.url("/device.xml"))
    redirecting_device.redirects["/media.mp3"] = 302
    profile = DmrDevice(device, None)

    headers = await profile._fetch_headers(  # pylint: disable=protected-access
        redirecting_device.url("/media.mp3"), {}
    )
    assert headers
    assert headers["Content-Type"].startswith("audio/mpeg")
    assert redirecting_device.redirected == [("HEAD", "/media.mp3")]
