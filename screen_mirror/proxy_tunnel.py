"""Local HTTP proxy that injects upstream Proxy-Authorization.

Chrome cannot put user:pass in --proxy-server. SeleniumBase's MV3
extension often fails with UC + a persistent user-data-dir, so Chrome
opens the OS 'Sign in to proxy' dialog. Headless servers cannot type that.

Chrome talks to 127.0.0.1 with no credentials. This process adds Basic
auth when it CONNECTs to DataImpulse (or any HTTP proxy).
"""

from __future__ import annotations

import base64
import logging
import select
import socket
import threading
from typing import Optional

from screen_mirror.proxy import parse_proxy_url

log = logging.getLogger("screen_mirror.proxy_tunnel")

_BUF = 65536
_HDR_LIMIT = 65536


class LocalAuthProxy:
    def __init__(self, endpoint: str):
        parsed = parse_proxy_url(endpoint)
        self._up_host = parsed["host"]
        self._up_port = int(parsed["port"])
        user = parsed.get("username") or ""
        pwd = parsed.get("password") or ""
        token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
        self._auth = "Basic " + token
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.port = 0

    def start(self) -> LocalAuthProxy:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        sock.settimeout(0.4)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._serve, daemon=True, name="sm-proxy-tunnel",
        )
        self._thread.start()
        log.info("local proxy tunnel 127.0.0.1:%s -> %s:%s", self.port, self._up_host, self._up_port)
        return self

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        self._thread = None

    def chrome_server(self) -> str:
        """host:port with no credentials — safe for Chrome --proxy-server."""
        if not self.port:
            raise RuntimeError("local proxy tunnel is not started")
        return f"127.0.0.1:{self.port}"

    def _serve(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                client, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle, args=(client,), daemon=True, name="sm-proxy-conn",
            ).start()

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(30)
            header = _read_headers(client)
            if not header:
                return
            first, _, rest = header.partition(b"\r\n")
            line = first.decode("latin-1", "replace")
            parts = line.split(" ")
            if len(parts) < 2:
                return
            method = parts[0].upper()
            upstream = socket.create_connection((self._up_host, self._up_port), timeout=20)
            upstream.settimeout(30)
            if method == "CONNECT":
                target = parts[1]
                req = (
                    f"CONNECT {target} HTTP/1.1\r\n"
                    f"Host: {target}\r\n"
                    f"Proxy-Authorization: {self._auth}\r\n"
                    f"Proxy-Connection: Keep-Alive\r\n\r\n"
                ).encode("ascii")
                upstream.sendall(req)
                reply = _read_headers(upstream)
                if not reply or b" 200 " not in reply.split(b"\r\n", 1)[0]:
                    try:
                        client.sendall(reply or b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    except OSError:
                        pass
                    return
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                _relay(client, upstream)
                return
            forwarded = _inject_proxy_auth(header, self._auth)
            upstream.sendall(forwarded)
            _relay(client, upstream)
        except Exception:
            log.debug("proxy tunnel connection failed", exc_info=True)
        finally:
            for s in (client, upstream):
                if s is None:
                    continue
                try:
                    s.close()
                except OSError:
                    pass


def _read_headers(sock: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data and len(data) < _HDR_LIMIT:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def _inject_proxy_auth(header: bytes, auth: str) -> bytes:
    head, sep, body = header.partition(b"\r\n\r\n")
    lines = [
        ln for ln in head.split(b"\r\n")
        if not ln.lower().startswith(b"proxy-authorization:")
    ]
    lines.append(f"Proxy-Authorization: {auth}".encode("ascii"))
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def _relay(a: socket.socket, b: socket.socket) -> None:
    pair = [a, b]
    idle = 0
    while pair:
        try:
            readable, _, _ = select.select(pair, [], [], 30)
        except (OSError, ValueError):
            break
        if not readable:
            idle += 1
            if idle > 4:
                break
            continue
        idle = 0
        for src in readable:
            dst = b if src is a else a
            try:
                data = src.recv(_BUF)
            except OSError:
                return
            if not data:
                return
            try:
                dst.sendall(data)
            except OSError:
                return


def start_chrome_proxy(endpoint: str | None) -> tuple[Optional[LocalAuthProxy], str | None]:
    """Return (tunnel or None, Chrome --proxy-server value with no user:pass)."""
    if not (endpoint or "").strip():
        return None, None
    parsed = parse_proxy_url(endpoint)
    if parsed.get("username"):
        tunnel = LocalAuthProxy(endpoint)
        tunnel.start()
        return tunnel, tunnel.chrome_server()
    return None, f"{parsed['host']}:{parsed['port']}"
