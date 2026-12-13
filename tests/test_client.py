"""Unit tests for client_factory and client modules."""

# pylint: disable=too-many-lines

from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, MutableMapping

import defusedxml.ElementTree as DET
import pytest

from async_upnp_client.client import UpnpStateVariable
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.const import HttpRequest, HttpResponse
from async_upnp_client.exceptions import (
    UpnpActionError,
    UpnpActionErrorCode,
    UpnpActionResponseError,
    UpnpError,
    UpnpResponseError,
    UpnpValueError,
    UpnpXmlContentError,
    UpnpXmlParseError,
)

from .conftest import RESPONSE_MAP, UpnpRecordingTestRequester, UpnpTestRequester, read_file


class TestUpnpStateVariable:
    """Tests for UpnpStateVariable."""

    @pytest.mark.asyncio
    async def test_init(self) -> None:
        """Test initialization of a UpnpDevice."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        assert device
        assert device.device_type == "urn:schemas-upnp-org:device:MediaRenderer:1"

        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        assert service

        service_by_id = device.service_id("urn:upnp-org:serviceId:RenderingControl")
        assert service_by_id == service

        state_var = service.state_variable("Volume")
        assert state_var

        action = service.action("GetVolume")
        assert action

        argument = action.argument("InstanceID")
        assert argument

    @pytest.mark.asyncio
    async def test_init_embedded_device(self) -> None:
        """Test initialization of a embedded UpnpDevice."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://igd:1234/device.xml")
        assert device
        assert device.device_type == "urn:schemas-upnp-org:device:InternetGatewayDevice:1"

        embedded_device = device.embedded_devices["urn:schemas-upnp-org:device:WANDevice:1"]
        assert embedded_device
        assert embedded_device.device_type == "urn:schemas-upnp-org:device:WANDevice:1"
        assert embedded_device.parent_device == device

    @pytest.mark.asyncio
    async def test_init_xml(self) -> None:
        """Test XML is stored on every part of the UpnpDevice."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        assert device.xml is not None

        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        assert service.xml is not None

        state_var = service.state_variable("Volume")
        assert state_var.xml is not None

        action = service.action("GetVolume")
        assert action.xml is not None

        argument = action.argument("InstanceID")
        assert argument is not None
        assert argument.xml is not None

    @pytest.mark.asyncio
    async def test_init_bad_xml(self) -> None:
        """Test missing device element in device description."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/device.xml")] = HttpResponse(
            200,
            {},
            read_file("dlna/dmr/device_bad_namespace.xml"),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        with pytest.raises(UpnpXmlContentError):
            await factory.async_create_device("http://dlna_dmr:1234/device.xml")

    @pytest.mark.asyncio
    async def test_empty_descriptor(self) -> None:
        """Test device with an empty descriptor file called in description.xml."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/device.xml")] = HttpResponse(
            200,
            {},
            read_file("dlna/dmr/device_with_empty_descriptor.xml"),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        with pytest.raises(UpnpXmlParseError):
            await factory.async_create_device("http://dlna_dmr:1234/device.xml")

    @pytest.mark.asyncio
    async def test_empty_descriptor_non_strict(self) -> None:
        """Test device with an empty descriptor file called in description.xml."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/device.xml")] = HttpResponse(
            200,
            {},
            read_file("dlna/dmr/device_with_empty_descriptor.xml"),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester, non_strict=True)
        await factory.async_create_device("http://dlna_dmr:1234/device.xml")

    @pytest.mark.asyncio
    async def test_set_value_volume(self) -> None:
        """Test calling parsing/reading values from UpnpStateVariable."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("Volume")

        state_var.value = 10
        assert state_var.value == 10
        assert state_var.upnp_value == "10"

        state_var.upnp_value = "20"
        assert state_var.value == 20
        assert state_var.upnp_value == "20"

    @pytest.mark.asyncio
    async def test_set_value_mute(self) -> None:
        """Test setting a boolean value."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("Mute")

        state_var.value = True
        assert state_var.value is True
        assert state_var.upnp_value == "1"

        state_var.value = False
        assert state_var.value is False
        assert state_var.upnp_value == "0"

        state_var.upnp_value = "1"
        assert state_var.value is True
        assert state_var.upnp_value == "1"

        state_var.upnp_value = "0"
        assert state_var.value is False
        assert state_var.upnp_value == "0"

    @pytest.mark.asyncio
    async def test_value_min_max(self) -> None:
        """Test min/max restrictions."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("Volume")

        assert state_var.min_value == 0
        assert state_var.max_value == 100
        assert state_var.step_value == 1

        state_var.value = 10
        assert state_var.value == 10

        try:
            state_var.value = -10
            assert False
        except UpnpValueError:
            pass

        try:
            state_var.value = 110
            assert False
        except UpnpValueError:
            pass

    @pytest.mark.asyncio
    async def test_value_min_max_validation_disable(self) -> None:
        """Test if min/max validations can be disabled."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("Volume")

        # min/max/step are set
        assert state_var.min_value == 0
        assert state_var.max_value == 100
        assert state_var.step_value == 1

        # min/max are not validated
        state_var.value = -10
        assert state_var.value == -10

        state_var.value = 110
        assert state_var.value == 110

    @pytest.mark.asyncio
    async def test_value_allowed_value(self) -> None:
        """Test handling allowed values."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("A_ARG_TYPE_Channel")

        assert state_var.allowed_values == {"Master"}
        assert state_var.normalized_allowed_values == {"master"}

        # should be ok
        state_var.value = "Master"
        assert state_var.value == "Master"

        try:
            state_var.value = "Left"
            assert False
        except UpnpValueError:
            pass

    @pytest.mark.asyncio
    async def test_value_upnp_value_error(self) -> None:
        """Test handling invalid values in response."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("Volume")

        # should be ok
        state_var.upnp_value = "50"
        assert state_var.value == 50

        # should set UpnpStateVariable.UPNP_VALUE_ERROR
        state_var.upnp_value = "abc"
        assert state_var.value is None
        assert state_var.value_unchecked is UpnpStateVariable.UPNP_VALUE_ERROR

    @pytest.mark.asyncio
    async def test_value_date_time(self) -> None:
        """Test parsing of datetime."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("SV1")

        # should be ok
        state_var.upnp_value = "1985-04-12T10:15:30"
        assert state_var.value == datetime(1985, 4, 12, 10, 15, 30)

    @pytest.mark.asyncio
    async def test_value_date_time_tz(self) -> None:
        """Test parsing of date_time with a timezone."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("SV2")
        assert state_var is not None

        # should be ok
        state_var.upnp_value = "1985-04-12T10:15:30+0400"
        assert state_var.value == datetime(1985, 4, 12, 10, 15, 30, tzinfo=timezone(timedelta(hours=4)))
        assert state_var.value.tzinfo is not None

    @pytest.mark.asyncio
    async def test_send_events(self) -> None:
        """Test if send_events is properly handled."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")

        state_var = service.state_variable("A_ARG_TYPE_InstanceID")  # old style
        assert state_var.send_events is False

        state_var = service.state_variable("A_ARG_TYPE_Channel")  # new style
        assert state_var.send_events is False

        state_var = service.state_variable("Volume")  # broken/none given
        assert state_var.send_events is False

        state_var = service.state_variable("LastChange")
        assert state_var.send_events is True

    @pytest.mark.asyncio
    async def test_big_ints(self) -> None:
        """Test state variable types i8 and ui8."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dms:1234/ContentDirectory_1.xml")] = HttpResponse(
            200,
            {},
            read_file("scpd_i8.xml"),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dms:1234/device.xml")
        assert device is not None

    @pytest.mark.asyncio
    async def test_parse_state_variable_datetime_invalid_case_non_strict(self) -> None:
        """Test that non-standard 'DateTime' is accepted in non-strict mode (issue #299)."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/RenderingControl_1.xml")] = HttpResponse(
            200,
            {},
            read_file("dlna/dmr/RenderingControl_1_invalid_datetime_case.xml"),
        )

        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        state_var = service.state_variable("SV1")

        state_var.upnp_value = "1985-04-12T10:15:30"
        assert state_var.value == datetime(1985, 4, 12, 10, 15, 30)

    @pytest.mark.asyncio
    async def test_parse_state_variable_datetime_invalid_case_strict(self) -> None:
        """Test that non-standard 'DateTime' fails in strict mode (issue #299)."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/RenderingControl_1.xml")] = HttpResponse(
            200,
            {},
            read_file("dlna/dmr/RenderingControl_1_invalid_datetime_case.xml"),
        )

        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError, match="Unsupported data type"):
            await factory.async_create_device("http://dlna_dmr:1234/device.xml")


class TestUpnpAction:
    """Tests for UpnpAction."""

    @pytest.mark.asyncio
    async def test_init(self) -> None:
        """Test Initializing a UpnpAction."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        assert action
        assert action.name == "GetVolume"

    @pytest.mark.asyncio
    async def test_valid_arguments(self) -> None:
        """Test validating arguments of an action."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("SetVolume")

        # all ok
        action.validate_arguments(InstanceID=0, Channel="Master", DesiredVolume=10)

        # invalid type for InstanceID
        try:
            action.validate_arguments(InstanceID="0", Channel="Master", DesiredVolume=10)
            assert False
        except UpnpValueError:
            pass

        # missing DesiredVolume
        try:
            action.validate_arguments(InstanceID="0", Channel="Master")
            assert False
        except UpnpValueError:
            pass

    @pytest.mark.asyncio
    async def test_format_request(self) -> None:
        """Test the request an action sends."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("SetVolume")

        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        request = action.create_request(InstanceID=0, Channel="Master", DesiredVolume=10)

        root = DET.fromstring(request.body)
        namespace = {"rc_service": service_type}
        assert root.find(".//rc_service:SetVolume", namespace) is not None
        assert root.find(".//DesiredVolume", namespace) is not None

    @pytest.mark.asyncio
    async def test_format_request_escape(self) -> None:
        """Test escaping the request an action sends."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
        action = service.action("SetAVTransportURI")

        service_type = "urn:schemas-upnp-org:service:AVTransport:1"
        metadata = "<item>test thing</item>"
        request = action.create_request(
            InstanceID=0,
            CurrentURI="http://example.org/file.mp3",
            CurrentURIMetaData=metadata,
        )

        root = DET.fromstring(request.body)
        namespace = {"avt_service": service_type}
        assert root.find(".//avt_service:SetAVTransportURI", namespace) is not None
        assert root.find(".//CurrentURIMetaData", namespace) is not None
        assert root.findtext(".//CurrentURIMetaData", None, namespace) == "<item>test thing</item>"

        current_uri_metadata_el = root.find(".//CurrentURIMetaData", namespace)
        assert current_uri_metadata_el is not None
        # This shouldn't have any children, due to its contents being escaped.
        assert current_uri_metadata_el.findall("./") == []

    @pytest.mark.asyncio
    async def test_parse_response(self) -> None:
        """Test calling an action and handling its response."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        response_body = read_file("dlna/dmr/action_GetVolume.xml")
        response = HttpResponse(200, {}, response_body)
        result = action.parse_response(service_type, response)
        assert result == {"CurrentVolume": 3}

    @pytest.mark.asyncio
    async def test_parse_response_empty(self) -> None:
        """Test calling an action and handling an empty XML response."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("SetVolume")

        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        response_body = read_file("dlna/dmr/action_SetVolume.xml")
        response = HttpResponse(200, {}, response_body)
        result = action.parse_response(service_type, response)
        assert result == {}

    @pytest.mark.asyncio
    async def test_parse_response_error(self) -> None:
        """Test calling and action and handling an invalid XML response."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        response_body = read_file("dlna/dmr/action_GetVolumeError.xml")
        response = HttpResponse(200, {}, response_body)
        with pytest.raises(UpnpActionError) as exc:
            action.parse_response(service_type, response)
        assert exc.value.error_code == UpnpActionErrorCode.INVALID_ARGS
        assert exc.value.error_desc == "Invalid Args"

    @pytest.mark.asyncio
    async def test_parse_response_escape(self) -> None:
        """Test calling an action and properly (not) escaping the response."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
        action = service.action("GetMediaInfo")

        service_type = "urn:schemas-upnp-org:service:AVTransport:1"
        response_body = read_file("dlna/dmr/action_GetMediaInfo.xml")
        response = HttpResponse(200, {}, response_body)
        result = action.parse_response(service_type, response)
        assert result == {
            "CurrentURI": "uri://1.mp3",
            "CurrentURIMetaData": "<DIDL-Lite "
            'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/" '
            'xmlns:sec="http://www.sec.co.kr/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
            'xmlns:xbmc="urn:schemas-xbmc-org:metadata-1-0/">'
            '<item id="" parentID="" refID="" restricted="1">'
            "<upnp:artist>A &amp; B &gt; C</upnp:artist>"
            "</item>"
            "</DIDL-Lite>",
            "MediaDuration": "00:00:01",
            "NextURI": "",
            "NextURIMetaData": "",
            "NrTracks": 1,
            "PlayMedium": "NONE",
            "RecordMedium": "NOT_IMPLEMENTED",
            "WriteStatus": "NOT_IMPLEMENTED",
        }

    @pytest.mark.asyncio
    async def test_parse_response_no_service_type_version(self) -> None:
        """Test calling and action and handling a response without service type number."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        response_body = read_file("dlna/dmr/action_GetVolumeInvalidServiceType.xml")
        response = HttpResponse(200, {}, response_body)
        try:
            action.parse_response(service_type, response)
            assert False
        except UpnpError:
            pass

    @pytest.mark.asyncio
    async def test_parse_response_no_service_type_version_2(self) -> None:
        """Test calling and action and handling a response without service type number."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:AVTransport:1")
        action = service.action("GetTransportInfo")

        service_type = "urn:schemas-upnp-org:service:AVTransport:1"
        response_body = read_file("dlna/dmr/action_GetTransportInfoInvalidServiceType.xml")
        response = HttpResponse(200, {}, response_body)
        try:
            action.parse_response(service_type, response)
            assert False
        except UpnpError:
            pass

    @pytest.mark.asyncio
    async def test_unknown_out_argument(self) -> None:
        """Test calling an action and handling an unknown out-argument."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        device_url = "http://dlna_dmr:1234/device.xml"
        service_type = "urn:schemas-upnp-org:service:RenderingControl:1"
        test_action = "GetVolume"

        factory = UpnpFactory(requester)
        device = await factory.async_create_device(device_url)
        service = device.service(service_type)
        action = service.action(test_action)

        response_body = read_file("dlna/dmr/action_GetVolumeExtraOutParameter.xml")
        response = HttpResponse(200, {}, response_body)
        try:
            action.parse_response(service_type, response)
            assert False
        except UpnpError:
            pass

        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device(device_url)
        service = device.service(service_type)
        action = service.action(test_action)

        try:
            action.parse_response(service_type, response)
        except UpnpError:
            assert False

    @pytest.mark.asyncio
    async def test_response_invalid_xml_namespaces(self) -> None:
        """Test parsing response with invalid XML namespaces."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        device_url = "http://igd:1234/device.xml"
        service_type = "urn:schemas-upnp-org:service:WANIPConnection:1"
        test_action = "DeletePortMapping"

        # Test strict mode.
        factory = UpnpFactory(requester)
        device = await factory.async_create_device(device_url)
        service = device.find_service(service_type)
        assert service is not None
        action = service.action(test_action)

        response_body = read_file("igd/action_WANPIPConnection_DeletePortMapping.xml")
        response = HttpResponse(200, {}, response_body)
        try:
            action.parse_response(service_type, response)
            assert False
        except UpnpError:
            pass

        # Test non-strict mode.
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device(device_url)
        service = device.find_service(service_type)
        assert service is not None
        action = service.action(test_action)

        try:
            action.parse_response(service_type, response)
        except UpnpError:
            assert False


class TestUpnpService:
    """Tests for UpnpService."""

    @pytest.mark.asyncio
    async def test_init(self) -> None:
        """Test initializing a UpnpService."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")

        base_url = "http://dlna_dmr:1234"
        assert service
        assert service.service_type == "urn:schemas-upnp-org:service:RenderingControl:1"
        assert service.control_url == base_url + "/upnp/control/RenderingControl1"
        assert service.event_sub_url == base_url + "/upnp/event/RenderingControl1"
        assert service.scpd_url == base_url + "/RenderingControl_1.xml"

    @pytest.mark.asyncio
    async def test_state_variables_actions(self) -> None:
        """Test eding a UpnpStateVariable."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")

        state_var = service.state_variable("Volume")
        assert state_var

        action = service.action("GetVolume")
        assert action

    @pytest.mark.asyncio
    async def test_call_action(self) -> None:
        """Test calling a UpnpAction."""
        responses: MutableMapping = {
            (
                "POST",
                "http://dlna_dmr:1234/upnp/control/RenderingControl1",
            ): HttpResponse(
                200,
                {},
                read_file("dlna/dmr/action_GetVolume.xml"),
            )
        }
        responses.update(RESPONSE_MAP)
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        result = await service.async_call_action(action, InstanceID=0, Channel="Master")
        assert result["CurrentVolume"] == 3

    @pytest.mark.asyncio
    async def test_call_action_request_timeout(self) -> None:
        """A per-call request_timeout ends up on the HTTP request, even through a pre-call hook."""
        responses: MutableMapping = {
            (
                "POST",
                "http://dlna_dmr:1234/upnp/control/RenderingControl1",
            ): HttpResponse(
                200,
                {},
                read_file("dlna/dmr/action_GetVolume.xml"),
            )
        }
        responses.update(RESPONSE_MAP)
        requester = UpnpRecordingTestRequester(responses)

        def rebuilding_hook(_action: Any, _args: Mapping[str, Any], request: HttpRequest) -> HttpRequest:
            """Rebuild the request like a hook that does not know about the timeout field."""
            return HttpRequest(request.method, request.url, request.headers, request.body)

        factory = UpnpFactory(requester, on_pre_call_action=rebuilding_hook)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        assert action.create_request(InstanceID=0, Channel="Master").timeout is None
        assert action.create_request(InstanceID=0, Channel="Master", request_timeout=12.5).timeout == 12.5

        result = await action.async_call(InstanceID=0, Channel="Master", request_timeout=12.5)
        assert result["CurrentVolume"] == 3
        assert requester.last_request("GetVolume").timeout == 12.5

        await action.async_call(InstanceID=0, Channel="Master")
        assert requester.last_request("GetVolume").timeout is None

    @pytest.mark.asyncio
    async def test_soap_fault_http_error(self) -> None:
        """Test an action response with HTTP error and SOAP fault raises exception."""
        responses: MutableMapping = {
            (
                "POST",
                "http://dlna_dmr:1234/upnp/control/RenderingControl1",
            ): HttpResponse(
                500,
                {},
                read_file("dlna/dmr/action_GetVolumeError.xml"),
            )
        }
        responses.update(RESPONSE_MAP)
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        with pytest.raises(UpnpActionResponseError) as exc:
            await service.async_call_action(action, InstanceID=0, Channel="Master")
        assert exc.value.error_code == UpnpActionErrorCode.INVALID_ARGS
        assert exc.value.error_desc == "Invalid Args"
        assert exc.value.status == 500

    @pytest.mark.asyncio
    async def test_http_error(self) -> None:
        """Test an action response with HTTP error and blank body raises exception."""
        responses: MutableMapping = {
            (
                "POST",
                "http://dlna_dmr:1234/upnp/control/RenderingControl1",
            ): HttpResponse(
                500,
                {},
                "",
            )
        }
        responses.update(RESPONSE_MAP)
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        with pytest.raises(UpnpResponseError) as exc:
            await service.async_call_action(action, InstanceID=0, Channel="Master")
        assert exc.value.status == 500

    @pytest.mark.asyncio
    async def test_soap_fault_http_ok(self) -> None:
        """Test an action response with HTTP OK but SOAP fault raises exception."""
        responses: MutableMapping = {
            (
                "POST",
                "http://dlna_dmr:1234/upnp/control/RenderingControl1",
            ): HttpResponse(
                200,
                {},
                read_file("dlna/dmr/action_GetVolumeError.xml"),
            )
        }
        responses.update(RESPONSE_MAP)
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        service = device.service("urn:schemas-upnp-org:service:RenderingControl:1")
        action = service.action("GetVolume")

        with pytest.raises(UpnpActionError) as exc:
            await service.async_call_action(action, InstanceID=0, Channel="Master")
        assert exc.value.error_code == UpnpActionErrorCode.INVALID_ARGS
        assert exc.value.error_desc == "Invalid Args"

    @pytest.mark.parametrize(
        "rc_doc",
        [
            "dlna/dmr/RenderingControl_1_bad_namespace.xml",  # Bad namespace
            "dlna/dmr/RenderingControl_1_bad_root_tag.xml",  # Wrong root tag
            "dlna/dmr/RenderingControl_1_missing_state_table.xml",  # Missing state table
        ],
    )
    @pytest.mark.asyncio
    async def test_bad_scpd_strict(self, rc_doc: str) -> None:
        """Test handling of bad service descriptions in strict mode."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/RenderingControl_1.xml")] = HttpResponse(
            200,
            {},
            read_file(rc_doc),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester)
        with pytest.raises(UpnpXmlContentError):
            await factory.async_create_device("http://dlna_dmr:1234/device.xml")

    @pytest.mark.parametrize(
        "rc_doc",
        [
            "dlna/dmr/RenderingControl_1_bad_namespace.xml",  # Bad namespace
            "dlna/dmr/RenderingControl_1_bad_root_tag.xml",  # Wrong root tag
            "dlna/dmr/RenderingControl_1_missing_state_table.xml",  # Missing state table
        ],
    )
    @pytest.mark.asyncio
    async def test_bad_scpd_non_strict_fails(self, rc_doc: str) -> None:
        """Test bad SCPD in non-strict mode."""
        responses = dict(RESPONSE_MAP)
        responses[("GET", "http://dlna_dmr:1234/RenderingControl_1.xml")] = HttpResponse(
            200,
            {},
            read_file(rc_doc),
        )
        requester = UpnpTestRequester(responses)
        factory = UpnpFactory(requester, non_strict=True)
        device = await factory.async_create_device("http://dlna_dmr:1234/device.xml")
        # Known good service
        assert device.services["urn:schemas-upnp-org:service:AVTransport:1"]
        # Bad service will also exist, to some extent
        assert device.services["urn:schemas-upnp-org:service:RenderingControl:1"]


class TestServiceUrlSsrf:
    """Tests that absolute service URLs to a foreign host are rejected (SSRF).

    Per UDA 1.1/2.0, SCPDURL/controlURL/eventSubURL must be relative to the
    device description URL. An absolute URL to a different host is treated as a
    potential SSRF vector.
    """

    DEVICE_URL = "http://192.168.1.50:1234/device.xml"
    SCPD_XML = (
        '<?xml version="1.0"?>'
        '<scpd xmlns="urn:schemas-upnp-org:service-1-0">'
        "<specVersion><major>1</major><minor>0</minor></specVersion>"
        "<actionList/><serviceStateTable/></scpd>"
    )

    def _device_xml(
        self,
        *,
        control_url: str = "/svc/control",
        scpd_url: str = "/svc.xml",
        event_sub_url: str = "/svc/event",
    ) -> str:
        """Build a single-service device description."""
        return (
            '<?xml version="1.0"?>'
            '<root xmlns="urn:schemas-upnp-org:device-1-0">'
            "<specVersion><major>1</major><minor>0</minor></specVersion>"
            "<device>"
            "<deviceType>urn:schemas-upnp-org:device:Foo:1</deviceType>"
            "<friendlyName>Foo</friendlyName>"
            "<UDN>uuid:00000000-0000-0000-0000-0000000000aa</UDN>"
            "<serviceList><service>"
            "<serviceType>urn:schemas-upnp-org:service:Bar:1</serviceType>"
            "<serviceId>urn:upnp-org:serviceId:Bar</serviceId>"
            f"<SCPDURL>{scpd_url}</SCPDURL>"
            f"<controlURL>{control_url}</controlURL>"
            f"<eventSubURL>{event_sub_url}</eventSubURL>"
            "</service></serviceList>"
            "</device></root>"
        )

    @pytest.mark.asyncio
    async def test_foreign_host_control_url_raises_in_strict_mode(self) -> None:
        """A controlURL pointing at another host raises in strict mode."""
        xml = self._device_xml(control_url="http://169.254.169.254/latest/meta-data/")
        requester = UpnpTestRequester({("GET", self.DEVICE_URL): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(self.DEVICE_URL)

    @pytest.mark.asyncio
    async def test_foreign_host_control_url_skipped_in_non_strict_mode(self) -> None:
        """A controlURL pointing at another host is skipped (not fetched) in non-strict mode."""
        xml = self._device_xml(control_url="http://169.254.169.254/latest/meta-data/")
        # No response registered for the foreign host: if it were requested, it would KeyError.
        requester = UpnpTestRequester({("GET", self.DEVICE_URL): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(self.DEVICE_URL)

        assert device.services == {}

    @pytest.mark.asyncio
    async def test_malformed_control_url_raises_upnp_error_not_value_error(self) -> None:
        """A malformed service URL fails closed as UpnpError, not an unhandled ValueError."""
        xml = self._device_xml(control_url="http://[::1")  # unbalanced IPv6 bracket
        requester = UpnpTestRequester({("GET", self.DEVICE_URL): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(self.DEVICE_URL)

    @pytest.mark.asyncio
    async def test_malformed_control_url_skipped_in_non_strict_mode(self) -> None:
        """A malformed service URL is skipped (not raised) in non-strict mode."""
        xml = self._device_xml(control_url="http://[::1")  # unbalanced IPv6 bracket
        requester = UpnpTestRequester({("GET", self.DEVICE_URL): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(self.DEVICE_URL)

        assert device.services == {}

    @pytest.mark.asyncio
    async def test_foreign_host_scpd_url_raises_in_strict_mode(self) -> None:
        """An SCPDURL pointing at another host raises before being fetched."""
        xml = self._device_xml(scpd_url="http://127.0.0.1:8123/api/states")
        requester = UpnpTestRequester({("GET", self.DEVICE_URL): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(self.DEVICE_URL)

    @pytest.mark.asyncio
    async def test_absolute_same_host_urls_allowed(self) -> None:
        """Absolute URLs to the device's own host are allowed (spec-compliant resolution)."""
        xml = self._device_xml(
            scpd_url="http://192.168.1.50:1234/svc.xml",
            control_url="http://192.168.1.50:1234/svc/control",
            event_sub_url="http://192.168.1.50:1234/svc/event",
        )
        requester = UpnpTestRequester(
            {
                ("GET", self.DEVICE_URL): HttpResponse(200, {}, xml),
                ("GET", "http://192.168.1.50:1234/svc.xml"): HttpResponse(200, {}, self.SCPD_XML),
            }
        )
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(self.DEVICE_URL)

        service = device.service("urn:schemas-upnp-org:service:Bar:1")
        assert service.control_url == "http://192.168.1.50:1234/svc/control"
        assert service.event_sub_url == "http://192.168.1.50:1234/svc/event"

    @pytest.mark.asyncio
    async def test_relative_urls_allowed(self) -> None:
        """Ordinary relative service URLs resolve against the device URL and are allowed."""
        xml = self._device_xml()
        requester = UpnpTestRequester(
            {
                ("GET", self.DEVICE_URL): HttpResponse(200, {}, xml),
                ("GET", "http://192.168.1.50:1234/svc.xml"): HttpResponse(200, {}, self.SCPD_XML),
            }
        )
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(self.DEVICE_URL)

        service = device.service("urn:schemas-upnp-org:service:Bar:1")
        assert service.control_url == "http://192.168.1.50:1234/svc/control"

    @pytest.mark.asyncio
    async def test_absolute_same_host_different_port_allowed(self) -> None:
        """An absolute URL to the device's host on a different port is allowed.

        The SSRF boundary is the host: a different port on the device's own host
        is the device talking to itself, not a cross-host request. Some devices
        legitimately serve control/eventing on a different port than the device
        description, so the host-only check intentionally permits this.
        """
        xml = self._device_xml(
            scpd_url="http://192.168.1.50:1234/svc.xml",
            control_url="http://192.168.1.50:8080/svc/control",
            event_sub_url="http://192.168.1.50:8080/svc/event",
        )
        requester = UpnpTestRequester(
            {
                ("GET", self.DEVICE_URL): HttpResponse(200, {}, xml),
                ("GET", "http://192.168.1.50:1234/svc.xml"): HttpResponse(200, {}, self.SCPD_XML),
            }
        )
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(self.DEVICE_URL)

        service = device.service("urn:schemas-upnp-org:service:Bar:1")
        assert service.control_url == "http://192.168.1.50:8080/svc/control"

    @pytest.mark.asyncio
    async def test_ipv6_link_local_zone_id_mismatch_allowed(self) -> None:
        """Absolute service URLs without a zone ID match a device URL that has one.

        SSDP discovery adds zone IDs to link-local IPv6 device URLs, but
        devices typically omit them from service URLs in their XML. The SSRF
        host comparison must strip zone IDs so these are not falsely rejected.
        """
        device_url = "http://[fe80::218:ddff:fe0a:517d%252]:80/dms/device.xml"
        xml = self._device_xml(
            scpd_url="http://[fe80::218:ddff:fe0a:517d]:80/svc.xml",
            control_url="http://[fe80::218:ddff:fe0a:517d]:80/dms/control",
            event_sub_url="http://[fe80::218:ddff:fe0a:517d]:80/dms/event",
        )
        requester = UpnpTestRequester(
            {
                ("GET", device_url): HttpResponse(200, {}, xml),
                (
                    "GET",
                    "http://[fe80::218:ddff:fe0a:517d]:80/svc.xml",
                ): HttpResponse(200, {}, self.SCPD_XML),
            }
        )
        factory = UpnpFactory(requester, non_strict=True)

        device = await factory.async_create_device(device_url)

        service = device.service("urn:schemas-upnp-org:service:Bar:1")
        assert service.control_url == "http://[fe80::218:ddff:fe0a:517d]:80/dms/control"

    @pytest.mark.asyncio
    async def test_ipv6_different_zone_ids_rejected_in_strict_mode(self) -> None:
        """Service URLs with a different zone ID than the device URL are rejected."""
        device_url = "http://[fe80::1%251]:80/device.xml"
        xml = self._device_xml(
            control_url="http://[fe80::1%252]:80/svc/control",
        )
        requester = UpnpTestRequester({("GET", device_url): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(device_url)

    @pytest.mark.asyncio
    async def test_ipv6_service_introduces_zone_rejected(self) -> None:
        """A service URL that adds a zone ID absent from the device URL is rejected."""
        device_url = "http://[fe80::1]:80/device.xml"
        xml = self._device_xml(
            control_url="http://[fe80::1%252]:80/svc/control",
        )
        requester = UpnpTestRequester({("GET", device_url): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(device_url)

    @pytest.mark.asyncio
    async def test_ipv6_different_addresses_with_zones_rejected(self) -> None:
        """Different IPv6 addresses are rejected even when both carry zone IDs."""
        device_url = "http://[fe80::1%251]:80/device.xml"
        xml = self._device_xml(
            control_url="http://[fe80::2%251]:80/svc/control",
        )
        requester = UpnpTestRequester({("GET", device_url): HttpResponse(200, {}, xml)})
        factory = UpnpFactory(requester)

        with pytest.raises(UpnpError):
            await factory.async_create_device(device_url)


ENTITY_XML = '<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'


class TestForbiddenXml:
    """Tests for XML which defusedxml refuses to parse, such as entity declarations."""

    @pytest.mark.parametrize("non_strict", [False, True])
    async def test_device_description(self, non_strict: bool) -> None:
        """A forbidden device description is a UpnpXmlContentError."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        requester.response_map[("GET", "http://dlna_dmr:1234/device.xml")] = HttpResponse(200, {}, ENTITY_XML)
        with pytest.raises(UpnpXmlContentError):
            await UpnpFactory(requester, non_strict=non_strict).async_create_device("http://dlna_dmr:1234/device.xml")

    async def test_service_description(self) -> None:
        """A forbidden service description is an error when strict, else the service is empty."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        scpd_key = ("GET", "http://dlna_dmr:1234/RenderingControl_1.xml")
        requester.response_map[scpd_key] = HttpResponse(200, {}, ENTITY_XML)
        with pytest.raises(UpnpXmlContentError):
            await UpnpFactory(requester).async_create_device("http://dlna_dmr:1234/device.xml")

        device = await UpnpFactory(requester, non_strict=True).async_create_device("http://dlna_dmr:1234/device.xml")
        assert not device.service("urn:schemas-upnp-org:service:RenderingControl:1").actions

    @pytest.mark.parametrize("non_strict", [False, True])
    @pytest.mark.parametrize(
        ("status", "body", "expected"),
        [
            (200, ENTITY_XML, UpnpXmlContentError),
            # Not well-formed due to the unbound prefix, which is retried without namespaces if non-strict.
            (200, "<x:a/>", UpnpError),
            (500, ENTITY_XML, UpnpResponseError),
        ],
    )
    async def test_action_response(self, status: int, body: str, expected: type[UpnpError], non_strict: bool) -> None:
        """A forbidden action response is a UpnpError."""
        requester = UpnpTestRequester(RESPONSE_MAP)
        device = await UpnpFactory(requester, non_strict=non_strict).async_create_device(
            "http://dlna_dmr:1234/device.xml"
        )
        requester.response_map[("POST", "http://dlna_dmr:1234/upnp/control/RenderingControl1")] = HttpResponse(
            status, {}, body
        )
        action = device.service("urn:schemas-upnp-org:service:RenderingControl:1").action("GetVolume")
        with pytest.raises(expected):
            await action.async_call(InstanceID=0, Channel="Master")
