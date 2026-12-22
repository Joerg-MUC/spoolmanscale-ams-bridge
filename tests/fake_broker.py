"""A plain-TCP MQTT broker that behaves like the printer's: it accepts one user, answers
a pushall request with the full report and lets the test push partial reports."""
from __future__ import annotations

import json
import socket
import struct
import threading
from typing import Any, Dict, List, Optional

from ams_bridge.mqtt import encode_length, encode_str


def read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return bytes(buf)


def read_packet(sock: socket.socket):
    first = read_exact(sock, 1)[0]
    length, shift = 0, 0
    while True:
        b = read_exact(sock, 1)[0]
        length |= (b & 0x7F) << shift
        if not b & 0x80:
            break
        shift += 7
    return first, read_exact(sock, length)


class FakeBroker:
    def __init__(self, serial: str, full_report: Dict[str, Any], user: str = "bblp", password: str = "secret"):
        self.serial, self.full_report = serial, full_report
        self.user, self.password = user, password
        self.requests: List[dict] = []         # what the client published
        self.qos: List[int] = []               # the QoS of each publish, in the same order
        self.refused = 0
        self.pings = 0
        self.drop_silent_after = 0.0       # seconds without a packet from the client, 0 = off
        self.conn: Optional[socket.socket] = None
        self.subscribed = threading.Event()
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self._stop = True
        for s in (self.conn, self.srv):
            try:
                if s:
                    s.close()
            except OSError:
                pass

    def push(self, report: Dict[str, Any], conn: Optional[socket.socket] = None) -> None:
        conn = conn or self.conn
        topic = "device/%s/report" % self.serial
        payload = json.dumps({"print": report}).encode()
        assert conn is not None
        body = encode_str(topic) + payload
        conn.sendall(bytes([0x30]) + encode_length(len(body)) + body)

    def _accept(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            _first, body = read_packet(conn)
            # CONNECT: protocol name, level, flags, keepalive, client id, user, password
            pos = 2 + struct.unpack(">H", body[:2])[0] + 4
            fields = []
            for _ in range(3):
                n = struct.unpack(">H", body[pos:pos + 2])[0]
                fields.append(body[pos + 2:pos + 2 + n].decode())
                pos += 2 + n
            if fields[1] != self.user or fields[2] != self.password:
                self.refused += 1
                conn.sendall(bytes([0x20, 2, 0, 5]))
                return
            conn.sendall(bytes([0x20, 2, 0, 0]))
            self.conn = conn
            while True:
                if self.drop_silent_after:
                    conn.settimeout(self.drop_silent_after)       # like a real broker: silence = goodbye
                first, body = read_packet(conn)
                kind = first >> 4
                if kind == 8:                                       # SUBSCRIBE
                    conn.sendall(bytes([0x90, 3]) + body[:2] + bytes([0]))
                    self.subscribed.set()
                elif kind == 3:                                     # PUBLISH
                    tlen = struct.unpack(">H", body[:2])[0]
                    start = 2 + tlen
                    self.qos.append((first >> 1) & 3)
                    if (first >> 1) & 3 == 1:                       # QoS 1: a packet id follows the topic, answer with PUBACK
                        conn.sendall(bytes([0x40, 2]) + body[start:start + 2])
                        start += 2
                    doc = json.loads(body[start:].decode())
                    self.requests.append(doc)
                    if doc.get("pushing", {}).get("command") == "pushall":
                        self.push(self.full_report, conn)
                elif kind == 12:
                    self.pings += 1
                    conn.sendall(bytes([0xD0, 0]))
        except (OSError, ConnectionError):
            try:
                conn.close()
            except OSError:
                pass
            return
