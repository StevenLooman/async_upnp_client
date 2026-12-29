"""Unit tests for the DLNA DMR profile."""
# pylint: disable=too-many-lines

import asyncio
import time
from datetime import timedelta
from typing import Sequence
from unittest import mock

import defusedxml.ElementTree
import pytest
from didl_lite import didl_lite

from async_upnp_client.client import UpnpService, UpnpStateVariable
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.const import UDA_ACTION_RESPONSE_TIMEOUT, HttpRequest, HttpResponse
from async_upnp_client.exceptions import UpnpConnectionTimeoutError
from async_upnp_client.profiles.dlna import (
    DmrDevice,
    _parse_last_change_event,
    dlna_handle_notify_last_change,
    split_commas,
)

from ..conftest import RESPONSE_MAP, UpnpRecordingTestRequester, UpnpTestNotifyServer, UpnpTestRequester, read_file

AVT_NOTIFY_HEADERS = {
    "NT": "upnp:event",
    "NTS": "upnp:propchange",
    "SID": "uuid:dummy-avt1",
}

AVT_CURRENT_TRANSPORT_ACTIONS_NOTIFY_BODY_FMT = """
<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">
    <e:property>
        <LastChange>
            &lt;Event xmlns=&quot;urn:schemas-upnp-org:metadata-1-0/AVT/&quot;&gt;
                &lt;InstanceID val=&quot;0&quot;&gt;
                    &lt;CurrentTransportActions val=&quot;{actions}&quot;/&gt;
                    &lt;/InstanceID&gt;
            &lt;/Event&gt;
        </LastChange>
    </e:property>
</e:propertyset>
"""


@pytest.mark.parametrize(
    "transport_state, actions, expected",
    [
        pytest.param("NO_MEDIA_PRESENT", "", False, id="no-media-empty-actions"),
        pytest.param("NO_MEDIA_PRESENT", "Stop", False, id="no-media-stale-stop-action"),
        pytest.param("STOPPED", "", True, id="stopped-empty-actions"),
        pytest.param("STOPPED", "Play", False, id="stopped-without-stop-action"),
        pytest.param("PLAYING", "", True, id="playing-empty-actions"),
        pytest.param("PLAYING", "Pause,Stop", True, id="playing-stop-action"),
        pytest.param("PLAYING", "Pause", False, id="playing-without-stop-action"),
        pytest.param("PAUSED_PLAYBACK", "Play,Stop", True, id="paused-stop-action"),
        pytest.param("TRANSITIONING", "Stop", True, id="transitioning-stop-action"),
    ],
)
@pytest.mark.asyncio
async def test_can_stop(transport_state: str, actions: str, expected: bool) -> None:
    """Stop is unavailable without media; other states keep the action-list fallback."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    service.state_variable("TransportState").value = transport_state
    service.state_variable("CurrentTransportActions").value = actions

    assert profile.has_stop
    assert profile.can_stop is expected


@pytest.mark.parametrize(
    "transport_state, expected",
    [
        pytest.param("NO_MEDIA_PRESENT", False, id="no-media"),
        pytest.param("PLAYING", True, id="playing"),
    ],
)
@pytest.mark.asyncio
async def test_can_stop_unknown_actions(transport_state: str, expected: bool) -> None:
    """Only the no-media state disables Stop when transport actions are unknown."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    service.state_variable("TransportState").value = transport_state

    assert service.state_variable("CurrentTransportActions").value is None
    assert profile.can_stop is expected


@pytest.mark.asyncio
async def test_can_stop_missing_transport_state() -> None:
    """A device without transport state or action information retains the fallback."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    del service.state_variables["TransportState"]
    del service.state_variables["CurrentTransportActions"]

    assert profile.transport_state is None
    assert profile.has_stop
    assert profile.can_stop


UNUSABLE_METADATA = [
    "not xml at all",
    "<DIDL-Lite>",
    '<!DOCTYPE x [<!ENTITY test "value">]><DIDL-Lite>&test;</DIDL-Lite>',
    "",
    "NOT_IMPLEMENTED",
    "<DIDL-Lite/>",
]

VALID_METADATA = """
<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"
           xmlns:dc="http://purl.org/dc/elements/1.1/"
           xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">
  <item id="1" parentID="0" restricted="1">
    <dc:title>Test track</dc:title>
    <upnp:class>object.item.audioItem.musicTrack</upnp:class>
    <upnp:artist>Test artist</upnp:artist>
    <upnp:albumArtURI>/cover.jpg</upnp:albumArtURI>
  </item>
</DIDL-Lite>
"""


@pytest.mark.parametrize("metadata", UNUSABLE_METADATA)
@pytest.mark.asyncio
async def test_unusable_metadata_event(metadata: str) -> None:
    """Unusable metadata clears old values without interrupting event processing."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(requester=requester, source=("192.168.1.2", 8090))
    profile = DmrDevice(device, event_handler=notify_server.event_handler)
    await profile.async_subscribe_services(auto_resubscribe=False)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    on_event = mock.Mock()
    profile.on_event = on_event

    # Repeat valid data after unusable data to verify recovery as well as clearing.
    for value in (VALID_METADATA, metadata, VALID_METADATA):
        on_event.reset_mock()
        service.notify_changed_state_variables(
            {
                "CurrentTrackURI": "http://example.com/track.mp3",
                "AVTransportURI": "http://example.com/playlist",
                "CurrentTrackMetaData": value,
                "AVTransportURIMetaData": value,
                "TransportState": "PLAYING",
            }
        )
        on_event.assert_called_once()
        assert profile.transport_state == "PLAYING"
        assert profile.media_title == ("Test track" if value == VALID_METADATA else None)
        assert profile.media_artist == ("Test artist" if value == VALID_METADATA else None)
        assert profile.media_playlist_title == ("Test track" if value == VALID_METADATA else None)
        assert profile.media_image_url == ("http://dlna_dmr:1234/cover.jpg" if value == VALID_METADATA else None)

    await profile.async_unsubscribe_services()


@pytest.mark.parametrize("metadata", UNUSABLE_METADATA)
@pytest.mark.asyncio
async def test_unusable_metadata_image(metadata: str) -> None:
    """Image access handles unusable metadata independently of event processing."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    service.state_variable("CurrentTrackMetaData").value = metadata

    assert profile.media_image_url is None


@pytest.mark.asyncio
async def test_unusable_metadata_poll() -> None:
    """Malformed track metadata does not interrupt a successful position poll."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    response = defusedxml.ElementTree.fromstring(read_file("dlna/dmr/action_GetPositionInfo.xml"))
    metadata = response.find(".//TrackMetaData")
    assert metadata is not None
    metadata.text = "not xml at all"
    requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/AVTransport1")] = HttpResponse(
        200, {}, defusedxml.ElementTree.tostring(response, encoding="unicode")
    )
    on_event = mock.Mock()
    profile.on_event = on_event

    # pylint: disable=protected-access
    await profile._async_poll_state_variables("AVT", "GetPositionInfo", InstanceID=0)

    on_event.assert_called_once()
    assert profile.media_track_number == 1
    assert profile.media_duration == 194
    assert profile.current_track_uri == "uri://1.mp3"
    assert profile.media_title is None
    assert profile.media_artist is None
    assert profile.media_image_url is None


def assert_xml_equal(left: defusedxml.ElementTree, right: defusedxml.ElementTree) -> None:
    """Check two XML trees are equal."""
    assert left.tag == right.tag
    assert left.text == right.text
    assert left.tail == right.tail
    assert left.attrib == right.attrib
    assert len(left) == len(right)
    for left_child, right_child in zip(left, right):
        assert_xml_equal(left_child, right_child)


def test_parse_last_change_event() -> None:
    """Test parsing a last change event."""
    data = """<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/">
<InstanceID val="0"><TransportState val="PAUSED_PLAYBACK"/></InstanceID>
</Event>"""
    assert _parse_last_change_event(data) == {"0": {"TransportState": "PAUSED_PLAYBACK"}}


def test_parse_last_change_event_multiple_instances() -> None:
    """Test parsing a last change event with multiple instance."""
    data = """<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/">
<InstanceID val="0"><TransportState val="PAUSED_PLAYBACK"/></InstanceID>
<InstanceID val="1"><TransportState val="PLAYING"/></InstanceID>
</Event>"""
    assert _parse_last_change_event(data) == {
        "0": {"TransportState": "PAUSED_PLAYBACK"},
        "1": {"TransportState": "PLAYING"},
    }


def test_parse_last_change_event_multiple_channels() -> None:
    """Test parsing a last change event with multiple channels."""
    data = """<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/">
<InstanceID val="0">
  <Volume channel="Master" val="10"/>
  <Volume channel="Left" val="20"/>
  <Volume channel="Right" val="30"/>
</InstanceID>
</Event>"""
    assert _parse_last_change_event(data) == {
        "0": {"Volume": "10"},
    }


def test_parse_last_change_event_invalid_xml() -> None:
    """Test parsing an invalid (non valid XML) last change event."""
    data = """<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/">
<InstanceID val="0"><TransportState val="PAUSED_PLAYBACK"></InstanceID>
</Event>"""
    assert _parse_last_change_event(data) == {"0": {"TransportState": "PAUSED_PLAYBACK"}}


@pytest.mark.parametrize(
    "value, expected",
    (
        ("", []),
        (",", []),
        (", ,", []),
        (
            "http-get:*:audio/mp3:*,http-get:*:audio/mp4:*,http-get:*:audio/x-m4a:*",
            [
                "http-get:*:audio/mp3:*",
                "http-get:*:audio/mp4:*",
                "http-get:*:audio/x-m4a:*",
            ],
        ),
        (
            "http-get:*:audio/mp3:*,http-get:*:audio/mp4:*,http-get:*:audio/x-m4a:*,",
            [
                "http-get:*:audio/mp3:*",
                "http-get:*:audio/mp4:*",
                "http-get:*:audio/x-m4a:*",
            ],
        ),
    ),
)
def test_split_commas(value: str, expected: list[str]) -> None:
    """Test splitting comma separated value lists."""
    actual = split_commas(value)
    assert actual == expected


@pytest.mark.asyncio
async def test_on_notify_dlna_event() -> None:
    """Test handling an event.."""
    changed_vars: list[UpnpStateVariable] = []

    def on_event(_self: UpnpService, changed_state_variables: Sequence[UpnpStateVariable]) -> None:
        nonlocal changed_vars
        changed_vars += changed_state_variables

        assert changed_state_variables
        if changed_state_variables[0].name == "LastChange":
            last_change = changed_state_variables[0]
            assert last_change.name == "LastChange"

            dlna_handle_notify_last_change(last_change)

    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
    service.on_event = on_event
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler
    await event_handler.async_subscribe(service)

    headers = {
        "NT": "upnp:event",
        "NTS": "upnp:propchange",
        "SID": "uuid:dummy",
    }
    body = """
<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">
    <e:property>
        <LastChange>
            &lt;Event xmlns=&quot;urn:schemas-upnp-org:metadata-1-0/RCS/&quot;&gt;
                &lt;InstanceID val=&quot;0&quot;&gt;
                    &lt;Mute channel=&quot;Master&quot; val=&quot;0&quot;/&gt;
                    &lt;Volume channel=&quot;Master&quot; val=&quot;50&quot;/&gt;
                    &lt;/InstanceID&gt;
            &lt;/Event&gt;
        </LastChange>
    </e:property>
</e:propertyset>
"""

    http_request = HttpRequest("NOTIFY", "http://dlna_dmr:1234/upnp/event/RenderingControl1", headers, body)
    result = await event_handler.handle_notify(http_request)
    assert result == 200

    assert len(changed_vars) == 3

    state_var = service.state_variable("Volume")
    assert state_var.value == 50


GET_TRANSPORT_INFO_RESPONSE_FMT = """<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope
    s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"
    xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
    <s:Body>
        <u:GetTransportInfoResponse xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
            <CurrentTransportState>{state}</CurrentTransportState>
            <CurrentTransportStatus>OK</CurrentTransportStatus>
            <CurrentSpeed>1</CurrentSpeed>
        </u:GetTransportInfoResponse>
    </s:Body>
</s:Envelope>
"""

GET_MEDIA_INFO_RESPONSE_FMT = """<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope
    s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"
    xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
    <s:Body>
        <u:GetMediaInfoResponse xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
            <NrTracks>1</NrTracks>
            <MediaDuration>00:00:01</MediaDuration>
            <CurrentURI>{uri}</CurrentURI>
            <CurrentURIMetaData></CurrentURIMetaData>
            <NextURI></NextURI>
            <NextURIMetaData></NextURIMetaData>
            <PlayMedium>NETWORK</PlayMedium>
            <RecordMedium>NOT_IMPLEMENTED</RecordMedium>
            <WriteStatus>NOT_IMPLEMENTED</WriteStatus>
        </u:GetMediaInfoResponse>
    </s:Body>
</s:Envelope>
"""

SET_AV_TRANSPORT_URI_RESPONSE = """<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope
    s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"
    xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
    <s:Body>
        <u:SetAVTransportURIResponse xmlns:u="urn:schemas-upnp-org:service:AVTransport:1"/>
    </s:Body>
</s:Envelope>
"""

PREVIOUS_MEDIA_URI = "http://192.0.2.1/previous.mp3"
NEW_MEDIA_URI = "http://192.0.2.1/new.mp3"


class SoapActionTestRequester(UpnpTestRequester):
    """Test requester answering each SOAP action with its own response(s), and recording the actions called."""

    # pylint: disable=too-few-public-methods

    def __init__(self) -> None:
        """Initialize."""
        super().__init__(RESPONSE_MAP)
        # Response bodies (or exceptions to raise) per action name, the last one is repeated.
        self.action_responses: dict[str, list[str | Exception]] = {}
        self.action_calls: list[str] = []

    async def async_http_request(self, http_request: HttpRequest) -> HttpResponse:
        """Do a HTTP request."""
        soap_action = http_request.headers.get("SOAPAction", "").strip('"')
        if not soap_action:
            return await super().async_http_request(http_request)

        action_name = soap_action.rpartition("#")[2]
        self.action_calls.append(action_name)
        responses = self.action_responses.get(action_name)
        if not responses:
            return await super().async_http_request(http_request)

        await asyncio.sleep(0.01)
        body = responses.pop(0) if len(responses) > 1 else responses[0]
        if isinstance(body, Exception):
            raise body
        return HttpResponse(200, {}, body)


@pytest.mark.asyncio
async def test_wait_for_can_play_evented() -> None:
    """Test async_wait_for_can_play with a variable change event."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler
    profile = DmrDevice(device, event_handler=event_handler)
    await profile.async_subscribe_services()

    # Send a NOTIFY of CurrentTransportActions without Play
    http_request = HttpRequest(
        "NOTIFY",
        "http://dlna_dmr:1234/upnp/event/AVTransport1",
        AVT_NOTIFY_HEADERS,
        AVT_CURRENT_TRANSPORT_ACTIONS_NOTIFY_BODY_FMT.format(actions="Stop"),
    )
    result = await event_handler.handle_notify(http_request)
    assert result == 200

    # Should not be able to play yet
    assert not profile.can_play

    # Trigger variable change event in 0.1 seconds, less than the sleep time of
    # the wait loop
    async def delayed_notify() -> None:
        await asyncio.sleep(0.1)
        # Send NOTIFY of change to CurrentTransportActions
        http_request = HttpRequest(
            "NOTIFY",
            "http://dlna_dmr:1234/upnp/event/AVTransport1",
            AVT_NOTIFY_HEADERS,
            AVT_CURRENT_TRANSPORT_ACTIONS_NOTIFY_BODY_FMT.format(actions="Pause,Play"),
        )
        result = await event_handler.handle_notify(http_request)
        assert result == 200

    loop = asyncio.get_event_loop()
    notify_task = loop.create_task(delayed_notify())
    assert notify_task

    # Call async_wait_for_can_play and check it returned shortly after notification
    started = time.monotonic()
    await profile.async_wait_for_can_play()
    waited_time = time.monotonic() - started

    assert 0.1 <= waited_time <= 0.5

    assert profile.can_play

    await profile.async_unsubscribe_services()


@pytest.mark.asyncio
async def test_wait_for_can_play_polled() -> None:
    """Test async_wait_for_can_play polling state variables."""
    requester = SoapActionTestRequester()
    requester.action_responses["GetTransportInfo"] = [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="STOPPED")]

    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)

    # Polling of CurrentTransportActions does not contain "Play" yet
    requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/AVTransport1")] = HttpResponse(
        200,
        {},
        read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
    )
    # Force update of CurrentTransportActions
    # pylint: disable=protected-access
    await profile._async_poll_state_variables("AVT", ["GetCurrentTransportActions"], InstanceID=0)

    # Should not be able to play yet
    assert not profile.can_play

    # Polling of CurrentTransportActions now contains "Play"
    requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/AVTransport1")] = HttpResponse(
        200,
        {},
        read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml"),
    )

    # Call async_wait_for_can_play and check it returned after polling
    started = time.monotonic()
    await profile.async_wait_for_can_play()
    waited_time = time.monotonic() - started

    assert 0.1 <= waited_time <= 1.0

    assert profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_timeout() -> None:
    """Test async_wait_for_can_play times out waiting for ability to play."""
    requester = SoapActionTestRequester()
    requester.action_responses["GetTransportInfo"] = [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="STOPPED")]
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)

    # Polling of CurrentTransportActions does not contain "Play" yet
    requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/AVTransport1")] = HttpResponse(
        200,
        {},
        read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
    )
    # Force update of CurrentTransportActions
    # pylint: disable=protected-access
    await profile._async_poll_state_variables("AVT", ["GetCurrentTransportActions"], InstanceID=0)

    # Should not be able to play
    assert not profile.can_play

    # Call async_wait_for_can_play with a shorter timeout (to not delay tests too long)
    started = time.monotonic()
    await profile.async_wait_for_can_play(max_wait_time=0.5)
    waited_time = time.monotonic() - started

    assert 0.5 <= waited_time <= 1.5

    assert not profile.can_play


async def _create_waiting_profile(
    actions_responses: list[str | Exception],
    transport_info_responses: list[str | Exception],
    media_info_responses: list[str | Exception] | None = None,
    set_transport_uri: bool = True,
) -> tuple[DmrDevice, SoapActionTestRequester]:
    """Create a DmrDevice whose CurrentTransportActions were polled once, then set to NEW_MEDIA_URI.

    No action calls are recorded up to that point.
    """
    requester = SoapActionTestRequester()
    requester.action_responses["GetCurrentTransportActions"] = actions_responses
    requester.action_responses["GetTransportInfo"] = transport_info_responses
    requester.action_responses["GetMediaInfo"] = media_info_responses or [
        GET_MEDIA_INFO_RESPONSE_FMT.format(uri=NEW_MEDIA_URI)
    ]
    requester.action_responses["SetAVTransportURI"] = [SET_AV_TRANSPORT_URI_RESPONSE]
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    # pylint: disable=protected-access
    await profile._async_poll_state_variables("AVT", ["GetCurrentTransportActions"], InstanceID=0)
    if set_transport_uri:
        await profile.async_set_transport_uri(NEW_MEDIA_URI, "New media", "")
    requester.action_calls.clear()
    return profile, requester


@pytest.mark.asyncio
async def test_wait_for_can_play_play_offered() -> None:
    """Test async_wait_for_can_play returns at once, without polling, when Play is offered."""
    profile, requester = await _create_waiting_profile(
        [read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml")],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="STOPPED")],
    )
    assert profile.can_play

    started = time.monotonic()
    await profile.async_wait_for_can_play()
    waited_time = time.monotonic() - started

    assert waited_time < 0.1
    assert requester.action_calls == []


@pytest.mark.asyncio
async def test_wait_for_can_play_playing() -> None:
    """Test async_wait_for_can_play stops waiting when the device plays without offering Play."""
    profile, requester = await _create_waiting_profile(
        [read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml")],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="PLAYING")],
    )
    assert not profile.can_play

    started = time.monotonic()
    await profile.async_wait_for_can_play(max_wait_time=2)
    waited_time = time.monotonic() - started

    assert waited_time < 1.0
    assert requester.action_calls.count("GetTransportInfo") == 1
    assert requester.action_calls.count("GetMediaInfo") == 1
    assert profile.transport_state == "PLAYING"
    assert profile.av_transport_uri == NEW_MEDIA_URI
    assert not profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_transitioning_to_playing() -> None:
    """Test async_wait_for_can_play stops waiting once a transitioning device is polled as playing."""
    profile, requester = await _create_waiting_profile(
        [read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml")],
        [
            GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="TRANSITIONING"),
            GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="PLAYING"),
        ],
    )

    started = time.monotonic()
    await profile.async_wait_for_can_play(max_wait_time=2)
    waited_time = time.monotonic() - started

    assert waited_time < 1.5
    assert requester.action_calls.count("GetTransportInfo") == 2
    assert requester.action_calls.count("GetMediaInfo") == 1
    assert profile.transport_state == "PLAYING"


@pytest.mark.asyncio
async def test_wait_for_can_play_transitioning_timeout() -> None:
    """Test async_wait_for_can_play still times out when the device stays transitioning."""
    profile, requester = await _create_waiting_profile(
        [read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml")],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="TRANSITIONING")],
    )

    started = time.monotonic()
    await profile.async_wait_for_can_play(max_wait_time=0.5)
    waited_time = time.monotonic() - started

    assert 0.5 <= waited_time <= 1.5
    assert requester.action_calls.count("GetTransportInfo") >= 1
    assert profile.transport_state == "TRANSITIONING"
    assert not profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_stale_playing() -> None:
    """Test async_wait_for_can_play does not trust a PLAYING state from before it was called."""
    profile, requester = await _create_waiting_profile(
        [
            read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
            read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml"),
        ],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="STOPPED")],
    )
    # E.g. the previous media was still playing when the state was last known
    service = profile.profile_device.service("urn:schemas-upnp-org:service:AVTransport:1")
    service.state_variable("TransportState").value = "PLAYING"
    assert not profile.can_play

    await profile.async_wait_for_can_play(max_wait_time=2)

    assert requester.action_calls.count("GetTransportInfo") == 1
    assert profile.transport_state == "STOPPED"
    assert profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_playing_previous_media() -> None:
    """Test async_wait_for_can_play keeps waiting while the device still plays the previous media."""
    profile, requester = await _create_waiting_profile(
        [
            read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
            read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
            read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml"),
        ],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="PLAYING")],
        [GET_MEDIA_INFO_RESPONSE_FMT.format(uri=PREVIOUS_MEDIA_URI)],
    )

    await profile.async_wait_for_can_play(max_wait_time=2)

    # Play is offered on the second poll: async_play() will not skip it
    assert requester.action_calls.count("GetCurrentTransportActions") == 2
    assert requester.action_calls.count("GetMediaInfo") == 2
    assert profile.av_transport_uri == PREVIOUS_MEDIA_URI
    assert profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_playing_without_requested_uri() -> None:
    """Test async_wait_for_can_play does not trust PLAYING when no URI was set through it."""
    profile, requester = await _create_waiting_profile(
        [read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml")],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="PLAYING")],
        set_transport_uri=False,
    )

    started = time.monotonic()
    await profile.async_wait_for_can_play(max_wait_time=0.5)
    waited_time = time.monotonic() - started

    assert 0.5 <= waited_time <= 1.5
    assert requester.action_calls.count("GetMediaInfo") == 0
    assert not profile.can_play


@pytest.mark.asyncio
async def test_wait_for_can_play_poll_timeout() -> None:
    """Test async_wait_for_can_play keeps waiting when a poll times out."""
    profile, requester = await _create_waiting_profile(
        [
            read_file("dlna/dmr/action_GetCurrentTransportActions_Stop.xml"),
            UpnpConnectionTimeoutError("timed out"),
            read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml"),
        ],
        [GET_TRANSPORT_INFO_RESPONSE_FMT.format(state="STOPPED")],
    )

    await profile.async_wait_for_can_play(max_wait_time=2)

    assert requester.action_calls.count("GetCurrentTransportActions") == 2
    assert profile.can_play


@pytest.mark.asyncio
async def test_fetch_headers() -> None:
    """Test _fetch_headers when the server supports HEAD, GET with range, or just GET."""
    # pylint: disable=protected-access
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)

    media_url = "http://dlna_dms:4321/object/file_1222"
    fetch_headers = {"GetContentFeatures.dlna.org": "1"}
    expected_response_headers = {"Content-Length": "1024", "Content-Type": "audio/mpeg"}

    # When HEAD works
    with mock.patch.object(profile.profile_device.requester, "async_http_request") as ahr_mock:
        ahr_mock.side_effect = [HttpResponse(200, expected_response_headers, "")]
        headers = await profile._fetch_headers(media_url, fetch_headers)
        ahr_mock.assert_awaited_once_with(HttpRequest("HEAD", media_url, fetch_headers, None))
        assert headers == expected_response_headers

    # HEAD method is not allowed, but GET with Range works
    with mock.patch.object(profile.profile_device.requester, "async_http_request") as ahr_mock:
        ranged_response_headers = dict(expected_response_headers)
        ranged_response_headers["Content-Range"] = "bytes 0-0/1024"
        ahr_mock.side_effect = [
            HttpResponse(405, expected_response_headers, ""),
            HttpResponse(200, ranged_response_headers, ""),
        ]
        headers = await profile._fetch_headers(media_url, fetch_headers)
        assert ahr_mock.await_args_list == [
            mock.call(HttpRequest("HEAD", media_url, fetch_headers, None)),
            mock.call(HttpRequest("GET", media_url, dict(fetch_headers, Range="bytes=0-0"), None)),
        ]
        assert headers == ranged_response_headers

    # HEAD method and GET with Range is not allowed, but plain GET works
    with mock.patch.object(profile.profile_device.requester, "async_http_request") as ahr_mock:
        # Different headers for working response, to check correct thing returned
        get_headers = dict(expected_response_headers)
        get_headers["Content-Length"] = "2"
        ahr_mock.side_effect = [
            HttpResponse(405, expected_response_headers, ""),
            HttpResponse(405, expected_response_headers, ""),
            HttpResponse(200, get_headers, ""),
        ]
        headers = await profile._fetch_headers(media_url, fetch_headers)
        assert ahr_mock.await_args_list == [
            mock.call(HttpRequest("HEAD", media_url, fetch_headers, None)),
            mock.call(HttpRequest("GET", media_url, dict(fetch_headers, Range="bytes=0-0"), None)),
            mock.call(HttpRequest("GET", media_url, fetch_headers, None)),
        ]
        assert headers == get_headers

    # HTTP 404 should bail early
    with mock.patch.object(profile.profile_device.requester, "async_http_request") as ahr_mock:
        ahr_mock.side_effect = [
            HttpResponse(404, expected_response_headers, ""),
            HttpResponse(405, expected_response_headers, ""),
            HttpResponse(200, expected_response_headers, ""),
        ]
        headers = await profile._fetch_headers(media_url, fetch_headers)
        ahr_mock.assert_called_once_with(HttpRequest("HEAD", media_url, fetch_headers, None))
        assert headers is None

    # Repeated server failures should give no headers
    with mock.patch.object(profile.profile_device.requester, "async_http_request") as ahr_mock:
        # Different headers for working response, to check correct thing returned
        ahr_mock.return_value = HttpResponse(500, {}, "")
        headers = await profile._fetch_headers(media_url, fetch_headers)
        assert ahr_mock.await_args_list == [
            mock.call(HttpRequest("HEAD", media_url, fetch_headers, None)),
            mock.call(HttpRequest("GET", media_url, dict(fetch_headers, Range="bytes=0-0"), None)),
            mock.call(HttpRequest("GET", media_url, fetch_headers, None)),
        ]
        assert headers is None


@pytest.mark.asyncio
async def test_construct_play_media_metadata_types() -> None:
    """Test various MIME and UPnP type options for construct_play_media_metadata."""
    # pylint: disable=too-many-statements
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler
    profile = DmrDevice(device, event_handler=event_handler)

    media_url = "http://dlna_dms:4321/object/file_1222"
    media_title = "Test music"

    # No server to supply DLNA headers
    metadata_xml = await profile.construct_play_media_metadata(media_url, media_title)
    # Sanity check that didl_lite is giving expected XML
    expected_xml = defusedxml.ElementTree.fromstring(
        """<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"
 xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:sec="http://www.sec.co.kr/"
 xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">
<item id="0" parentID="-1" restricted="false">
<dc:title>Test music</dc:title>
<upnp:class>object.item</upnp:class>
<res protocolInfo="http-get:*:application/octet-stream:*">
http://dlna_dms:4321/object/file_1222
</res>
</item>
</DIDL-Lite>""".replace("\n", "")
    )
    assert_xml_equal(defusedxml.ElementTree.fromstring(metadata_xml), expected_xml)

    metadata = didl_lite.from_xml_string(metadata_xml)[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item"
    assert metadata.res
    assert metadata.res is metadata.resources
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:application/octet-stream:*"

    metadata = didl_lite.from_xml_string(await profile.construct_play_media_metadata(media_url + ".mp3", media_title))[
        0
    ]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.audioItem"
    assert metadata.res[0].uri == media_url + ".mp3"
    assert metadata.res[0].protocol_info == "http-get:*:audio/mpeg:*"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, default_mime_type="video/test-mime")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/test-mime:*"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, default_upnp_class="object.item.imageItem")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.imageItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:application/octet-stream:*"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, override_mime_type="video/test-mime")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/test-mime:*"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url, media_title, override_upnp_class="object.item.imageItem"
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.imageItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:application/octet-stream:*"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            override_dlna_features="DLNA_OVERRIDE_FEATURES",
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:application/octet-stream:DLNA_OVERRIDE_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            override_mime_type="video/test-mime",
            override_dlna_features="DLNA_OVERRIDE_FEATURES",
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/test-mime:DLNA_OVERRIDE_FEATURES"

    # Media server supplies media information for HEAD requests
    requester.response_map[("HEAD", media_url)] = HttpResponse(
        200,
        {
            "ContentFeatures.dlna.org": "DLNA_SERVER_FEATURES",
            "Content-Type": "video/server-mime",
        },
        "",
    )
    requester.response_map[("HEAD", media_url + ".mp3")] = HttpResponse(
        200,
        {
            "ContentFeatures.dlna.org": "DLNA_SERVER_FEATURES",
            "Content-Type": "video/server-mime",
        },
        "",
    )

    metadata = didl_lite.from_xml_string(await profile.construct_play_media_metadata(media_url, media_title))[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(await profile.construct_play_media_metadata(media_url + ".mp3", media_title))[
        0
    ]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url + ".mp3"
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, default_mime_type="video/test-mime")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, default_upnp_class="object.item.imageItem")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(media_url, media_title, override_mime_type="image/test-mime")
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.imageItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:image/test-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url, media_title, override_upnp_class="object.item.imageItem"
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.imageItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_SERVER_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            override_dlna_features="DLNA_OVERRIDE_FEATURES",
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.videoItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:video/server-mime:DLNA_OVERRIDE_FEATURES"

    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            override_mime_type="image/test-mime",
            override_dlna_features="DLNA_OVERRIDE_FEATURES",
        )
    )[0]
    assert metadata.title == media_title
    assert metadata.upnp_class == "object.item.imageItem"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:image/test-mime:DLNA_OVERRIDE_FEATURES"


@pytest.mark.asyncio
async def test_construct_play_media_metadata_meta_data() -> None:
    """Test meta_data values for construct_play_media_metadata."""
    requester = UpnpTestRequester(RESPONSE_MAP)
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    notify_server = UpnpTestNotifyServer(
        requester=requester,
        source=("192.168.1.2", 8090),
    )
    event_handler = notify_server.event_handler
    profile = DmrDevice(device, event_handler=event_handler)

    media_url = "http://dlna_dms:4321/object/file_1222.mp3"
    media_title = "Test music"
    meta_data = {
        "title": "Test override title",  # Should override media_title parameter
        "description": "Short test description",  # In base audioItem class
        "artist": "Test singer",
        "album": "Test album",
        "originalTrackNumber": 3,  # Should be converted to lower_camel_case
    }

    # No server information about media type or contents

    # Without specifying UPnP class, only generic types lacking certain values are used
    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            meta_data=meta_data,
        )
    )[0]
    assert metadata.upnp_class == "object.item.audioItem"
    assert metadata.title == "Test override title"
    assert metadata.description == "Short test description"
    assert not hasattr(metadata, "artist")
    assert not hasattr(metadata, "album")
    assert not hasattr(metadata, "original_track_number")
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:audio/mpeg:*"

    # Set the UPnP class correctly
    metadata = didl_lite.from_xml_string(
        await profile.construct_play_media_metadata(
            media_url,
            media_title,
            override_upnp_class="object.item.audioItem.musicTrack",
            meta_data=meta_data,
        )
    )[0]
    assert metadata.upnp_class == "object.item.audioItem.musicTrack"
    assert metadata.title == "Test override title"
    assert metadata.description == "Short test description"
    assert metadata.artist == "Test singer"
    assert metadata.album == "Test album"
    assert metadata.original_track_number == "3"
    assert metadata.res[0].uri == media_url
    assert metadata.res[0].protocol_info == "http-get:*:audio/mpeg:*"


TRANSPORT_COMMANDS = (
    "SetAVTransportURI",
    "SetNextAVTransportURI",
    "Play",
    "Pause",
    "Stop",
    "Next",
    "Previous",
    "Seek",
)


@pytest.mark.asyncio
async def test_transport_commands_use_transport_action_timeout() -> None:
    """Transport commands wait up to the UPnP action response time; polling keeps the default."""
    requester = UpnpRecordingTestRequester(RESPONSE_MAP, empty_responses=TRANSPORT_COMMANDS)
    requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/AVTransport1")] = HttpResponse(
        200,
        {},
        read_file("dlna/dmr/action_GetCurrentTransportActions_PlaySeek.xml"),
    )
    factory = UpnpFactory(requester)
    device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    assert profile.transport_action_timeout == UDA_ACTION_RESPONSE_TIMEOUT == 30.0

    await profile.async_set_transport_uri("http://dlna_dms:4321/media.mp3", "Title", meta_data="")
    await profile.async_set_next_transport_uri("http://dlna_dms:4321/next.mp3", "Next", meta_data="")
    await profile.async_play()
    await profile.async_pause()
    await profile.async_stop()
    await profile.async_next()
    await profile.async_previous()
    await profile.async_seek_abs_time(timedelta(seconds=10))
    assert requester.last_request("Seek").timeout == UDA_ACTION_RESPONSE_TIMEOUT
    await profile.async_seek_rel_time(timedelta(seconds=20))
    for name in TRANSPORT_COMMANDS:
        assert requester.last_request(name).timeout == UDA_ACTION_RESPONSE_TIMEOUT, name
    seek_units = [
        request.body
        for request in requester.requests
        if (request.headers or {}).get("SOAPAction", "").strip('"').endswith("#Seek")
    ]
    assert len(seek_units) == 2
    assert "<Unit>ABS_TIME</Unit>" in (seek_units[0] or "")
    assert "<Unit>REL_TIME</Unit>" in (seek_units[1] or "")

    # polling keeps the requester default
    # pylint: disable=protected-access
    await profile._async_poll_state_variables("AVT", ["GetCurrentTransportActions"], InstanceID=0)
    assert requester.last_request("GetCurrentTransportActions").timeout is None

    # consumers can fall back to the requester default
    profile.transport_action_timeout = None
    await profile.async_play()
    assert requester.last_request("Play").timeout is None


async def test_media_times_too_large() -> None:
    """A media position or duration which is too large is unknown."""
    device = await UpnpFactory(UpnpTestRequester(RESPONSE_MAP)).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)
    service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
    for name in ("RelativeTimePosition", "CurrentTrackDuration"):
        service.state_variable(name).upnp_value = "123456789012345:00:00"

    assert profile.media_position is None
    assert profile.media_duration is None


@pytest.mark.parametrize("volume, expected", [(0.29, 29), (0.57, 57), (0.58, 58), (0.5, 50), (1.0, 100)])
async def test_set_volume_level_rounds(volume: float, expected: int) -> None:
    """A volume level is rounded to the nearest device step, not truncated."""
    requester = UpnpRecordingTestRequester(RESPONSE_MAP, empty_responses=("SetVolume",))
    device = await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")
    profile = DmrDevice(device, event_handler=None)

    await profile.async_set_volume_level(volume)

    assert f"<DesiredVolume>{expected}</DesiredVolume>" in (requester.last_request("SetVolume").body or "")


def test_parse_last_change_event_forbidden_xml() -> None:
    """A LastChange with an entity declaration has no changes."""
    assert not _parse_last_change_event('<!DOCTYPE a [<!ENTITY b "c">]><Event>&b;</Event>')
