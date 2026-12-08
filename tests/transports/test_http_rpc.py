import logging
from typing import cast
from unittest.mock import Mock

import pytest
from quart.datastructures import Headers
from quart_trio import QuartTrio
from quart_trio.testing.connections import TestHTTPConnection as QuartTestHTTPConnection
from trio import open_memory_channel
from werkzeug.datastructures import MultiDict

from vumi2.messages import EventType, Message, MessageType, TransportType
from vumi2.transports import HttpRpcTransport
from vumi2.transports.httprpc.http_rpc import HttpRpcConfig, Request, Response


@pytest.fixture
def diagnostic_headers():
    return {
        "Content-Type": "text/plain",
        "Cache-Control": "no-store,no-cache",
        "Pragma": "no-cache",
        "X-Request-Id": "2fd58565-85aa-4046-a3ed-ed5d302e3974",
        "X-Forwarded-Proto": "https",
        "X-Envoy-Expected-Rq-Timeout-Ms": "15000",
        "X-Request-Start": "t=1796643528.849",
    }


@pytest.fixture
def credential_headers(diagnostic_headers):
    return Headers(
        [
            ("Authorization", "Bearer first-canary"),
            ("aUtHoRiZaTiOn", "Bearer second-canary"),
            ("Proxy-Authorization", "Basic proxy-canary"),
            ("Cookie", "session=cookie-canary"),
            ("Set-Cookie", "session=response-canary"),
            ("X-Api-Key", "api-key-canary"),
            ("X-Turn-Hook-Signature", "signature-canary"),
            ("X-Custom-Credential", "custom-canary"),
            ("Remote-Addr", "192.0.2.1"),
            ("X-Forwarded-For", "192.0.2.2"),
            ("X-Envoy-External-Address", "192.0.2.3"),
            *diagnostic_headers.items(),
        ]
    )


@pytest.mark.parametrize("response", [False, True])
def test_header_representations_redact_credentials(
    credential_headers, diagnostic_headers, response
):
    original = list(credential_headers)
    if response:
        obj = Response("body", 200, dict(credential_headers))
    else:
        obj = Request("GET", credential_headers, MultiDict(), "body")

    rendered = repr(obj)
    for name, value in credential_headers:
        if name in diagnostic_headers:
            assert value in rendered
        else:
            assert value not in rendered
            assert name in rendered
    assert "[REDACTED]" in rendered
    assert list(credential_headers) == original


@pytest.mark.parametrize("timeout", [False, True])
async def test_http_header_logs_redact_credentials(
    nursery,
    monkeypatch,
    autojump_clock,
    caplog,
    credential_headers,
    diagnostic_headers,
    timeout,
):
    # Exercise the HTTP methods directly without a broker or a listening server.
    transport = HttpRpcTransport(nursery, Mock(), HttpRpcConfig(request_timeout=1))
    transport.requests = {}
    transport.results = {}
    response_headers = {
        "Set-Cookie": "session=outbound-cookie-canary",
        "X-Custom-Credential": "outbound-custom-canary",
        "Content-Type": "text/plain",
    }

    async def handle_inbound(message_id, r):
        assert r.headers.getlist("Authorization") == [
            "Bearer first-canary",
            "Bearer second-canary",
        ]
        if not timeout:
            transport.finish_request(message_id, "body", headers=response_headers)

    monkeypatch.setattr(transport, "handle_raw_inbound_message", handle_inbound)
    caplog.set_level(logging.DEBUG, logger="vumi2.transports.httprpc.http_rpc")
    app = QuartTrio(__name__)
    context = app.test_request_context("/http_rpc", headers=credential_headers.copy())
    async with context:  # ty: ignore[invalid-context-manager]
        result = await transport.inbound_request()

    assert "Received request" in caplog.text
    for value in diagnostic_headers.values():
        assert value in caplog.text
    assert "[REDACTED]" in caplog.text
    for name, value in credential_headers:
        if name not in diagnostic_headers:
            assert value not in caplog.text
    assert "outbound-cookie-canary" not in caplog.text
    assert "outbound-custom-canary" not in caplog.text
    if timeout:
        assert "Timing out request" in caplog.text
        assert result == ("", 504, {})
    else:
        assert "Finishing request" in caplog.text
        assert result == ("body", 200, response_headers)
        assert result[2] is response_headers
    assert transport.requests == {}
    assert transport.results == {}


def msg_ch_pair(bufsize: int):
    return open_memory_channel[MessageType](bufsize)


class OkTransport(HttpRpcTransport):
    async def handle_raw_inbound_message(self, message_id, r):
        await self.connector.publish_inbound(
            Message(
                to_addr="",
                from_addr="",
                transport_name="test",
                transport_type=TransportType.HTTP_API,
                message_id=message_id,
            )
        )


@pytest.fixture
async def transport(worker_factory):
    config = {"http_bind": "localhost", "request_timeout": 5}
    async with worker_factory.with_cleanup(OkTransport, config) as transport:
        await transport.setup()
        yield transport


@pytest.fixture
async def ri_http_rpc(connector_factory):
    # connector_factory handles the necessary cleanup.
    return await connector_factory.setup_ri("http_rpc")


async def test_inbound(transport: OkTransport, ri_http_rpc):
    client = transport.http.app.test_client()
    async with client.request(path="/http_rpc") as connection:  # type: ignore (type confusion)
        await connection.send_complete()
        inbound = await ri_http_rpc.consume_inbound()
        reply = inbound.reply("test")
        await ri_http_rpc.publish_outbound(reply)
        response = await connection.receive()
        assert response == b"test"

    event = await ri_http_rpc.consume_event()
    assert event.event_type == EventType.ACK
    assert event.user_message_id == reply.message_id
    assert event.sent_message_id == reply.message_id


async def test_missing_fields_nack(transport: OkTransport, ri_http_rpc):
    outbound = Message(
        to_addr="",
        from_addr="",
        transport_name="",
        transport_type=TransportType.HTTP_API,
    )
    await ri_http_rpc.publish_outbound(outbound)

    event = await ri_http_rpc.consume_event()
    assert event.event_type == EventType.NACK
    assert event.user_message_id == outbound.message_id
    assert event.sent_message_id == outbound.message_id
    assert event.nack_reason == "Missing fields: in_reply_to, content"


async def test_missing_request_nack(transport: OkTransport, ri_http_rpc):
    outbound = Message(
        to_addr="",
        from_addr="",
        transport_name="",
        transport_type=TransportType.HTTP_API,
        in_reply_to="invalid",
        content="test",
    )
    await ri_http_rpc.publish_outbound(outbound)

    event = await ri_http_rpc.consume_event()
    assert event.event_type == EventType.NACK
    assert event.user_message_id == outbound.message_id
    assert event.sent_message_id == outbound.message_id
    assert event.nack_reason == "No matching request"


async def test_timeout(transport: OkTransport, mock_clock, ri_http_rpc):
    client = transport.http.app.test_client()
    async with client.request(path="/http_rpc") as connection:  # type: ignore (type confusion)
        await connection.send_complete()
        await ri_http_rpc.consume_inbound()
        mock_clock.jump(transport.config.request_timeout)
        response = await connection.as_response()
        assert response.status_code == 504
    assert transport.requests == {}
    assert transport.results == {}


async def test_client_disconnect(transport: OkTransport, ri_http_rpc):
    """
    Transport should clean up so that we don't have memory leaks
    """
    client = transport.http.app.test_client()
    async with client.request(path="/http_rpc") as connection:  # type: ignore (type confusion)
        # cast to get access to _client_send private method
        connection = cast(QuartTestHTTPConnection, connection)
        await connection.send_complete()
        await ri_http_rpc.consume_inbound()
        await connection.disconnect()
        # It seems like the test client doesn't clean this up properly
        await connection._client_send.aclose()

    assert transport.requests == {}
    assert transport.results == {}
