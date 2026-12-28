"""WebSocket transport for the existing native WR3D relay; no game assets.

Render terminates public WSS at its managed TLS proxy. Local WS is for emulator
tests only. Room protocol, ownership checks and bounded queues live in relay.py.
"""
import argparse
import asyncio
from http import HTTPStatus
import json
import logging
import os
import ssl

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from relay import Relay, Invalid, MAX_FRAME


class WebSocketReader:
    def __init__(self, connection):
        self.connection = connection
        self.buffer = bytearray()

    async def readexactly(self, size):
        while len(self.buffer) < size:
            try:
                data = await self.connection.recv()
            except ConnectionClosed:
                raise asyncio.IncompleteReadError(bytes(self.buffer), size) from None
            if not isinstance(data, bytes) or not data:
                raise Invalid("Expected a nonempty binary WebSocket message")
            if len(self.buffer) + len(data) > MAX_FRAME + 4:
                raise Invalid("WebSocket buffer limit")
            self.buffer.extend(data)
        result = bytes(self.buffer[:size])
        del self.buffer[:size]
        return result


class WebSocketWriter:
    def __init__(self, connection):
        self.connection = connection
        self.pending = None
        self.closing = None

    def get_extra_info(self, key):
        return self.connection.remote_address if key == "peername" else None

    def write(self, data):
        if self.pending is not None:
            raise RuntimeError("Previous WebSocket write wasn't drained")
        self.pending = data

    async def drain(self):
        data, self.pending = self.pending, None
        try:
            await self.connection.send(data)
        except ConnectionClosed as error:
            raise ConnectionError("WebSocket closed") from error

    def close(self):
        if self.closing is None:
            self.closing = asyncio.create_task(self.connection.close())

    async def wait_closed(self):
        await self.connection.wait_closed()


def health(connection, request):
    if request.path in ("/", "/health"):
        return connection.respond(HTTPStatus.OK, "WR3D native multiplayer relay ready\n")
    if request.path != "/play":
        return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
    return None


def websocket_server(relay, host, port, **options):
    async def handle(connection):
        await relay.connect(WebSocketReader(connection), WebSocketWriter(connection))
    return serve(handle, host, port, process_request=health,
                 compression=None, max_size=MAX_FRAME + 4, max_queue=2,
                 write_limit=32768, ping_interval=20, ping_timeout=20,
                 close_timeout=2, open_timeout=10, server_header=None, **options)


async def main(args):
    context = None
    if args.cert and args.key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key)
    elif args.host not in ("127.0.0.1", "::1") and not (
            args.behind_render_proxy and os.environ.get("RENDER") == "true"):
        raise SystemExit("Public WSS requires TLS or the Render managed TLS proxy.")
    log_file = open(args.diagnostics, "a", buffering=1) if args.diagnostics else None
    def diagnostic(value):
        log_file.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")
    relay = Relay(max_peers=24, max_rooms=4,
                  diagnostics=diagnostic if log_file else None)
    async with websocket_server(relay, args.host, args.port, ssl=context):
        logging.info("WR3D WebSocket listener ready on %s:%s/play", args.host, args.port)
        await asyncio.Future()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "31761")))
    parser.add_argument("--behind-render-proxy", action="store_true")
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--diagnostics", help="Local opt-in emulator diagnostics; never set in production")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
