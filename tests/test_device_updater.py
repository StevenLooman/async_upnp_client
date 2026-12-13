"""Unit tests for device_updater."""

from unittest.mock import AsyncMock

import pytest

from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.device_updater import DeviceUpdater
from async_upnp_client.utils import CaseInsensitiveDict

from .conftest import RESPONSE_MAP, UpnpRecordingTestRequester

DEVICE_URL = "http://dlna_dmr:1234/device.xml"
NEW_DEVICE_URL = "http://192.168.1.3:1234/device.xml"


async def _updater(requester: UpnpRecordingTestRequester) -> DeviceUpdater:
    """Create an updater for an unavailable device, without starting it."""
    factory = UpnpFactory(requester)
    device = await factory.async_create_device(DEVICE_URL)
    device.available = False
    requester.requests.clear()
    return DeviceUpdater(device, factory)


def _headers(updater: DeviceUpdater, location: str) -> CaseInsensitiveDict:
    """Create the headers of an advertisement of the device, after a reboot."""
    return CaseInsensitiveDict(
        {
            "NT": "upnp:rootdevice",
            "_udn": updater._device.udn,  # pylint: disable=protected-access
            "BOOTID.UPNP.ORG": "2",
            "LOCATION": location,
        }
    )


@pytest.mark.parametrize("method", ["_async_on_alive", "_async_on_update"])
@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1:8123/api",
        "http://localhost/",
        "http://[::1]/",
        "http://169.254.169.254/",
        "file:///etc/passwd",
    ],
)
async def test_invalid_location_is_ignored(method: str, location: str) -> None:
    """An advertisement with an invalid location is ignored, like SsdpListener does."""
    # pylint: disable=protected-access
    requester = UpnpRecordingTestRequester(RESPONSE_MAP)
    updater = await _updater(requester)

    await getattr(updater, method)(_headers(updater, location))

    assert not requester.requests
    assert updater._device.device_url == DEVICE_URL
    assert not updater._device.available


@pytest.mark.parametrize("method", ["_async_on_alive", "_async_on_update"])
async def test_new_location_reinits_device(method: str) -> None:
    """A device may move to another address."""
    # pylint: disable=protected-access
    requester = UpnpRecordingTestRequester(RESPONSE_MAP)
    updater = await _updater(requester)
    new_device = await UpnpFactory(requester).async_create_device(DEVICE_URL)
    updater._factory.async_create_device = AsyncMock(return_value=new_device)  # type: ignore[method-assign]

    await getattr(updater, method)(_headers(updater, NEW_DEVICE_URL))

    updater._factory.async_create_device.assert_awaited_once_with(NEW_DEVICE_URL)
    assert updater._device.ssdp_headers["BOOTID.UPNP.ORG"] == "2"
    assert updater._device.available


@pytest.mark.parametrize(
    ("changes", "available"),
    [
        ({}, False),
        ({"_udn": "uuid:another-device"}, True),
        ({"NT": "urn:schemas-upnp-org:service:RenderingControl:1"}, True),
    ],
)
async def test_byebye(changes: dict[str, str], available: bool) -> None:
    """Only a byebye of the root device itself makes the device unavailable."""
    # pylint: disable=protected-access
    updater = await _updater(UpnpRecordingTestRequester(RESPONSE_MAP))
    updater._device.available = True
    headers = CaseInsensitiveDict({"NT": "upnp:rootdevice", "_udn": updater._device.udn, **changes})

    await updater._async_on_byebye(headers)

    assert updater._device.available is available
