"""A loopback SOCKS5 proxy in front of a SOCKS4 one, for Chrome.

SOCKS4 only carries addresses, so Chrome looks every website name up itself,
outside the proxy, and offers no setting against it. SOCKS5 carries names, and
SOCKS4a adds them to SOCKS4, so this takes Chrome's SOCKS5 request and passes
the name on. A proxy without SOCKS4a refuses it, which fails the request rather
than leaking the name. The stealth browser looks names up through any proxy.
"""
import ipaddress
import socket
import socketserver
import struct
import threading
from typing import Optional
from urllib.parse import urlsplit

_CONNECT_SECONDS = 30
# How long the proxy may keep sending once the browser has hung up.
_DRAIN_SECONDS = 30


class Socks4Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True
    # The default of 5 kept a page's burst of connections waiting for seconds.
    request_queue_size = 128

    def __init__(self, server: str, userid: Optional[str] = None):
        parts = urlsplit(server)
        self.upstream = (parts.hostname, parts.port or 1080)
        self.userid = (userid or "").encode()
        super().__init__(("127.0.0.1", 0), _Connection)
        threading.Thread(target=self.serve_forever, name="socks4-relay", daemon=True).start()

    @property
    def url(self) -> str:
        return "socks5://127.0.0.1:%d" % self.server_address[1]

    def close(self) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address):
        """A dropped connection is the browser's to report, not a traceback on stderr."""


class _Connection(socketserver.BaseRequestHandler):

    def handle(self):
        browser = self.request
        browser.settimeout(_CONNECT_SECONDS)
        _version, methods = _read(browser, 2)
        _read(browser, methods)
        browser.sendall(b"\x05\x00")
        _version, command, _reserved, kind = _read(browser, 4)
        host = _read(browser, {1: 4, 4: 16}.get(kind) or _read(browser, 1)[0])
        port = _read(browser, 2)
        if command != 1:
            browser.sendall(_answer(7))
            return
        try:
            upstream = self._connect(kind, host, port)
        except OSError:
            browser.sendall(_answer(1))
            return
        with upstream:
            browser.sendall(_answer(0))
            browser.settimeout(None)
            upstream.settimeout(None)
            back = threading.Thread(target=_copy, args=(upstream, browser), daemon=True)
            back.start()
            _copy(browser, upstream)
            back.join(_DRAIN_SECONDS)
            # Closing alone does not wake a thread reading from it on Linux.
            _hang_up(upstream)

    def _connect(self, kind: int, host: bytes, port: bytes) -> socket.socket:
        if kind == 1:
            address, name = host, b""
        else:
            # An address no host has says the name follows (SOCKS4a).
            name = (host if kind == 3 else str(ipaddress.ip_address(host)).encode()) + b"\0"
            address = b"\0\0\0\1"
        upstream = socket.create_connection(self.server.upstream, _CONNECT_SECONDS)
        try:
            upstream.sendall(b"\x04\x01" + port + address + self.server.userid + b"\0" + name)
            if _read(upstream, 8)[1] != 0x5A:
                raise OSError("the SOCKS4 proxy refused the connection")
        except BaseException:
            upstream.close()
            raise
        return upstream


def _answer(code: int) -> bytes:
    return struct.pack("!BBBB4sH", 5, code, 0, 1, b"\0" * 4, 0)


def _read(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise ConnectionError("closed early")
        data += part
    return data


def _copy(source: socket.socket, target: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            target.sendall(data)
        target.shutdown(socket.SHUT_WR)
    except OSError:
        # Reset on one side ends both.
        _hang_up(source)
        _hang_up(target)


def _hang_up(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
