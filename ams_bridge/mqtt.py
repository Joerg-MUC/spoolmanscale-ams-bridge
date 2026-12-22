"""A small MQTT 3.1.1 client, standard library only.

Enough for a Bambu Lab printer's built-in broker: CONNECT with user and password,
SUBSCRIBE and PUBLISH at QoS 0, PING, TLS without certificate verification (the
printer has a self-signed certificate). Reconnects by itself.
"""
from __future__ import annotations

import select
import socket
import ssl
import struct
import threading
import time
from typing import Callable, List, Optional


def encode_length(n: int) -> bytes:
    out = bytearray()
    while True:
        digit, n = n % 128, n // 128
        out.append(digit | (0x80 if n else 0))
        if not n:
            return bytes(out)


def encode_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


def packet(first_byte: int, body: bytes) -> bytes:
    return bytes([first_byte]) + encode_length(len(body)) + body


def connect_packet(client_id: str, username: str, password: str, keepalive: int) -> bytes:
    flags = 0x02 | 0x80 | 0x40                      # clean session, user name, password
    body = (encode_str("MQTT") + bytes([4, flags]) + struct.pack(">H", keepalive)
            + encode_str(client_id) + encode_str(username) + encode_str(password))
    return packet(0x10, body)


def subscribe_packet(packet_id: int, topic: str) -> bytes:
    return packet(0x82, struct.pack(">H", packet_id) + encode_str(topic) + bytes([0]))


def publish_packet(topic: str, payload: bytes, qos: int = 0, packet_id: int = 1) -> bytes:
    if qos == 1:
        return packet(0x32, encode_str(topic) + struct.pack(">H", packet_id) + payload)
    return packet(0x30, encode_str(topic) + payload)


def stamp(message: str) -> None:
    print("%s %s" % (time.strftime("%H:%M:%S"), message), flush=True)


class MqttError(Exception):
    pass


def check_login(host: str, port: int, username: str, password: str, client_id: str,
                tls: bool = True, timeout: float = 5.0) -> int:
    """Connects, reads the answer of the broker and disconnects. Returns the CONNACK code.

    0 = accepted, 4 = bad user name or password, 5 = not authorised. Nothing is subscribed or
    published. Use a client id of its own: a second client with the same id makes the broker
    drop the first one. Raises OSError (also for TLS errors) or MqttError.
    """
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE           # self-signed printer certificate
            sock = ctx.wrap_socket(sock)
        sock.settimeout(timeout)
        sock.sendall(connect_packet(client_id, username, password, 30))
        head = b""
        while len(head) < 4:                          # CONNACK: type, length 2, flags, code
            chunk = sock.recv(4 - len(head))
            if not chunk:
                raise MqttError("the broker closed the connection without an answer")
            head += chunk
        if head[0] >> 4 != 2 or head[1] != 2:
            raise MqttError("the broker did not answer with CONNACK")
        try:
            sock.sendall(bytes([0xE0, 0x00]))         # DISCONNECT
        except OSError:
            pass
        return head[3]
    finally:
        try:
            sock.close()
        except OSError:
            pass


class MqttClient:
    """Connects in a background thread, calls `on_message(topic, payload)` for each message
    and `on_connect()` after every (re)connect and subscription."""

    def __init__(self, host: str, port: int, username: str, password: str, client_id: str,
                 topics: List[str], on_message: Callable[[str, bytes], None],
                 on_connect: Optional[Callable[[], None]] = None, tls: bool = True,
                 keepalive: int = 30, log: Callable[[str], None] = stamp):
        self.host, self.port = host, port
        self.username, self.password, self.client_id = username, password, client_id
        self.topics = topics
        self.on_message = on_message
        self.on_connect = on_connect
        self.tls = tls
        self.keepalive = keepalive
        self.log = log
        self.connected = threading.Event()
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._packet_id = 0
        self._thread: Optional[threading.Thread] = None

    # -- control

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mqtt-%s" % self.host, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        """QoS 0 or 1. With 1 the broker acknowledges (the acknowledgement is read and dropped by the session)."""
        if not self.connected.is_set():
            raise MqttError("not connected")
        self._packet_id = self._packet_id % 65535 + 1
        self._send(publish_packet(topic, payload, qos, self._packet_id))

    # -- internals

    def _send(self, data: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise MqttError("not connected")
        with self._send_lock:
            sock.sendall(data)

    def _read_exact(self, sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise MqttError("connection closed")
            buf += chunk
        return bytes(buf)

    def _read_packet(self, sock: socket.socket):
        first = self._read_exact(sock, 1)[0]
        length, shift = 0, 0
        for _ in range(4):
            b = self._read_exact(sock, 1)[0]
            length |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        else:
            raise MqttError("bad remaining length")
        return first, self._read_exact(sock, length)

    def _open(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=10)
        if self.tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE           # self-signed printer certificate
            sock = ctx.wrap_socket(sock)
        return sock

    def _session(self) -> None:
        sock = self._open()
        started = time.time()
        got = 0
        self._sock = sock
        try:
            sock.sendall(connect_packet(self.client_id, self.username, self.password, self.keepalive))
            first, body = self._read_packet(sock)
            if first >> 4 != 2 or len(body) < 2 or body[1] != 0:
                raise MqttError("broker refused the connection (code %s)" % (body[1] if len(body) > 1 else "?"))
            for i, topic in enumerate(self.topics, 1):
                sock.sendall(subscribe_packet(i, topic))
            sock.settimeout(10.0)
            self.connected.set()
            if self.on_connect:
                self.on_connect()
            last_ping = time.time()
            while not self._stop.is_set():
                # Wait for data before reading, so a timeout never cuts a packet in half.
                # The broker drops a client that sends nothing for 1.5 x keepalive, however
                # busy the incoming side is, so the ping goes out on a timer, not on silence.
                if time.time() - last_ping >= self.keepalive / 2.0:
                    self._send(bytes([0xC0, 0x00]))            # PINGREQ
                    last_ping = time.time()
                pending = sock.pending() if isinstance(sock, ssl.SSLSocket) else 0
                if not pending and not select.select([sock], [], [], 1.0)[0]:
                    continue
                first, body = self._read_packet(sock)
                if first >> 4 == 3:                              # PUBLISH
                    tlen = struct.unpack(">H", body[:2])[0]
                    topic = body[2:2 + tlen].decode("utf-8", "replace")
                    offset = 2 + tlen + (2 if (first >> 1) & 3 else 0)
                    got += 1
                    self.on_message(topic, body[offset:])
        except (OSError, MqttError):
            self.log("mqtt %s: session ended after %.0f s, %d message(s) received"
                     % (self.host, time.time() - started, got))
            raise
        finally:
            self.connected.clear()
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass

    def _run(self) -> None:
        delay = 2.0
        while not self._stop.is_set():
            try:
                self._session()
                delay = 2.0
            except (OSError, MqttError, ssl.SSLError) as e:
                if not self._stop.is_set():
                    self.log("mqtt %s: %s, retry in %.0f s" % (self.host, e, delay))
            self._stop.wait(delay)
            delay = min(delay * 2, 60.0)
