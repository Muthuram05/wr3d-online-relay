"""WR3D native-state room relay. Python 3.11+, standard library only.

The host simulates gameplay; this service relays inputs/state, never video.
Wire: uint32 big-endian length, uint8 kind, payload. See PROTOCOL.md.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import logging
import secrets
import signal
import socket
import ssl
import struct
import time

CONTROL, INPUT, SNAPSHOT = 1, 2, 3
BUILD = "wr3d-native-4"
MAX_FRAME = 524288
LOG = logging.getLogger("wr3d")


def frame(kind, payload):
    return struct.pack("!IB", len(payload) + 1, kind) + payload


def control(value):
    return frame(CONTROL, json.dumps(value, separators=(",", ":"), allow_nan=False).encode())


def integer(value, low, high):
    return type(value) is int and low <= value <= high


class Invalid(Exception):
    pass


@dataclass(eq=False)
class Peer:
    writer: asyncio.StreamWriter
    ip: str
    room: Room | None = None
    slot: int = -1
    name: str = "Player"
    ready: bool = False
    choice: int = 0
    sequence: int = -1
    queue: deque = field(default_factory=deque)
    latest: bytes | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    closed: bool = False
    tokens: float = 120
    token_at: float = field(default_factory=time.monotonic)

    def send(self, data, latest=False):
        if self.closed:
            return
        if latest:
            self.latest = data
        else:
            if len(self.queue) >= 96:
                self.close()
                return
            self.queue.append(data)
        self.wake.set()

    def close(self):
        self.closed = True
        self.writer.close()
        self.wake.set()

    def rate_check(self):
        now = time.monotonic()
        self.tokens = min(120, self.tokens + (now - self.token_at) * 90)
        self.token_at = now
        if self.tokens < 1:
            raise Invalid("Too many messages")
        self.tokens -= 1

    async def pump(self):
        while not self.closed:
            await self.wake.wait()
            self.wake.clear()
            while self.queue or self.latest:
                if self.queue:
                    data = self.queue.popleft()
                else:
                    data, self.latest = self.latest, None
                self.writer.write(data)
                await asyncio.wait_for(self.writer.drain(), 5)


@dataclass
class Room:
    code: str
    capacity: int
    peers: dict = field(default_factory=dict)
    epoch: int = 0
    recipe: dict | None = None
    roster: list = field(default_factory=list)
    running: bool = False
    sequence: int = -1

    def broadcast(self, message, except_peer=None):
        data = control(message)
        for peer in list(self.peers.values()):
            if peer is not except_peer:
                peer.send(data)

    def state(self):
        self.broadcast({"op": "room", "room": self.code, "capacity": self.capacity,
                        "epoch": self.epoch, "running": self.running,
                        "members": [{"id": p.slot, "name": p.name,
                                     "wrestler": p.choice, "ready": p.ready}
                                    for p in self.peers.values()]})


class Relay:
    def __init__(self, max_peers=300, max_rooms=50, per_ip=12, diagnostics=None):
        self.peers = set()
        self.rooms = {}
        self.max_peers, self.max_rooms, self.per_ip = max_peers, max_rooms, per_ip
        self.diagnostics = diagnostics

    async def connect(self, reader, writer):
        ip = writer.get_extra_info("peername")[0]
        if len(self.peers) >= self.max_peers or sum(p.ip == ip for p in self.peers) >= self.per_ip:
            writer.close()
            await writer.wait_closed()
            return
        sock = writer.get_extra_info("socket")
        if sock:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        peer = Peer(writer, ip)
        self.peers.add(peer)
        sender = asyncio.create_task(peer.pump())
        sender.add_done_callback(lambda task: peer.close())
        try:
            while not peer.closed:
                header = await asyncio.wait_for(reader.readexactly(4), 30 if peer.room else 10)
                length = struct.unpack("!I", header)[0]
                if not 1 <= length <= MAX_FRAME:
                    raise Invalid("Invalid message size")
                data = await asyncio.wait_for(reader.readexactly(length), 10)
                peer.rate_check()
                self.receive(peer, data[0], data[1:])
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except (Invalid, ValueError, UnicodeError, struct.error, RecursionError) as error:
            LOG.info("Rejected connection: %s", error)
        finally:
            self.leave(peer)
            peer.close()
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            self.peers.discard(peer)
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except (ConnectionError, asyncio.TimeoutError):
                pass

    def receive(self, peer, kind, data):
        if kind == CONTROL:
            if len(data) > 262144:
                raise Invalid("Control message too large")
            msg = json.loads(data, parse_constant=lambda value: (_ for _ in ()).throw(Invalid("Non-finite JSON")))
            if not isinstance(msg, dict):
                raise Invalid("Expected an object")
            self.command(peer, msg)
            return
        room = peer.room
        if room is None or not room.running:
            raise Invalid("Match is not running")
        if kind == INPUT:
            if len(data) != 14:
                raise Invalid("Invalid input")
            epoch, sequence, mask, angle = struct.unpack("!IIHf", data)
            if epoch != room.epoch or not 0 <= mask <= 1023 or not -360 <= angle <= 360:
                raise Invalid("Invalid input values")
            if sequence <= peer.sequence:
                return
            peer.sequence = sequence
            if peer.slot != 0:
                room.peers[0].send(frame(INPUT, bytes([peer.slot]) + data))
        elif kind == SNAPSHOT:
            if peer.slot != 0 or len(data) < 9:
                raise Invalid("Only the host may publish state")
            epoch, sequence = struct.unpack_from("!II", data)
            if epoch != room.epoch:
                raise Invalid("Stale match")
            if sequence <= room.sequence:
                return
            room.sequence = sequence
            for other in room.peers.values():
                if other is not peer:
                    other.send(frame(SNAPSHOT, data), latest=True)
        else:
            raise Invalid("Unknown message kind")

    def command(self, peer, msg):
        op = msg.get("op")
        if op == "ping":
            peer.send(control({"op": "pong", "time": msg.get("time", 0)}))
            return
        if op in ("create", "join"):
            if peer.room is not None or msg.get("build") != BUILD:
                raise Invalid("Incompatible build or already in a room")
            name = msg.get("name", "Player")
            if not isinstance(name, str) or not 1 <= len(name) <= 32 or any(ord(c) < 32 for c in name):
                raise Invalid("Invalid player name")
            if op == "create":
                capacity = msg.get("capacity", 2)
                if not integer(capacity, 2, 6) or len(self.rooms) >= self.max_rooms:
                    raise Invalid("Room limit")
                code = ""
                while not code or code in self.rooms:
                    code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
                room = Room(code, capacity)
                self.rooms[code] = room
                slot = 0
            else:
                code = msg.get("room")
                if not isinstance(code, str):
                    raise Invalid("Invalid room code")
                room = self.rooms.get(code.upper())
                if not room or room.running or len(room.peers) >= room.capacity:
                    peer.send(control({"op": "error", "message": "Room unavailable, full or already playing"}))
                    return
                slot = next(i for i in range(room.capacity) if i not in room.peers)
            peer.room, peer.slot, peer.name = room, slot, name
            room.peers[slot] = peer
            peer.send(control({"op": "welcome", "id": slot, "room": room.code, "build": BUILD,
                               "diagnostics": self.diagnostics is not None}))
            if room.recipe is not None:
                peer.send(control({"op": "prepare", "epoch": room.epoch, "recipe": room.recipe, "roster": room.roster}))
            room.state()
            return
        room = peer.room
        if room is None:
            raise Invalid("Join a room first")
        if op == "diagnostic":
            if self.diagnostics is not None:
                self.diagnostics({"at": time.time(), "room": room.code, "id": peer.slot, "data": msg})
            return
        if op == "prepare":
            if peer.slot != 0 or room.running:
                raise Invalid("Only the host prepares an idle match")
            recipe, roster = msg.get("recipe"), msg.get("roster")
            if not isinstance(recipe, dict) or not isinstance(roster, list) or not 2 <= len(roster) <= 100:
                raise Invalid("Invalid match recipe")
            seen = set()
            for row in roster:
                if not isinstance(row, dict) or not integer(row.get("slot"), 1, 100) or row["slot"] in seen or not isinstance(row.get("name"), str) or len(row["name"]) > 60 or not integer(row.get("team"), -100, 100):
                    raise Invalid("Invalid roster")
                seen.add(row["slot"])
            room.epoch += 1
            room.recipe, room.roster, room.sequence = recipe, roster, -1
            for p in room.peers.values():
                p.ready, p.choice, p.sequence, p.latest = False, 0, -1, None
            room.broadcast({"op": "prepare", "epoch": room.epoch, "recipe": recipe, "roster": roster})
        elif op in ("ready", "select"):
            if msg.get("epoch") != room.epoch or room.recipe is None or room.running:
                raise Invalid("Wrong match phase")
            if op == "ready":
                peer.ready = True
            else:
                choice = msg.get("wrestler")
                if not integer(choice, 1, 100) or choice not in {r["slot"] for r in room.roster}:
                    raise Invalid("Unknown wrestler")
                if any(p is not peer and p.choice == choice for p in room.peers.values()):
                    peer.send(control({"op": "error", "message": "That wrestler is already selected"}))
                    return
                peer.choice = choice
        elif op == "start":
            if peer.slot != 0 or room.running or room.recipe is None:
                raise Invalid("Only the host starts a prepared match")
            if len(room.peers) < 2 or not all(p.ready and p.choice for p in room.peers.values()):
                peer.send(control({"op": "error", "message": "Wait for everyone to load and select a wrestler"}))
                return
            room.running = True
            room.broadcast({"op": "start", "epoch": room.epoch})
        elif op == "finish":
            if peer.slot != 0 or not room.running or msg.get("epoch") != room.epoch:
                raise Invalid("Only the host finishes the current match")
            winner, minutes, seconds = msg.get("winner"), msg.get("minutes"), msg.get("seconds")
            names = {row["slot"]: row["name"] for row in room.roster}
            if not integer(winner, 0, 100) or (winner and winner not in names) or not integer(minutes, 0, 999) or not integer(seconds, 0, 59):
                raise Invalid("Invalid match result")
            result = {"op": "finished", "epoch": room.epoch, "winner": winner,
                      "name": names.get(winner, ""), "minutes": minutes, "seconds": seconds}
            self.reset_match(room)
            room.broadcast(result)
        elif op == "stop":
            if peer.slot != 0:
                raise Invalid("Only the host ends the match")
            self.stop(room, "Host ended the match")
        elif op == "pause":
            if not room.running:
                raise Invalid("Match is not running")
            room.peers[0].send(control({"op": "pause", "id": peer.slot}))
            return
        elif op == "leave":
            self.leave(peer)
            peer.close()
            return
        else:
            raise Invalid("Unknown operation")
        room.state()

    def reset_match(self, room):
        room.running, room.recipe, room.roster = False, None, []
        for peer in room.peers.values():
            peer.ready, peer.choice, peer.latest = False, 0, None
    def stop(self, room, reason):
        self.reset_match(room)
        room.broadcast({"op": "stopped", "message": reason})

    def leave(self, peer):
        room = peer.room
        if room is None:
            return
        peer.room = None
        room.peers.pop(peer.slot, None)
        if peer.slot == 0:
            self.rooms.pop(room.code, None)
            room.broadcast({"op": "closed", "message": "Host disconnected"})
            for other in room.peers.values():
                other.room = None
                # Let the writer deliver the explanatory message before closing.
                asyncio.get_running_loop().call_later(0.2, other.close)
        else:
            if room.running:
                self.stop(room, "A player disconnected; return to the lobby")
            room.state()


async def main(args):
    context = None
    if args.cert and args.key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key)
        def reload_certificate():
            try:
                context.load_cert_chain(args.cert, args.key)
                LOG.info("Reloaded TLS certificate; active matches are unchanged")
            except (OSError, ssl.SSLError):
                LOG.exception("Certificate reload failed; retaining existing context")
        asyncio.get_running_loop().add_signal_handler(signal.SIGHUP, reload_certificate)
    elif not args.development or args.host not in ("127.0.0.1", "::1"):
        raise SystemExit("Public listeners require --cert and --key. Development is loopback only.")
    diagnostic_file = open(args.diagnostics, "a", buffering=1) if args.diagnostics else None
    def diagnostic(value):
        diagnostic_file.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")
    relay = Relay(diagnostics=diagnostic if diagnostic_file else None)
    server = await asyncio.start_server(relay.connect, args.host, args.port, ssl=context,
                                        limit=MAX_FRAME + 4, backlog=128)
    LOG.info("Listening on %s:%s (%s)", args.host, args.port, "TLS" if context else "local development")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=31760)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--diagnostics", help="Optional local JSONL diagnostic file; off by default")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
